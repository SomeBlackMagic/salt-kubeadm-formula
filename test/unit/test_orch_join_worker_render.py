"""Rendering contract tests for the Phase 3 worker join."""

import pytest


TOKEN = "abcdef.0123456789abcdef"


def _state(states, state_id):
    return next(state for state in states if state["id"] == state_id)


def _ids(states):
    return [state["id"] for state in states]


def _plan(targets, source="master-1"):
    return {"kubeadm.join_plan": {"source": source, "targets": targets}}


class TestJoinSLS:
    def _pillar(self, minimal_pillar):
        pillar = minimal_pillar()
        pillar["kubeadm"]["_join"] = {
            "token": TOKEN,
            "ca_cert_hashes": ["sha256:deadbeef"],
        }
        return pillar

    def test_without_runtime_data_join_is_refused(
        self, render_sls, minimal_pillar
    ):
        states = render_sls("kubeadm/join", minimal_pillar())

        assert [state["fun"] for state in states] == [
            "test.fail_without_changes"
        ]
        assert "orch.kubeadm.join" in states[0]["comment"]

    def test_join_then_postcheck(self, render_sls, minimal_pillar):
        states = render_sls("kubeadm/join", self._pillar(minimal_pillar))

        assert [state["fun"] for state in states] == [
            "kubeadm.joined",
            "kubeadm.healthy",
        ]
        joined, postcheck = states
        assert joined["config"] == "/etc/kubernetes/kubeadm/join.yaml"
        assert "kind: JoinConfiguration" in joined["config_contents"]
        assert TOKEN in joined["config_contents"]
        assert postcheck["checks"] == ["kubelet", "kubelet_conf"]
        assert postcheck["require"] == [{"kubeadm": "kubeadm_join"}]

    def test_token_never_reaches_an_execution_module(
        self, render_sls, minimal_pillar
    ):
        # salt-ssh renders on the master and runs execution modules on the
        # node with their arguments on the salt-call command line (`ps`).
        calls = []

        states = render_sls(
            "kubeadm/join", self._pillar(minimal_pillar), calls=calls
        )

        assert TOKEN in states[0]["config_contents"]
        module_calls = [
            (name, args, kwargs) for name, args, kwargs in calls
            if name != "pillar.get"
        ]
        assert module_calls
        assert TOKEN not in repr(module_calls)

    def test_preflight_exceptions_are_forwarded(
        self, render_sls, minimal_pillar
    ):
        pillar = self._pillar(minimal_pillar)
        pillar["kubeadm"]["_ignore_preflight_errors"] = ["Swap"]

        joined = render_sls("kubeadm/join", pillar)[0]

        assert joined["ignore_preflight_errors"] == ["Swap"]

    def test_join_is_not_part_of_highstate(self, render_sls, minimal_pillar):
        rendered = (
            __import__("pathlib").Path(__file__).resolve().parents[2]
            / "kubeadm" / "init.sls"
        ).read_text()

        assert "kubeadm.join" not in rendered


