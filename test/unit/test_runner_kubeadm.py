"""Behavioral tests for the Phase 2 kubeadm runner."""

from unittest.mock import MagicMock

import pytest


class TestTransport:
    def test_minion_uses_local_client(self, runner_mod):
        client = runner_mod._client("minion")

        assert client is runner_mod.salt.client.LocalClient.return_value

    def test_ssh_uses_ssh_client(self, runner_mod):
        client = runner_mod._client("ssh")

        assert client is runner_mod.salt.client.ssh.client.SSHClient.return_value

    def test_unknown_transport_is_rejected(self, runner_mod):
        with pytest.raises(ValueError, match="Unknown transport"):
            runner_mod._client("telnet")

    def test_cmd_forwards_arguments_to_selected_client(self, runner_mod):
        client = MagicMock()
        runner_mod._client = MagicMock(return_value=client)

        result = runner_mod._cmd(
            "master-1",
            "file.file_exists",
            arg=["/etc/kubernetes/admin.conf"],
            kwarg={"follow_symlinks": True},
            transport="ssh",
        )

        assert result is client.cmd.return_value
        client.cmd.assert_called_once_with(
            "master-1",
            "file.file_exists",
            arg=["/etc/kubernetes/admin.conf"],
            kwarg={"follow_symlinks": True},
        )


class TestClusterExists:
    @pytest.fixture(autouse=True)
    def _members(self, runner_mod):
        runner_mod._expected_members = MagicMock(return_value=["master-1"])

    def test_no_cluster_signal_returns_false(self, runner_mod):
        runner_mod._http_check = MagicMock(return_value=False)
        runner_mod._cmd = MagicMock(
            side_effect=[{"master-1": False}, {"master-1": False}]
        )

        assert runner_mod.cluster_exists("k8s-masters", "minion") is False

    def test_ready_endpoint_is_a_cluster_signal(self, runner_mod):
        runner_mod._http_check = MagicMock(return_value=True)
        runner_mod._cmd = MagicMock(return_value={"master-1": False})

        assert runner_mod.cluster_exists("k8s-masters", "minion") is True

    @pytest.mark.parametrize(
        "responses",
        [
            [{"master-1": True}, {"master-1": False}],
            [{"master-1": False}, {"master-1": True}],
        ],
        ids=["admin-conf", "etcd-manifest"],
    )
    def test_local_file_signal_detects_cluster_when_lb_is_down(
        self, runner_mod, responses
    ):
        runner_mod._http_check = MagicMock(return_value=False)
        runner_mod._cmd = MagicMock(side_effect=responses)

        assert runner_mod.cluster_exists("k8s-masters", "minion") is True

    def test_checks_endpoint_and_local_files(self, runner_mod):
        runner_mod._http_check = MagicMock(return_value=True)
        runner_mod._cmd = MagicMock(return_value={"master-1": False})

        runner_mod.cluster_exists("k8s-masters", "minion")

        runner_mod._http_check.assert_called_once()
        assert runner_mod._cmd.call_count == 2


class TestClusterExistsFailClosed:
    """An unverifiable answer must never be read as "no cluster"."""

    @pytest.fixture(autouse=True)
    def _setup(self, runner_mod):
        runner_mod._http_check = MagicMock(return_value=False)
        runner_mod._expected_members = MagicMock(return_value=["master-1"])

    def test_empty_reply_is_refused(self, runner_mod):
        runner_mod._cmd = MagicMock(return_value={})

        with pytest.raises(RuntimeError, match="Unable to verify"):
            runner_mod.cluster_exists("k8s-masters", "minion")

    def test_missing_minion_is_refused(self, runner_mod):
        runner_mod._expected_members.return_value = ["master-1", "master-2"]
        runner_mod._cmd = MagicMock(return_value={"master-1": False})

        with pytest.raises(RuntimeError, match="master-2"):
            runner_mod.cluster_exists("k8s-masters", "minion")

    def test_ssh_error_reply_is_refused(self, runner_mod):
        runner_mod._expected_members.return_value = None
        runner_mod._cmd = MagicMock(
            return_value={"master-1": {"stderr": "Permission denied", "retcode": 255}}
        )

        with pytest.raises(RuntimeError, match="master-1"):
            runner_mod.cluster_exists("k8s-masters", "ssh")

    def test_string_error_reply_is_refused(self, runner_mod):
        runner_mod._cmd = MagicMock(
            return_value={"master-1": "'file.file_exists' is not available."}
        )

        with pytest.raises(RuntimeError, match="Unable to verify"):
            runner_mod.cluster_exists("k8s-masters", "minion")

    def test_ready_endpoint_wins_over_unverifiable_nodes(self, runner_mod):
        runner_mod._http_check.return_value = True
        runner_mod._cmd = MagicMock(return_value={})

        assert runner_mod.cluster_exists("k8s-masters", "minion") is True

    def test_complete_negative_reply_is_no_cluster(self, runner_mod):
        runner_mod._cmd = MagicMock(return_value={"master-1": False})

        assert runner_mod.cluster_exists("k8s-masters", "minion") is False


