"""Behavioral tests for the master-side kubeadm orchestration states."""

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