class TestOrchJoinWorker:
    def test_plan_parameters_come_from_pillar(self, render_orch, orch_pillar):
        pillar = orch_pillar(transport="ssh")
        pillar["kubeadm"]["orchestrate"]["source_ip"] = "master-2"
        pillar["kubeadm"]["orchestrate"]["decommissioned"] = ["worker-9"]
        pillar["kubeadm"]["orchestrate"]["join_worker"] = {
            "targets": ["worker-1"],
        }
        calls = []

        def join_plan(*args, **kwargs):
            calls.append(kwargs)
            return {"source": "master-2", "targets": ["worker-1"]}

        render_orch(
            "orch/kubeadm/join-worker", pillar,
            runners={"kubeadm.join_plan": join_plan},
        )

        assert calls == [{
            "masters": "k8s-masters",
            "workers": "k8s-workers",
            "transport": "ssh",
            "source_ip": "master-2",
            "targets": ["worker-1"],
            "decommissioned": ["worker-9"],
        }]

    def test_runner_error_refuses_the_join(self, render_orch, orch_pillar):
        states = render_orch(
            "orch/kubeadm/join-worker", orch_pillar(),
            runners={"kubeadm.join_plan": "RuntimeError: No healthy master"},
        )

        assert _ids(states) == ["join_worker_guard"]
        assert states[0]["fun"] == "test.fail_without_changes"
        assert "No healthy master" in states[0]["name"]

    def test_nothing_to_join_is_a_no_op(self, render_orch, orch_pillar):
        states = render_orch(
            "orch/kubeadm/join-worker", orch_pillar(), runners=_plan([])
        )

        assert [state["fun"] for state in states] == [
            "test.succeed_without_changes",
            "test.succeed_without_changes",
        ]
        assert "No worker nodes to join" in states[1]["name"]

    def test_targets_are_chunked_into_batches(self, render_orch, orch_pillar):
        pillar = orch_pillar()
        pillar["kubeadm"]["orchestrate"]["join_worker"] = {"batch_size": 2}

        states = render_orch(
            "orch/kubeadm/join-worker", pillar,
            runners=_plan(["worker-1", "worker-2", "worker-3"]),
        )

        assert _state(states, "join_worker_join_1")["targets"] == [
            "worker-1", "worker-2"
        ]
        assert _state(states, "join_worker_join_2")["targets"] == ["worker-3"]
        assert "join_worker_join_3" not in _ids(states)

    def test_batch_steps_are_ordered(self, render_orch, orch_pillar):
        states = render_orch(
            "orch/kubeadm/join-worker", orch_pillar(),
            runners=_plan(["worker-1"]),
        )
        ids = _ids(states)

        expected = [
            "join_worker_guard",
            "join_worker_precheck",
            "join_worker_start_1",
            "join_worker_containerd_1",
            "join_worker_node_states_1",
            "join_worker_join_1",
            "join_worker_postcheck_1",
            "join_worker_meta_1",
            "join_worker_done_1",
        ]
        positions = [ids.index(state_id) for state_id in expected]
        assert positions == sorted(positions)

    def test_node_states_target_the_batch(self, render_orch, orch_pillar):
        states = render_orch(
            "orch/kubeadm/join-worker", orch_pillar(transport="ssh"),
            runners=_plan(["worker-1", "worker-2"]),
        )

        for state_id, sls in (
            ("join_worker_containerd_1", "containerd"),
            ("join_worker_node_states_1", "kubeadm"),
        ):
            state = _state(states, state_id)
            assert state["fun"] == "salt.state"
            assert state["tgt"] == ["worker-1", "worker-2"]
            assert state["tgt_type"] == "list"
            assert state["sls"] == sls
            assert state["ssh"] is True

    def test_test_mode_is_passed_to_every_nested_state(
        self, render_orch, orch_pillar
    ):
        states = render_orch(
            "orch/kubeadm/join-worker", orch_pillar(), test=True,
            runners=_plan(["worker-1"]),
        )
        nested = [state for state in states if state["fun"] == "salt.state"]

        assert nested
        assert all(state["test"] is True for state in nested)

    def test_join_steps_are_master_side_states(self, render_orch, orch_pillar):
        pillar = orch_pillar(transport="ssh")
        pillar["kubeadm"]["orchestrate"]["join_worker"] = {
            "wait_ready": True,
        }

        states = render_orch(
            "orch/kubeadm/join-worker", pillar, runners=_plan(["worker-1"]),
        )

        for state_id, fun in (
            ("join_worker_precheck", "kubeadm_orch.join_precheck"),
            ("join_worker_join_1", "kubeadm_orch.nodes_joined"),
            ("join_worker_postcheck_1", "kubeadm_orch.nodes_registered"),
            ("join_worker_meta_1", "kubeadm_orch.node_meta"),
        ):
            state = _state(states, state_id)
            assert state["fun"] == fun
            assert state["source"] == "master-1"
            assert state["transport"] == "ssh"
        assert _state(states, "join_worker_postcheck_1")["wait_ready"] is True
        assert all(
            state["fun"] != "salt.runner" for state in states
        ), "salt.runner is skipped under test=True"

    def test_fail_fast_chains_batches(self, render_orch, orch_pillar):
        pillar = orch_pillar()
        pillar["kubeadm"]["orchestrate"]["join_worker"] = {"batch_size": 1}

        states = render_orch(
            "orch/kubeadm/join-worker", pillar,
            runners=_plan(["worker-1", "worker-2"]),
        )

        start = _state(states, "join_worker_start_2")
        assert {"kubeadm_orch": "join_worker_done_1"} in start["require"]
        assert "join_worker_budget_2" not in _ids(states)

    def test_without_fail_fast_a_budget_gates_each_batch(
        self, render_orch, orch_pillar
    ):
        pillar = orch_pillar()
        pillar["kubeadm"]["orchestrate"]["join_worker"] = {
            "batch_size": 1, "fail_fast": False, "max_fail": 1,
        }

        states = render_orch(
            "orch/kubeadm/join-worker", pillar,
            runners=_plan(["worker-1", "worker-2", "worker-3"]),
        )

        budget = _state(states, "join_worker_budget_3")
        assert budget["fun"] == "kubeadm_orch.failure_budget"
        assert budget["targets"] == ["worker-1", "worker-2"]
        assert budget["max_fail"] == 1
        start = _state(states, "join_worker_start_3")
        assert {"kubeadm_orch": "join_worker_budget_3"} in start["require"]
        assert {"kubeadm_orch": "join_worker_done_2"} not in start["require"]

    def test_failed_batch_is_cleaned_up(self, render_orch, orch_pillar):
        pillar = orch_pillar()
        pillar["kubeadm"]["orchestrate"]["join_worker"] = {
            "keep_failed": True,
        }

        states = render_orch(
            "orch/kubeadm/join-worker", pillar, runners=_plan(["worker-1"]),
        )

        cleanup = _state(states, "join_worker_cleanup_1")
        assert cleanup["fun"] == "kubeadm_orch.join_cleanup"
        assert cleanup["keep_failed"] is True
        assert {"kubeadm_orch": "join_worker_join_1"} in cleanup["onfail"]
        assert {"kubeadm_orch": "join_worker_postcheck_1"} in cleanup["onfail"]
        failed = _state(states, "join_worker_failed_1")
        assert failed["tag"] == "kubeadm/join-worker/failed/batch-1"

    def test_no_cleanup_or_failure_event_in_test_mode(
        self, render_orch, orch_pillar
    ):
        states = render_orch(
            "orch/kubeadm/join-worker", orch_pillar(), test=True,
            runners=_plan(["worker-1"]),
        )

        assert "join_worker_cleanup_1" not in _ids(states)
        assert "join_worker_failed_1" not in _ids(states)

    def test_batch_events(self, render_orch, orch_pillar):
        states = render_orch(
            "orch/kubeadm/join-worker", orch_pillar(),
            runners=_plan(["worker-1"]),
        )
        events = {
            state["tag"]: state for state in states
            if state["fun"] == "kubeadm_orch.event"
        }

        for step in ("start", "joined", "done"):
            assert f"kubeadm/join-worker/{step}/batch-1" in events
        assert events["kubeadm/join-worker/done/batch-1"]["data"] == {
            "nodes": ["worker-1"]
        }

    @pytest.mark.parametrize("value", [True, False])
    def test_replace_is_forwarded_to_precheck(
        self, render_orch, orch_pillar, value
    ):
        pillar = orch_pillar()
        pillar["kubeadm"]["orchestrate"]["join_worker"] = {"replace": value}

        states = render_orch(
            "orch/kubeadm/join-worker", pillar,
            runners=_plan(["worker-1", "worker-2"]),
        )

        precheck = _state(states, "join_worker_precheck")
        assert precheck["replace"] is value
        assert precheck["targets"] == ["worker-1", "worker-2"]

    def test_skipped_batch_is_never_cleaned_up(self, render_orch, orch_pillar):
        # With fail_fast, a failed batch 1 makes every step of batch 2 fail
        # its requisites; onfail alone would then reset untouched nodes.
        pillar = orch_pillar()
        pillar["kubeadm"]["orchestrate"]["join_worker"] = {"batch_size": 1}

        states = render_orch(
            "orch/kubeadm/join-worker", pillar,
            runners=_plan(["worker-1", "worker-2"]),
        )

        cleanup = _state(states, "join_worker_cleanup_2")
        assert {"salt": "join_worker_node_states_2"} in cleanup["require"]
        failed = _state(states, "join_worker_failed_2")
        assert {"kubeadm_orch": "join_worker_start_2"} in failed["require"]
