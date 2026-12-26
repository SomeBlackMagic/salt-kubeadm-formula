"""Behavioral tests for the master-side kubeadm orchestration states."""

from unittest.mock import MagicMock

import pytest


class TestEvent:
    def _bus(self, orch_state_mod):
        return orch_state_mod.salt.utils.event.get_master_event.return_value

    def test_fires_tag_on_master_bus(self, orch_state_mod):
        result = orch_state_mod.event(
            "start", tag="kubeadm/bootstrap/start/master-1", data={"a": 1}
        )

        assert result["result"] is True
        assert result["changes"] == {}
        orch_state_mod.salt.utils.event.get_master_event.assert_called_once_with(
            orch_state_mod.__opts__, "/var/run/salt/master", listen=False
        )
        self._bus(orch_state_mod).fire_event.assert_called_once_with(
            {"a": 1}, "kubeadm/bootstrap/start/master-1"
        )
        self._bus(orch_state_mod).destroy.assert_called_once()

    def test_test_mode_fires_under_test_prefix(self, orch_state_mod):
        orch_state_mod.__opts__["test"] = True

        result = orch_state_mod.event(
            "done", tag="kubeadm/bootstrap/done/master-1"
        )

        assert result["result"] is True
        assert "kubeadm/test/bootstrap/done/master-1" in result["comment"]
        self._bus(orch_state_mod).fire_event.assert_called_once_with(
            {"test": True}, "kubeadm/test/bootstrap/done/master-1"
        )

    def test_failed_fire_is_reported(self, orch_state_mod):
        self._bus(orch_state_mod).fire_event.return_value = False

        result = orch_state_mod.event("x", tag="kubeadm/bootstrap/x/master-1")

        assert result["result"] is False


class TestEndpointReachable:
    @pytest.mark.parametrize("test_mode", [False, True])
    def test_reachable_endpoint_passes_in_both_modes(
        self, orch_state_mod, test_mode
    ):
        orch_state_mod.__opts__["test"] = test_mode

        result = orch_state_mod.endpoint_reachable(
            "precheck", endpoint="k8s-api.test:6443"
        )

        assert result["result"] is True
        assert result["changes"] == {}
        orch_state_mod.__salt__["saltutil.runner"].assert_called_once_with(
            "kubeadm.endpoint_precheck", endpoint="k8s-api.test:6443", timeout=3
        )

    @pytest.mark.parametrize("test_mode", [False, True])
    def test_unreachable_endpoint_fails_in_both_modes(
        self, orch_state_mod, test_mode
    ):
        orch_state_mod.__opts__["test"] = test_mode
        orch_state_mod.__salt__["saltutil.runner"].return_value = (
            "Exception occurred in runner kubeadm.endpoint_precheck: "
            "RuntimeError: Unable to connect to controlPlaneEndpoint"
        )

        result = orch_state_mod.endpoint_reachable(
            "precheck", endpoint="k8s-api.test:6443"
        )

        assert result["result"] is False
        assert "Unable to connect" in result["comment"]

    def test_runner_exception_fails(self, orch_state_mod):
        orch_state_mod.__salt__["saltutil.runner"].side_effect = RuntimeError(
            "Unable to resolve controlPlaneEndpoint"
        )

        result = orch_state_mod.endpoint_reachable(
            "precheck", endpoint="k8s-api.test:6443"
        )

        assert result["result"] is False
        assert "Unable to resolve" in result["comment"]


TARGETS = ["worker-1", "worker-2"]


def _runner(orch_state_mod, results):
    """Dispatch saltutil.runner calls by function name."""

    def run(fun, **kwargs):
        value = results[fun]
        return value(**kwargs) if callable(value) else value

    orch_state_mod.__salt__["saltutil.runner"] = MagicMock(side_effect=run)
    return orch_state_mod.__salt__["saltutil.runner"]


