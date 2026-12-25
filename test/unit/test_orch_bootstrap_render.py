"""Rendering contract tests for the Phase 2 bootstrap orchestration."""

import pytest


def _state(states, state_id):
    return next(state for state in states if state["id"] == state_id)


class TestInitClusterSLS:
    def test_preflight_phase_only_renders_preflight(
        self, render_sls, minimal_pillar
    ):
        pillar = minimal_pillar(role="control-plane")
        pillar["kubeadm"]["_phase"] = "preflight"

        states = render_sls("kubeadm/init_cluster", pillar)

        assert [state["fun"] for state in states] == ["kubeadm.preflight"]
        assert states[0]["config"].endswith("/init.yaml")
        assert states[0]["pull_images"] is True

    def test_init_phase_passes_skip_phases(self, render_sls, minimal_pillar):
        pillar = minimal_pillar(role="control-plane")
        pillar["kubeadm"]["_phase"] = "init"
        pillar["kubeadm"]["_skip_phases"] = ["addon/kube-proxy"]

        states = render_sls("kubeadm/init_cluster", pillar)

        assert [state["fun"] for state in states] == ["kubeadm.initialized"]
        assert states[0]["skip_phases"] == ["addon/kube-proxy"]
        assert "kind: InitConfiguration" in states[0]["rendered_config"]
        # Patches come from InitConfiguration.patches.directory: kubeadm
        # rejects --patches together with --config.
        assert "patches" not in states[0]
        assert "directory: /etc/kubernetes/patches" in states[0]["rendered_config"]

    def test_init_phase_passes_dry_run_flag(self, render_sls, minimal_pillar):
        pillar = minimal_pillar(role="control-plane")
        pillar["kubeadm"]["_phase"] = "init"

        states = render_sls("kubeadm/init_cluster", pillar)
        assert states[0]["dry_run"] is False

        pillar["kubeadm"]["_init_dry_run"] = True
        states = render_sls("kubeadm/init_cluster", pillar)
        assert states[0]["dry_run"] is True

    def test_health_phase_does_not_require_node_ready(
        self, render_sls, minimal_pillar
    ):
        pillar = minimal_pillar(role="control-plane")
        pillar["kubeadm"]["_phase"] = "health"

        states = render_sls("kubeadm/init_cluster", pillar)

        assert [state["fun"] for state in states] == ["kubeadm.healthy"]
        assert states[0]["checks"] == ["readyz", "etcd"]


