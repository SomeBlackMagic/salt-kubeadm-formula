"""Behavioral tests for the Phase 3 (worker join) kubeadm runner functions."""

import datetime
import hashlib
import json
from unittest.mock import MagicMock, call

import pytest


TOKEN = "abcdef.0123456789abcdef"


def _ok(stdout=""):
    return {"retcode": 0, "stdout": stdout, "stderr": ""}


def _node_item(name, ready=True, labels=None, annotations=None, taints=None):
    return {
        "metadata": {
            "name": name,
            "labels": labels or {},
            "annotations": annotations or {},
        },
        "spec": {"taints": taints} if taints else {},
        "status": {
            "conditions": [
                {"type": "Ready", "status": "True" if ready else "False"}
            ]
        },
    }


def _commands(run_on):
    return [" ".join(item.args[1]) for item in run_on.call_args_list]


class TestRunOn:
    @pytest.mark.parametrize("transport", ["minion", "ssh"])
    def test_command_is_one_shell_quoted_string(self, runner_mod, transport):
        # salt-ssh puts positional args on the salt-call command line; a
        # nested argv list breaks its shim. python_shell=False splits the
        # string with shlex, so the argv on the node is unchanged.
        runner_mod._cmd = MagicMock(return_value={"master-1": _ok("x")})

        result = runner_mod._run_on(
            "master-1", ["kubectl", "label", "node", "w 1", "a=b c"], transport
        )

        assert result["stdout"] == "x"
        runner_mod._cmd.assert_called_once_with(
            "master-1", "cmd.run_all",
            arg=["kubectl label node 'w 1' 'a=b c'"],
            kwarg={"python_shell": False},
            transport=transport,
        )


class TestPickSourceReadyIsOptional:
    def _healthy_without_node(self, runner_mod):
        runner_mod._cmd = MagicMock(return_value={"master-1": True})
        runner_mod._remote_http_ok = MagicMock(return_value=True)
        runner_mod._run_on = MagicMock(return_value={"retcode": 1})

    def test_ready_is_not_required_by_default(self, runner_mod):
        self._healthy_without_node(runner_mod)

        assert runner_mod.pick_source(
            "k8s-masters", "minion", source_ip="master-1"
        ) == "master-1"
        runner_mod._run_on.assert_not_called()

    def test_ready_can_be_required(self, runner_mod):
        self._healthy_without_node(runner_mod)

        with pytest.raises(RuntimeError, match="[Nn]o healthy"):
            runner_mod.pick_source(
                "k8s-masters", "minion", source_ip="master-1",
                require_ready=True,
            )


class TestNodes:
    def test_lists_nodes_with_ready_state(self, runner_mod):
        runner_mod._run_on = MagicMock(return_value=_ok(json.dumps({
            "items": [_node_item("worker-1"), _node_item("worker-2", False)]
        })))

        assert runner_mod.nodes("master-1", "ssh") == {
            "worker-1": {"ready": True},
            "worker-2": {"ready": False},
        }
        command = runner_mod._run_on.call_args.args[1]
        assert command[:3] == [
            "kubectl", "--kubeconfig", "/etc/kubernetes/admin.conf"
        ]
        assert runner_mod._run_on.call_args.args[2] == "ssh"

    def test_kubectl_failure_raises(self, runner_mod):
        runner_mod._run_on = MagicMock(
            return_value={"retcode": 1, "stdout": "", "stderr": "refused"}
        )

        with pytest.raises(RuntimeError, match="refused"):
            runner_mod.nodes("master-1")


class TestNodegroupList:
    def test_minion_uses_key_store(self, runner_mod):
        runner_mod._expected_members = MagicMock(return_value=["w-1", "w-2"])

        assert runner_mod._nodegroup_list("k8s-workers", "minion") == [
            "w-1", "w-2"
        ]

    def test_ssh_uses_ssh_list_nodegroups(self, runner_mod):
        runner_mod.__opts__ = {
            "ssh_list_nodegroups": {"k8s-workers": ["w-2", "w-1"]}
        }

        assert runner_mod._nodegroup_list("k8s-workers", "ssh") == [
            "w-1", "w-2"
        ]