class TestJoinPrecheck:
    def test_free_targets_pass(self, orch_state_mod):
        runner = _runner(orch_state_mod, {"kubeadm.join_precheck": {"deleted": []}})

        result = orch_state_mod.join_precheck(
            "precheck", source="master-1", targets=TARGETS, transport="ssh"
        )

        assert result["result"] is True
        assert result["changes"] == {}
        runner.assert_called_once_with(
            "kubeadm.join_precheck", source="master-1", targets=TARGETS,
            transport="ssh", replace=False, test=False,
        )

    def test_runner_error_string_fails(self, orch_state_mod):
        _runner(orch_state_mod, {
            "kubeadm.join_precheck": "RuntimeError: worker-1 is registered",
        })

        result = orch_state_mod.join_precheck(
            "precheck", source="master-1", targets=TARGETS
        )

        assert result["result"] is False
        assert "worker-1 is registered" in result["comment"]

    def test_replaced_nodes_are_reported(self, orch_state_mod):
        _runner(orch_state_mod, {
            "kubeadm.join_precheck": {"deleted": ["worker-2"]},
        })

        result = orch_state_mod.join_precheck(
            "precheck", source="master-1", targets=TARGETS, replace=True
        )

        assert result["result"] is True
        assert result["changes"] == {"deleted": ["worker-2"]}

    def test_test_mode_reports_would_delete(self, orch_state_mod):
        orch_state_mod.__opts__["test"] = True
        runner = _runner(orch_state_mod, {
            "kubeadm.join_precheck": {"deleted": ["worker-2"]},
        })

        result = orch_state_mod.join_precheck(
            "precheck", source="master-1", targets=TARGETS, replace=True
        )

        assert result["result"] is None
        assert result["changes"] == {}
        assert runner.call_args.kwargs["test"] is True


class TestNodesJoined:
    def test_all_joined(self, orch_state_mod):
        runner = _runner(orch_state_mod, {"kubeadm.join_node": {
            "worker-1": {"result": True, "comment": "ok"},
            "worker-2": {"result": True, "comment": "ok"},
        }})

        result = orch_state_mod.nodes_joined(
            "join", source="master-1", targets=TARGETS,
            ignore_preflight_errors=["Swap"],
        )

        assert result["result"] is True
        assert result["changes"] == {"joined": TARGETS}
        runner.assert_called_once_with(
            "kubeadm.join_node", targets=TARGETS, source="master-1",
            transport="minion", test=False, ignore_preflight_errors=["Swap"],
        )

    def test_any_failed_node_fails_the_batch(self, orch_state_mod):
        _runner(orch_state_mod, {"kubeadm.join_node": {
            "worker-1": {"result": True, "comment": "ok"},
            "worker-2": {"result": False, "comment": "preflight failed"},
        }})

        result = orch_state_mod.nodes_joined(
            "join", source="master-1", targets=TARGETS
        )

        assert result["result"] is False
        assert "worker-2" in result["comment"]
        assert "preflight failed" in result["comment"]

    def test_test_mode_returns_none_with_preview(self, orch_state_mod):
        orch_state_mod.__opts__["test"] = True
        runner = _runner(orch_state_mod, {"kubeadm.join_node": {
            "worker-1": {"result": None, "comment": "Would join"},
        }})

        result = orch_state_mod.nodes_joined(
            "join", source="master-1", targets=["worker-1"]
        )

        assert result["result"] is None
        assert "Would join" in result["comment"]
        assert runner.call_args.kwargs["test"] is True

    def test_runner_error_fails(self, orch_state_mod):
        _runner(orch_state_mod, {"kubeadm.join_node": "Exception: boom"})

        result = orch_state_mod.nodes_joined(
            "join", source="master-1", targets=TARGETS
        )

        assert result["result"] is False
        assert "boom" in result["comment"]


class TestNodesRegistered:
    def test_passes_when_all_nodes_ok(self, orch_state_mod):
        runner = _runner(orch_state_mod, {
            "kubeadm.node_status": {"worker-1": "", "worker-2": ""},
        })

        result = orch_state_mod.nodes_registered(
            "post", source="master-1", targets=TARGETS, wait_ready=True,
            interval=0,
        )

        assert result["result"] is True
        runner.assert_called_once_with(
            "kubeadm.node_status", source="master-1", targets=TARGETS,
            transport="minion", wait_ready=True,
        )

    def test_retries_then_fails(self, orch_state_mod):
        runner = _runner(orch_state_mod, {
            "kubeadm.node_status": {"worker-1": "", "worker-2": "NotReady"},
        })

        result = orch_state_mod.nodes_registered(
            "post", source="master-1", targets=TARGETS, retries=3, interval=0
        )

        assert result["result"] is False
        assert "worker-2: NotReady" in result["comment"]
        assert runner.call_count == 3

    def test_test_mode_skips_checks_on_unjoined_nodes(self, orch_state_mod):
        orch_state_mod.__opts__["test"] = True
        runner = _runner(orch_state_mod, {})

        result = orch_state_mod.nodes_registered(
            "post", source="master-1", targets=TARGETS
        )

        assert result["result"] is None
        runner.assert_not_called()