class TestOrchBootstrap:
    def test_cluster_guard_is_first_and_rejects_existing_cluster(
        self, render_orch, orch_pillar
    ):
        states = render_orch(
            "orch/kubeadm/bootstrap", orch_pillar(), cluster_exists=True
        )

        assert states[0]["id"] == "bootstrap_guard"
        assert states[0]["fun"] == "test.fail_without_changes"
        assert "cluster exists" in states[0]["name"].lower()

    def test_major_steps_are_ordered(self, render_orch, orch_pillar):
        states = render_orch("orch/kubeadm/bootstrap", orch_pillar())
        ids = [state["id"] for state in states]

        expected = [
            "bootstrap_guard",
            "endpoint_precheck",
            "containerd_on_init",
            "node_states_init",
            "preflight",
            "init_cluster",
            "init_health",
            "bootstrap_done",
        ]
        positions = [ids.index(state_id) for state_id in expected]
        assert positions == sorted(positions)

    def test_test_mode_is_passed_to_every_nested_state(
        self, render_orch, orch_pillar
    ):
        states = render_orch("orch/kubeadm/bootstrap", orch_pillar(), test=True)
        state_steps = [state for state in states if state["fun"] == "salt.state"]

        assert state_steps
        assert all(state.get("test") is True for state in state_steps)

    def test_ssh_transport_marks_every_nested_state(
        self, render_orch, orch_pillar
    ):
        states = render_orch(
            "orch/kubeadm/bootstrap", orch_pillar(transport="ssh")
        )
        state_steps = [state for state in states if state["fun"] == "salt.state"]

        assert state_steps
        assert all(state.get("ssh") is True for state in state_steps)

    def test_external_addons_are_skipped_during_init(
        self, render_orch, orch_pillar
    ):
        pillar = orch_pillar()
        pillar["kubeadm"]["addons"]["kube_proxy"]["managed_by"] = "external"
        pillar["kubeadm"]["addons"]["coredns"]["managed_by"] = "external"

        states = render_orch("orch/kubeadm/bootstrap", pillar)
        init = _state(states, "init_cluster")

        assert init["pillar"]["kubeadm"]["_skip_phases"] == [
            "addon/kube-proxy",
            "addon/coredns",
        ]

    def test_fixture_preflight_exceptions_are_forwarded(
        self, render_orch, orch_pillar
    ):
        pillar = orch_pillar()
        pillar["kubeadm"]["_ignore_preflight_errors"] = [
            "SystemVerification"
        ]

        states = render_orch("orch/kubeadm/bootstrap", pillar)

        for state_id in ("preflight", "init_cluster"):
            state = _state(states, state_id)
            assert state["pillar"]["kubeadm"][
                "_ignore_preflight_errors"
            ] == ["SystemVerification"]

    def test_completion_event_is_emitted(self, render_orch, orch_pillar):
        states = render_orch("orch/kubeadm/bootstrap", orch_pillar())
        event_tags = {
            state["tag"] for state in states if state["fun"] == "kubeadm_orch.event"
        }

        assert "kubeadm/bootstrap/done/master-1" in event_tags

    def test_step_events_follow_their_steps(self, render_orch, orch_pillar):
        states = render_orch("orch/kubeadm/bootstrap", orch_pillar())
        ids = [state["id"] for state in states]
        events = {
            state["id"]: state
            for state in states
            if state["fun"] == "kubeadm_orch.event" and "require" in state
        }
        expected = {
            "bootstrap_start": ("start", "endpoint_precheck"),
            "bootstrap_node_states": ("node-states", "node_states_init"),
            "bootstrap_preflight": ("preflight", "preflight"),
            "bootstrap_init": ("init", "init_cluster"),
            "bootstrap_healthy": ("healthy", "init_health"),
            "bootstrap_done": ("done", "init_health"),
        }

        for event_id, (step, after) in expected.items():
            event = events[event_id]
            assert event["tag"] == f"kubeadm/bootstrap/{step}/master-1"
            requisite = "kubeadm_orch" if after == "endpoint_precheck" else "salt"
            assert {requisite: after} in event["require"]
            assert ids.index(event_id) > ids.index(after)

    def test_start_event_precedes_node_work(self, render_orch, orch_pillar):
        states = render_orch("orch/kubeadm/bootstrap", orch_pillar())
        ids = [state["id"] for state in states]

        assert ids.index("bootstrap_start") < ids.index("containerd_on_init")

    def test_failure_event_fires_on_any_step_failure(
        self, render_orch, orch_pillar
    ):
        states = render_orch("orch/kubeadm/bootstrap", orch_pillar())
        failed = _state(states, "bootstrap_failed")

        assert failed["fun"] == "kubeadm_orch.event"
        assert failed["tag"] == "kubeadm/bootstrap/failed/master-1"
        assert {
            "endpoint_precheck",
            "containerd_on_init",
            "node_states_init",
            "preflight",
            "init_cluster",
            "init_health",
        } == {list(item.values())[0] for item in failed["onfail"]}


    def test_endpoint_precheck_runs_in_test_mode(self, render_orch, orch_pillar):
        # salt.runner is skipped under test=True; the custom state is not.
        states = render_orch("orch/kubeadm/bootstrap", orch_pillar(), test=True)
        precheck = _state(states, "endpoint_precheck")

        assert precheck["fun"] == "kubeadm_orch.endpoint_reachable"
        assert precheck["endpoint"] == "k8s-api.test:6443"
        assert {"test": "bootstrap_guard"} in precheck["require"]

    def test_no_salt_runner_steps_remain(self, render_orch, orch_pillar):
        states = render_orch("orch/kubeadm/bootstrap", orch_pillar(), test=True)

        assert not [state for state in states if state["fun"] == "salt.runner"]

    def test_step_events_are_rendered_in_test_mode(self, render_orch, orch_pillar):
        states = render_orch("orch/kubeadm/bootstrap", orch_pillar(), test=True)
        ids = {state["id"] for state in states}

        assert {
            "bootstrap_start",
            "bootstrap_node_states",
            "bootstrap_preflight",
            "bootstrap_init",
            "bootstrap_healthy",
            "bootstrap_done",
        } <= ids

    def test_failure_event_is_not_rendered_in_test_mode(
        self, render_orch, orch_pillar
    ):
        # onfail treats test-mode `None` results as met, so the event would
        # fire on every dry run.
        states = render_orch("orch/kubeadm/bootstrap", orch_pillar(), test=True)

        assert "bootstrap_failed" not in {state["id"] for state in states}


    @pytest.mark.parametrize("enabled", [False, True])
    def test_init_dry_run_flag_is_forwarded(self, render_orch, orch_pillar, enabled):
        pillar = orch_pillar()
        if enabled:
            pillar["kubeadm"]["orchestrate"]["init_dry_run"] = True

        states = render_orch("orch/kubeadm/bootstrap", pillar, test=True)
        init = _state(states, "init_cluster")

        assert init["pillar"]["kubeadm"]["_init_dry_run"] is enabled


class TestOrchBootstrapGuard:
    def test_missing_cluster_allows_bootstrap(self, render_orch, orch_pillar):
        states = render_orch(
            "orch/kubeadm/bootstrap", orch_pillar(), cluster_exists=False
        )

        assert states[0]["fun"] == "test.succeed_without_changes"

    def test_runner_error_refuses_bootstrap(self, render_orch, orch_pillar):
        error = (
            "Exception occurred in runner kubeadm.cluster_exists: "
            "RuntimeError: Unable to verify cluster state on: master-1"
        )
        states = render_orch(
            "orch/kubeadm/bootstrap", orch_pillar(), cluster_exists=error
        )

        guard = states[0]
        assert guard["fun"] == "test.fail_without_changes"
        assert "unable to verify" in guard["name"].lower()
        assert "cluster exists" not in guard["name"].lower()

    def test_non_boolean_answer_refuses_bootstrap(self, render_orch, orch_pillar):
        states = render_orch(
            "orch/kubeadm/bootstrap", orch_pillar(), cluster_exists=None
        )

        assert states[0]["fun"] == "test.fail_without_changes"