class TestJoinPlan:
    @pytest.fixture(autouse=True)
    def _cluster(self, runner_mod):
        runner_mod.pick_source = MagicMock(return_value="master-1")
        runner_mod._nodegroup_list = MagicMock(
            return_value=["worker-1", "worker-2", "worker-3"]
        )
        runner_mod.nodes = MagicMock(
            return_value={"master-1": {"ready": True}, "worker-1": {"ready": True}}
        )

    def test_default_targets_are_unjoined_members(self, runner_mod):
        plan = runner_mod.join_plan(
            "k8s-masters", "k8s-workers", "minion",
            decommissioned=["worker-3"],
        )

        assert plan == {"source": "master-1", "targets": ["worker-2"]}
        runner_mod.pick_source.assert_called_once_with(
            "k8s-masters", "minion", source_ip=None, require_ready=False
        )

    @pytest.mark.parametrize(
        "targets", ["worker-3,worker-1", ["worker-3", "worker-1"]]
    )
    def test_explicit_targets_win_minus_decommissioned(
        self, runner_mod, targets
    ):
        plan = runner_mod.join_plan(
            "k8s-masters", "k8s-workers", "minion",
            targets=targets, decommissioned=["worker-3"],
        )

        assert plan["targets"] == ["worker-1"]

    def test_source_override_is_forwarded(self, runner_mod):
        runner_mod.join_plan(
            "k8s-masters", "k8s-workers", "ssh", source_ip="master-2"
        )

        runner_mod.pick_source.assert_called_once_with(
            "k8s-masters", "ssh", source_ip="master-2", require_ready=False
        )