class TestNodeMeta:
    def test_changes_are_collected_per_node(self, orch_state_mod):
        changed = {
            "labels": {"set": {"a": "1"}, "removed": []},
            "taints": {"added": [], "removed": []},
        }
        same = {
            "labels": {"set": {}, "removed": []},
            "taints": {"added": [], "removed": []},
        }
        runner = _runner(orch_state_mod, {
            "kubeadm.node_meta": lambda node, **_kw: (
                changed if node == "worker-1" else same
            ),
        })

        result = orch_state_mod.node_meta(
            "meta", source="master-1", targets=TARGETS
        )

        assert result["result"] is True
        assert result["changes"] == {"worker-1": changed}
        runner.assert_any_call(
            "kubeadm.node_meta", source="master-1", node="worker-2",
            transport="minion", test=False,
        )

    def test_test_mode_without_node_is_none(self, orch_state_mod):
        orch_state_mod.__opts__["test"] = True
        _runner(orch_state_mod, {
            "kubeadm.node_meta": "RuntimeError: node worker-1 not found",
        })

        result = orch_state_mod.node_meta(
            "meta", source="master-1", targets=["worker-1"]
        )

        assert result["result"] is None
        assert "after join" in result["comment"]

    def test_failure_fails(self, orch_state_mod):
        _runner(orch_state_mod, {"kubeadm.node_meta": "RuntimeError: nope"})

        result = orch_state_mod.node_meta(
            "meta", source="master-1", targets=["worker-1"]
        )

        assert result["result"] is False


class TestJoinCleanup:
    def test_reset_nodes_are_changes(self, orch_state_mod):
        runner = _runner(orch_state_mod, {
            "kubeadm.join_cleanup": {"reset": ["worker-2"], "kept": []},
        })

        result = orch_state_mod.join_cleanup(
            "cleanup", source="master-1", targets=TARGETS, keep_failed=False
        )

        assert result["result"] is True
        assert result["changes"] == {"reset": ["worker-2"]}
        runner.assert_called_once_with(
            "kubeadm.join_cleanup", source="master-1", targets=TARGETS,
            transport="minion", keep_failed=False, test=False,
        )

    def test_kept_nodes_are_reported(self, orch_state_mod):
        _runner(orch_state_mod, {
            "kubeadm.join_cleanup": {"reset": [], "kept": ["worker-2"]},
        })

        result = orch_state_mod.join_cleanup(
            "cleanup", source="master-1", targets=TARGETS, keep_failed=True
        )

        assert result["result"] is True
        assert "worker-2" in result["comment"]


class TestFailureBudget:
    def test_within_budget_passes(self, orch_state_mod):
        _runner(orch_state_mod, {
            "kubeadm.node_status": {"worker-1": "", "worker-2": "missing"},
        })

        result = orch_state_mod.failure_budget(
            "budget", source="master-1", targets=TARGETS, max_fail=1
        )

        assert result["result"] is True

    def test_exceeded_budget_stops(self, orch_state_mod):
        _runner(orch_state_mod, {
            "kubeadm.node_status": {"worker-1": "x", "worker-2": "y"},
        })

        result = orch_state_mod.failure_budget(
            "budget", source="master-1", targets=TARGETS, max_fail=1
        )

        assert result["result"] is False
        assert "2" in result["comment"]

    def test_test_mode_does_not_count(self, orch_state_mod):
        orch_state_mod.__opts__["test"] = True
        runner = _runner(orch_state_mod, {})

        result = orch_state_mod.failure_budget(
            "budget", source="master-1", targets=TARGETS, max_fail=0
        )

        assert result["result"] is None
        runner.assert_not_called()