class TestExpectedMembers:
    def test_minion_resolves_nodegroup_through_ckminions(self, runner_mod):
        minions = runner_mod.salt.utils.minions
        minions.nodegroup_comp.return_value = ["L@master-1,master-2"]
        minions.CkMinions.return_value.check_minions.return_value = {
            "minions": ["master-2", "master-1"],
            "missing": [],
        }
        runner_mod.__opts__ = {"nodegroups": {"k8s-masters": "L@master-1,master-2"}}

        assert runner_mod._expected_members("k8s-masters", "minion") == [
            "master-1",
            "master-2",
        ]
        minions.CkMinions.return_value.check_minions.assert_called_once_with(
            ["L@master-1,master-2"], "compound"
        )

    def test_unknown_nodegroup_is_rejected(self, runner_mod):
        runner_mod.__opts__ = {"nodegroups": {}}

        with pytest.raises(RuntimeError, match="Unknown nodegroup"):
            runner_mod._expected_members("k8s-masters", "minion")

    def test_ssh_relies_on_per_target_replies(self, runner_mod):
        assert runner_mod._expected_members("k8s-masters", "ssh") is None


class TestEndpointPrecheck:
    def test_resolvable_open_endpoint_passes(self, runner_mod):
        runner_mod.socket = MagicMock()
        runner_mod.socket.getaddrinfo.return_value = [
            (2, 1, 6, "", ("10.0.0.10", 6443))
        ]

        assert runner_mod.endpoint_precheck("k8s-api.test:6443") is True
        runner_mod.socket.getaddrinfo.assert_called()
        runner_mod.socket.create_connection.assert_called()

    def test_unreachable_endpoint_fails(self, runner_mod):
        runner_mod.socket = MagicMock()
        runner_mod.socket.getaddrinfo.return_value = [
            (2, 1, 6, "", ("10.0.0.10", 6443))
        ]
        runner_mod.socket.create_connection.side_effect = OSError(
            "connection refused"
        )

        with pytest.raises(RuntimeError, match="Unable to connect"):
            runner_mod.endpoint_precheck("k8s-api.test:6443")


class TestPickInitNode:
    def test_source_override_wins(self, runner_mod):
        runner_mod._nodegroup_members = MagicMock(return_value=["master-1"])

        assert runner_mod.pick_init_node("k8s-masters", "master-3") == "master-3"

    def test_first_nodegroup_member_is_default(self, runner_mod):
        runner_mod._nodegroup_members = MagicMock(
            return_value=["master-1", "master-2"]
        )

        assert runner_mod.pick_init_node("k8s-masters", None) == "master-1"


class TestPickSource:
    def test_picks_first_healthy_master(self, runner_mod):
        runner_mod._nodegroup_members = MagicMock(
            return_value=["master-1", "master-2", "master-3"]
        )
        runner_mod._check_master_health = MagicMock(side_effect=[False, True])

        assert runner_mod.pick_source("k8s-masters", "minion") == "master-2"

    def test_healthy_source_override_wins(self, runner_mod):
        runner_mod._check_master_health = MagicMock(return_value=True)

        assert (
            runner_mod.pick_source("k8s-masters", "ssh", source_ip="master-3")
            == "master-3"
        )

    def test_unhealthy_source_override_is_rejected(self, runner_mod):
        runner_mod._check_master_health = MagicMock(return_value=False)

        with pytest.raises(Exception, match="[Nn]o healthy"):
            runner_mod.pick_source(
                "k8s-masters", "minion", source_ip="master-3"
            )

    def test_no_healthy_master_is_rejected(self, runner_mod):
        runner_mod._nodegroup_members = MagicMock(
            return_value=["master-1", "master-2"]
        )
        runner_mod._check_master_health = MagicMock(return_value=False)

        with pytest.raises(Exception, match="[Nn]o healthy"):
            runner_mod.pick_source("k8s-masters", "minion")