class TestCaCertHash:
    def test_hash_is_sha256_of_subject_public_key_info(self, runner_mod):
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.x509.oid import NameOID

        key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "kubernetes")])
        now = datetime.datetime(2026, 1, 1)
        cert = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(key.public_key())
            .serial_number(1)
            .not_valid_before(now)
            .not_valid_after(now + datetime.timedelta(days=1))
            .sign(key, hashes.SHA256())
        )
        pem = cert.public_bytes(serialization.Encoding.PEM).decode()
        spki = key.public_key().public_bytes(
            serialization.Encoding.DER,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        runner_mod._cmd = MagicMock(return_value={"master-1": pem})

        assert runner_mod.ca_cert_hash("master-1") == (
            "sha256:" + hashlib.sha256(spki).hexdigest()
        )
        runner_mod._cmd.assert_called_once_with(
            "master-1", "file.read", arg=["/etc/kubernetes/pki/ca.crt"],
            transport="minion",
        )

    def test_unreadable_ca_raises(self, runner_mod):
        runner_mod._cmd = MagicMock(return_value={"master-1": False})

        with pytest.raises(RuntimeError, match="ca.crt"):
            runner_mod.ca_cert_hash("master-1")


class TestJoinNode:
    @pytest.fixture(autouse=True)
    def _source(self, runner_mod):
        runner_mod.ca_cert_hash = MagicMock(return_value="sha256:abc")

        def run_on(_node, command, _transport="minion"):
            if command[:3] == ["kubeadm", "token", "create"]:
                return _ok(TOKEN + "\n")
            return _ok()

        runner_mod._run_on = MagicMock(side_effect=run_on)
        runner_mod._cmd = MagicMock(return_value={
            "worker-1": {"kubeadm_|-join": {"result": True, "comment": "joined"}},
            "worker-2": {"kubeadm_|-join": {"result": True, "comment": "joined"}},
        })

    def test_fresh_token_is_passed_through_pillar(self, runner_mod):
        result = runner_mod.join_node(
            ["worker-1", "worker-2"], "master-1", "ssh",
            ignore_preflight_errors=["Swap"],
        )

        assert {node: value["result"] for node, value in result.items()} == {
            "worker-1": True, "worker-2": True,
        }
        create = runner_mod._run_on.call_args_list[0].args[1]
        assert create[:3] == ["kubeadm", "token", "create"]
        assert "--ttl" in create and create[create.index("--ttl") + 1] == "15m"
        runner_mod._cmd.assert_called_once_with(
            ["worker-1", "worker-2"],
            "state.apply",
            arg=["kubeadm.join"],
            kwarg={
                "pillar": {"kubeadm": {
                    "_join": {"token": TOKEN, "ca_cert_hashes": ["sha256:abc"]},
                    "_ignore_preflight_errors": ["Swap"],
                }},
                "test": False,
            },
            transport="ssh",
            tgt_type="list",
        )

    def test_token_is_deleted_after_use(self, runner_mod):
        runner_mod.join_node(["worker-1"], "master-1")

        # By token ID only: the secret part must never reach argv (`ps`).
        assert runner_mod._run_on.call_args_list[-1].args[1] == [
            "kubeadm", "token", "delete", TOKEN.split(".")[0]
        ]

    def test_token_secret_never_reaches_a_command_line(self, runner_mod):
        runner_mod.join_node(["worker-1"], "master-1")

        for call in runner_mod._run_on.call_args_list:
            assert TOKEN not in repr(call.args[1])

    def test_token_is_deleted_when_apply_raises(self, runner_mod):
        runner_mod._cmd = MagicMock(side_effect=OSError("ssh broke"))

        with pytest.raises(OSError):
            runner_mod.join_node(["worker-1"], "master-1")

        assert runner_mod._run_on.call_args_list[-1].args[1][:3] == [
            "kubeadm", "token", "delete"
        ]

    def test_result_never_contains_the_token(self, runner_mod):
        runner_mod._cmd = MagicMock(return_value={
            "worker-1": {"x": {"result": False, "comment": f"bad {TOKEN}"}},
        })

        result = runner_mod.join_node(["worker-1"], "master-1")

        assert result["worker-1"]["result"] is False
        assert TOKEN not in repr(result)

    def test_missing_or_broken_replies_fail_the_node(self, runner_mod):
        runner_mod._cmd = MagicMock(return_value={
            "worker-1": ["Rendering SLS failed"],
        })

        result = runner_mod.join_node(["worker-1", "worker-2"], "master-1")

        assert result["worker-1"]["result"] is False
        assert result["worker-2"]["result"] is False
        assert "no reply" in result["worker-2"]["comment"]

    def test_unexpected_token_output_is_rejected(self, runner_mod):
        runner_mod._run_on = MagicMock(return_value=_ok("garbage"))

        with pytest.raises(RuntimeError, match="token"):
            runner_mod.join_node(["worker-1"], "master-1")
        runner_mod._cmd.assert_not_called()

    def test_test_mode_issues_no_token(self, runner_mod):
        runner_mod._cmd = MagicMock(return_value={
            "worker-1": {"x": {"result": None, "comment": "would join"}},
        })

        result = runner_mod.join_node(["worker-1"], "master-1", test=True)

        assert result["worker-1"]["result"] is None
        runner_mod._run_on.assert_not_called()
        kwarg = runner_mod._cmd.call_args.kwargs["kwarg"]
        assert kwarg["test"] is True
        assert kwarg["pillar"]["kubeadm"]["_join"]["token"] != TOKEN


class TestNodeStatus:
    @pytest.fixture(autouse=True)
    def _cluster(self, runner_mod):
        runner_mod.nodes = MagicMock(return_value={
            "worker-1": {"ready": True}, "worker-2": {"ready": False},
        })

        def cmd(_target, fun, **_kwargs):
            if fun == "file.file_exists":
                return {"worker-1": True, "worker-2": True, "worker-3": False}
            return {"worker-1": True, "worker-2": True, "worker-3": False}

        runner_mod._cmd = MagicMock(side_effect=cmd)

    def test_registered_nodes_pass_without_ready(self, runner_mod):
        assert runner_mod.node_status(
            "master-1", ["worker-1", "worker-2"]
        ) == {"worker-1": "", "worker-2": ""}

    def test_ready_is_checked_with_wait_ready(self, runner_mod):
        status = runner_mod.node_status(
            "master-1", ["worker-1", "worker-2"], wait_ready=True
        )

        assert status["worker-1"] == ""
        assert "NotReady" in status["worker-2"]

    def test_missing_kubelet_conf_and_node_are_reported(self, runner_mod):
        status = runner_mod.node_status("master-1", ["worker-3"])

        assert "kubelet.conf" in status["worker-3"]
        assert "not registered" in status["worker-3"]


class TestNodeMeta:
    @pytest.fixture(autouse=True)
    def _cluster(self, runner_mod):
        runner_mod._cmd = MagicMock(return_value={"worker-1": {
            "node": {
                "role": "worker",
                "labels": {"b": None, "c": True},
                "taints": {
                    "dedicated": {"value": "ingress", "effect": "NoSchedule"}
                },
            },
            "roles": {"worker": {"labels": {"a": "1", "b": "x"}}},
        }})
        self.node = _node_item(
            "worker-1",
            labels={"a": "1", "old": "y", "foreign": "z"},
            annotations={
                "kubeadm.salt/managed-labels": json.dumps(["a", "old"]),
                "kubeadm.salt/managed-taints": json.dumps(["gone:NoExecute"]),
            },
            taints=[
                {"key": "gone", "effect": "NoExecute"},
                {"key": "node.kubernetes.io/not-ready", "effect": "NoSchedule"},
            ],
        )

        def run_on(_node, command, _transport="minion"):
            if "get" in command:
                return _ok(json.dumps(self.node))
            return _ok()

        runner_mod._run_on = MagicMock(side_effect=run_on)

    def test_reconciles_only_managed_labels_and_taints(self, runner_mod):
        result = runner_mod.node_meta("master-1", "worker-1")

        assert result == {
            "labels": {"set": {"c": "true"}, "removed": ["old"]},
            "taints": {
                "added": ["dedicated=ingress:NoSchedule"],
                "removed": ["gone:NoExecute"],
            },
        }
        commands = _commands(runner_mod._run_on)
        prefix = "kubectl --kubeconfig /etc/kubernetes/admin.conf "
        assert prefix + "label node worker-1 --overwrite c=true old-" in commands
        assert (
            prefix + "taint node worker-1 --overwrite "
            "dedicated=ingress:NoSchedule gone:NoExecute-"
        ) in commands
        annotate = next(c for c in commands if " annotate " in c)
        assert 'kubeadm.salt/managed-labels=["a", "c"]' in annotate
        assert 'kubeadm.salt/managed-taints=["dedicated:NoSchedule"]' in annotate
        assert all("foreign" not in command for command in commands)
        assert all("not-ready" not in command for command in commands)

    def test_pillar_is_read_unmasked(self, runner_mod):
        # Salt 3008 returns every pillar string as "**********" to remote
        # callers unless unmask=True.
        runner_mod.node_meta("master-1", "worker-1")

        runner_mod._cmd.assert_called_once_with(
            "worker-1", "pillar.get", arg=["kubeadm"],
            kwarg={"unmask": True}, transport="minion",
        )

    def test_salt_without_unmask_falls_back(self, runner_mod):
        pillar = runner_mod._cmd.return_value
        runner_mod._cmd = MagicMock(side_effect=[
            {"worker-1": "Passed invalid arguments to pillar.get: "
                         "get() got an unexpected keyword argument 'unmask'"},
            pillar,
        ])

        result = runner_mod.node_meta("master-1", "worker-1")

        assert result["labels"]["set"] == {"c": "true"}
        assert runner_mod._cmd.call_args_list[1].kwargs.get("kwarg") is None

    def test_unreachable_node_removes_nothing(self, runner_mod):
        runner_mod._cmd = MagicMock(return_value={})

        with pytest.raises(RuntimeError, match="Unable to read"):
            runner_mod.node_meta("master-1", "worker-1")
        assert all(" label " not in c for c in _commands(runner_mod._run_on))

    def test_masked_pillar_is_refused(self, runner_mod):
        runner_mod._cmd = MagicMock(return_value={"worker-1": {
            "node": {"role": "**********", "labels": {"a": "**********"}},
        }})

        with pytest.raises(RuntimeError, match="masked"):
            runner_mod.node_meta("master-1", "worker-1")
        assert all(" label " not in c for c in _commands(runner_mod._run_on))

    def test_test_mode_only_reads(self, runner_mod):
        result = runner_mod.node_meta("master-1", "worker-1", test=True)

        assert result["labels"]["set"] == {"c": "true"}
        assert all(" get " in c for c in _commands(runner_mod._run_on))

    def test_in_sync_node_is_not_touched(self, runner_mod):
        self.node = _node_item(
            "worker-1",
            labels={"a": "1", "c": "true"},
            annotations={
                "kubeadm.salt/managed-labels": json.dumps(["a", "c"]),
                "kubeadm.salt/managed-taints": json.dumps(
                    ["dedicated:NoSchedule"]
                ),
            },
            taints=[{
                "key": "dedicated", "value": "ingress", "effect": "NoSchedule"
            }],
        )

        result = runner_mod.node_meta("master-1", "worker-1")

        assert result == {
            "labels": {"set": {}, "removed": []},
            "taints": {"added": [], "removed": []},
        }
        assert all(" get " in c for c in _commands(runner_mod._run_on))


class TestJoinPrecheck:
    @pytest.fixture(autouse=True)
    def _cluster(self, runner_mod):
        runner_mod.nodes = MagicMock(return_value={
            "worker-1": {"ready": True}, "worker-2": {"ready": False},
        })
        runner_mod._run_on = MagicMock(return_value=_ok())

    def test_free_targets_pass(self, runner_mod):
        assert runner_mod.join_precheck("master-1", ["worker-3"]) == {
            "deleted": []
        }

    def test_registered_target_is_refused(self, runner_mod):
        with pytest.raises(RuntimeError, match="remove-node"):
            runner_mod.join_precheck("master-1", ["worker-2"])

    def test_replace_deletes_notready_node(self, runner_mod):
        result = runner_mod.join_precheck(
            "master-1", ["worker-2"], replace=True
        )

        assert result == {"deleted": ["worker-2"]}
        assert _commands(runner_mod._run_on) == [
            "kubectl --kubeconfig /etc/kubernetes/admin.conf "
            "delete node worker-2"
        ]

    def test_replace_never_deletes_ready_node(self, runner_mod):
        with pytest.raises(RuntimeError, match="Ready"):
            runner_mod.join_precheck("master-1", ["worker-1"], replace=True)
        runner_mod._run_on.assert_not_called()

    def test_replace_in_test_mode_deletes_nothing(self, runner_mod):
        result = runner_mod.join_precheck(
            "master-1", ["worker-2"], replace=True, test=True
        )

        assert result == {"deleted": ["worker-2"]}
        runner_mod._run_on.assert_not_called()


class TestJoinCleanup:
    @pytest.fixture(autouse=True)
    def _cluster(self, runner_mod):
        runner_mod.node_status = MagicMock(return_value={
            "worker-1": "", "worker-2": "kubelet.conf missing",
        })
        runner_mod._cmd = MagicMock(return_value={"worker-2": {}})
        runner_mod._run_on = MagicMock(return_value=_ok())

    def test_only_failed_nodes_are_reset_and_deleted(self, runner_mod):
        result = runner_mod.join_cleanup(
            "master-1", ["worker-1", "worker-2"], "ssh"
        )

        assert result == {"reset": ["worker-2"], "kept": []}
        runner_mod._cmd.assert_called_once_with(
            "worker-2",
            "state.apply",
            arg=["kubeadm.reset"],
            kwarg={"pillar": {"kubeadm": {"confirm_reset": True}}},
            transport="ssh",
        )
        assert runner_mod._run_on.call_args == call(
            "master-1",
            [
                "kubectl", "--kubeconfig", "/etc/kubernetes/admin.conf",
                "delete", "node", "worker-2", "--ignore-not-found",
            ],
            "ssh",
        )

    def test_keep_failed_leaves_nodes_for_debugging(self, runner_mod):
        result = runner_mod.join_cleanup(
            "master-1", ["worker-1", "worker-2"], keep_failed=True
        )

        assert result == {"reset": [], "kept": ["worker-2"]}
        runner_mod._cmd.assert_not_called()
        runner_mod._run_on.assert_not_called()

    def test_test_mode_changes_nothing(self, runner_mod):
        result = runner_mod.join_cleanup(
            "master-1", ["worker-1", "worker-2"], test=True
        )

        assert result == {"reset": ["worker-2"], "kept": []}
        runner_mod._cmd.assert_not_called()
        runner_mod._run_on.assert_not_called()
