"""Behavioral tests for the Phase 2 custom kubeadm states."""

from pathlib import Path
from unittest.mock import MagicMock


def _command_text(call):
    command = call.args[0] if call.args else call.kwargs["cmd"]
    return " ".join(command) if isinstance(command, list) else command


class TestKubeadmPreflight:
    def test_runs_preflight_and_pulls_images(self, state_mod):
        state_mod.__salt__["cmd.run_all"].side_effect = [
            {"retcode": 0, "stdout": "preflight ok", "stderr": ""},
            {"retcode": 0, "stdout": "images pulled", "stderr": ""},
        ]

        result = state_mod.preflight(
            name="preflight",
            config="/etc/kubernetes/kubeadm/init.yaml",
            pull_images=True,
        )

        assert result["result"] is True
        calls = state_mod.__salt__["cmd.run_all"].call_args_list
        assert len(calls) == 2
        assert "kubeadm init phase preflight" in _command_text(calls[0])
        assert "--config /etc/kubernetes/kubeadm/init.yaml" in _command_text(
            calls[0]
        )
        assert "kubeadm config images pull" in _command_text(calls[1])
        assert "--config /etc/kubernetes/kubeadm/init.yaml" in _command_text(
            calls[1]
        )

    def test_preflight_failure_does_not_pull_images(self, state_mod):
        state_mod.__salt__["cmd.run_all"].return_value = {
            "retcode": 1,
            "stdout": "",
            "stderr": "preflight failed",
        }

        result = state_mod.preflight(
            name="preflight",
            config="/etc/kubernetes/kubeadm/init.yaml",
            pull_images=True,
        )

        assert result["result"] is False
        assert "preflight failed" in result["comment"]
        assert state_mod.__salt__["cmd.run_all"].call_count == 1

    def test_ignored_errors_are_explicit(self, state_mod):
        state_mod.__salt__["cmd.run_all"].return_value = {
            "retcode": 0,
            "stdout": "preflight ok",
            "stderr": "",
        }

        state_mod.preflight(
            name="preflight",
            config="/etc/kubernetes/kubeadm/init.yaml",
            pull_images=False,
            ignore_preflight_errors=["SystemVerification"],
        )

        command = _command_text(
            state_mod.__salt__["cmd.run_all"].call_args
        )
        assert "--ignore-preflight-errors=SystemVerification" in command

    def test_test_mode_is_non_mutating(self, state_mod):
        state_mod.__opts__["test"] = True

        result = state_mod.preflight(
            name="preflight",
            config="/etc/kubernetes/kubeadm/init.yaml",
            pull_images=True,
        )

        assert result["result"] is None
        assert "would" in result["comment"].lower()
        state_mod.__salt__["cmd.run"].assert_not_called()
        state_mod.__salt__["cmd.run_all"].assert_not_called()


class TestKubeadmInitialized:
    def test_already_initialized_no_changes(self, state_mod):
        state_mod.__salt__["file.file_exists"].return_value = True

        result = state_mod.initialized(
            name="init", config="/etc/kubernetes/kubeadm/init.yaml"
        )

        assert result["result"] is True
        assert result["changes"] == {}
        assert "already initialized" in result["comment"].lower()
        state_mod.__salt__["file.file_exists"].assert_called_once_with(
            "/etc/kubernetes/admin.conf"
        )
        state_mod.__salt__["cmd.run_all"].assert_not_called()

    def test_init_runs_kubeadm(self, state_mod):
        state_mod.__salt__["cmd.run_all"].return_value = {
            "retcode": 0,
            "stdout": "initialized",
            "stderr": "",
        }

        result = state_mod.initialized(
            name="init",
            config="/etc/kubernetes/kubeadm/init.yaml",
            upload_certs=True,
            ignore_preflight_errors=["SystemVerification"],
        )

        assert result["result"] is True
        assert result["changes"]
        state_mod.__salt__["cmd.run_all"].assert_called_once_with(
            [
                "kubeadm",
                "init",
                "--config",
                "/etc/kubernetes/kubeadm/init.yaml",
                "--upload-certs",
                "--ignore-preflight-errors=SystemVerification",
            ],
            python_shell=False,
            redirect_stderr=False,
        )

    def test_skip_phases_external_proxy(self, state_mod):
        state_mod.__salt__["cmd.run_all"].return_value = {
            "retcode": 0,
            "stdout": "initialized",
            "stderr": "",
        }

        state_mod.initialized(
            name="init",
            config="/etc/kubernetes/kubeadm/init.yaml",
            skip_phases=["addon/kube-proxy"],
        )

        call = state_mod.__salt__["cmd.run_all"].call_args
        command_text = _command_text(call)
        assert "--skip-phases=addon/kube-proxy" in command_text

    def test_init_test_mode_no_changes(self, state_mod):
        state_mod.__opts__["test"] = True
        rendered = "apiVersion: kubeadm.k8s.io/v1beta4\nkind: InitConfiguration\n"

        result = state_mod.initialized(
            name="init",
            config="/etc/kubernetes/kubeadm/init.yaml",
            rendered_config=rendered,
        )

        assert result["result"] is None
        assert "would" in result["comment"].lower()
        assert rendered.strip() in result["comment"]
        state_mod.__salt__["file.read"].assert_not_called()
        state_mod.__salt__["cmd.run_all"].assert_not_called()

    def test_init_failure_returns_false(self, state_mod):
        state_mod.__salt__["cmd.run_all"].return_value = {
            "retcode": 1,
            "stdout": "",
            "stderr": "error: port 6443 is in use",
        }

        result = state_mod.initialized(
            name="init", config="/etc/kubernetes/kubeadm/init.yaml"
        )

        assert result["result"] is False
        assert "port 6443" in result["comment"]


class TestKubeadmInitializedDryRun:
    """Optional ``kubeadm init --dry-run`` under ``test=True``."""

    def _setup(self, state_mod, tmp_path, retcode=0):
        state_mod.__opts__["test"] = True
        state_mod.__salt__["cmd.which"] = MagicMock(return_value="/usr/local/bin/kubeadm")
        state_mod.DRYRUN_TMP_DIR = str(tmp_path / "tmp")
        seen = {}

        def run_all(command, **_kwargs):
            config = command[command.index("--config") + 1]
            with open(config, encoding="utf-8") as stream:
                seen["config"] = stream.read()
            seen["config_path"] = config
            # kubeadm leaves its dry-run output under /etc/kubernetes/tmp.
            (tmp_path / "tmp" / "kubeadm-init-dryrun123").mkdir(parents=True)
            return {"retcode": retcode, "stdout": "[dryrun] would init", "stderr": "boom"}

        state_mod.__salt__["cmd.run_all"].side_effect = run_all
        return seen

    def test_dry_run_uses_rendered_config_and_cleans_up(self, state_mod, tmp_path):
        seen = self._setup(state_mod, tmp_path)

        result = state_mod.initialized(
            name="init",
            config="/etc/kubernetes/kubeadm/init.yaml",
            skip_phases=["addon/kube-proxy"],
            ignore_preflight_errors=["SystemVerification"],
            rendered_config="kind: InitConfiguration\n",
            dry_run=True,
        )

        assert result["result"] is None
        assert "dry-run passed" in result["comment"]
        assert seen["config"] == "kind: InitConfiguration\n"
        command = _command_text(state_mod.__salt__["cmd.run_all"].call_args)
        assert command.startswith("kubeadm init --dry-run --config ")
        assert "--skip-phases=addon/kube-proxy" in command
        assert "--ignore-preflight-errors=SystemVerification" in command
        assert "--upload-certs" not in command
        # Temp config and kubeadm dry-run output are removed again.
        assert not Path(seen["config_path"]).exists()
        assert not (tmp_path / "tmp").exists()

    def test_existing_dry_run_dirs_are_kept(self, state_mod, tmp_path):
        self._setup(state_mod, tmp_path)
        (tmp_path / "tmp" / "kubeadm-init-dryrunOLD").mkdir(parents=True)

        state_mod.initialized(
            name="init",
            config="/etc/kubernetes/kubeadm/init.yaml",
            rendered_config="kind: InitConfiguration\n",
            dry_run=True,
        )

        assert (tmp_path / "tmp" / "kubeadm-init-dryrunOLD").exists()
        assert not (tmp_path / "tmp" / "kubeadm-init-dryrun123").exists()

    def test_dry_run_failure_fails_the_test_run(self, state_mod, tmp_path):
        self._setup(state_mod, tmp_path, retcode=1)

        result = state_mod.initialized(
            name="init",
            config="/etc/kubernetes/kubeadm/init.yaml",
            rendered_config="kind: InitConfiguration\n",
            dry_run=True,
        )

        assert result["result"] is False
        assert "dry-run failed" in result["comment"]
        assert "boom" in result["comment"]

    def test_dry_run_is_skipped_without_kubeadm(self, state_mod, tmp_path):
        self._setup(state_mod, tmp_path)
        state_mod.__salt__["cmd.which"].return_value = None

        result = state_mod.initialized(
            name="init",
            config="/etc/kubernetes/kubeadm/init.yaml",
            rendered_config="kind: InitConfiguration\n",
            dry_run=True,
        )

        assert result["result"] is None
        assert "kubeadm is not installed" in result["comment"]
        state_mod.__salt__["cmd.run_all"].assert_not_called()

    def test_dry_run_is_off_by_default(self, state_mod, tmp_path):
        self._setup(state_mod, tmp_path)

        state_mod.initialized(
            name="init",
            config="/etc/kubernetes/kubeadm/init.yaml",
            rendered_config="kind: InitConfiguration\n",
        )

        state_mod.__salt__["cmd.run_all"].assert_not_called()

    def test_dry_run_is_ignored_in_apply_mode(self, state_mod, tmp_path):
        self._setup(state_mod, tmp_path)
        state_mod.__opts__["test"] = False
        state_mod.__salt__["cmd.run_all"].side_effect = None
        state_mod.__salt__["cmd.run_all"].return_value = {
            "retcode": 0, "stdout": "initialized", "stderr": ""
        }

        state_mod.initialized(
            name="init", config="/etc/kubernetes/kubeadm/init.yaml", dry_run=True
        )

        command = _command_text(state_mod.__salt__["cmd.run_all"].call_args)
        assert "--dry-run" not in command


class TestKubeadmHealthy:
    def test_all_checks_pass(self, state_mod):
        state_mod.__salt__["http.query"].return_value = {
            "status": 200,
            "body": "ok",
        }
        state_mod.__salt__["service.status"].return_value = True

        result = state_mod.healthy(
            name="health", checks=["readyz", "etcd", "kubelet"], interval=0
        )

        assert result["result"] is True
        assert state_mod.__salt__["http.query"].call_count == 2
        state_mod.__salt__["service.status"].assert_called_with("kubelet")
        state_mod.__salt__["cmd.run"].assert_not_called()
        state_mod.__salt__["cmd.run_all"].assert_not_called()

    def test_failed_readyz_exhausts_retries(self, state_mod):
        state_mod.__salt__["http.query"].return_value = {
            "status": 500,
            "body": "not ready",
        }

        result = state_mod.healthy(
            name="health", checks=["readyz"], retries=3, interval=0
        )

        assert result["result"] is False
        assert state_mod.__salt__["http.query"].call_count == 3

    def test_test_mode_checks_once_and_returns_none(self, state_mod):
        state_mod.__opts__["test"] = True
        state_mod.__salt__["http.query"].return_value = {
            "status": 500,
            "body": "not ready",
        }

        result = state_mod.healthy(
            name="health", checks=["readyz"], retries=30, interval=0
        )

        assert result["result"] is None
        assert state_mod.__salt__["http.query"].call_count == 1

    def test_kubelet_uses_service_status_not_a_shell_command(self, state_mod):
        state_mod.__salt__["service.status"] = MagicMock(return_value=True)

        state_mod.healthy(name="health", checks=["kubelet"], interval=0)

        state_mod.__salt__["service.status"].assert_called_with("kubelet")
        state_mod.__salt__["cmd.run"].assert_not_called()
        state_mod.__salt__["cmd.run_all"].assert_not_called()

    def test_kubelet_conf_check_reads_the_file(self, state_mod):
        state_mod.__salt__["file.file_exists"] = MagicMock(return_value=True)

        result = state_mod.healthy(
            name="health", checks=["kubelet_conf"], interval=0
        )

        assert result["result"] is True
        state_mod.__salt__["file.file_exists"].assert_called_with(
            "/etc/kubernetes/kubelet.conf"
        )


TOKEN = "abcdef.0123456789abcdef"
JOIN_CONFIG = (
    "apiVersion: kubeadm.k8s.io/v1beta3\n"
    "kind: JoinConfiguration\n"
    "discovery:\n"
    "  bootstrapToken:\n"
    f"    token: {TOKEN}\n"
)


class TestKubeadmJoined:
    @staticmethod
    def _join(state_mod, config, **kwargs):
        return state_mod.joined(
            name="join",
            config=str(config),
            config_contents=JOIN_CONFIG,
            **kwargs,
        )

    def test_already_joined_node_is_left_alone(self, state_mod, tmp_path):
        state_mod.__salt__["file.file_exists"] = MagicMock(return_value=True)

        result = self._join(state_mod, tmp_path / "join.yaml")

        assert result["result"] is True
        assert result["changes"] == {}
        state_mod.__salt__["file.file_exists"].assert_called_with(
            "/etc/kubernetes/kubelet.conf"
        )
        state_mod.__salt__["cmd.run_all"].assert_not_called()
        assert not (tmp_path / "join.yaml").exists()

    def test_runs_preflight_then_join_from_config_file(self, state_mod, tmp_path):
        config = tmp_path / "kubeadm" / "join.yaml"
        seen = []

        def run_all(command, **_kwargs):
            seen.append((command, config.read_text(), config.stat().st_mode))
            return {"retcode": 0, "stdout": "This node has joined", "stderr": ""}

        state_mod.__salt__["cmd.run_all"] = MagicMock(side_effect=run_all)

        result = self._join(
            state_mod, config, ignore_preflight_errors=["SystemVerification"]
        )

        assert result["result"] is True
        assert result["changes"] == {"joined": "/etc/kubernetes/kubelet.conf"}
        commands = [command for command, _text, _mode in seen]
        assert commands == [
            [
                "kubeadm", "join", "phase", "preflight", "--config", str(config),
                "--ignore-preflight-errors=SystemVerification",
            ],
            [
                "kubeadm", "join", "--config", str(config),
                "--ignore-preflight-errors=SystemVerification",
            ],
        ]
        assert all(text == JOIN_CONFIG for _command, text, _mode in seen)
        assert all(mode & 0o777 == 0o600 for _command, _text, mode in seen)
        # The token never reaches the command line.
        assert all(TOKEN not in " ".join(command) for command in commands)
        assert not config.exists()

    def test_config_is_removed_when_join_fails(self, state_mod, tmp_path):
        config = tmp_path / "join.yaml"
        state_mod.__salt__["cmd.run_all"].return_value = {
            "retcode": 1,
            "stdout": "",
            "stderr": f"error using token {TOKEN}",
        }

        result = self._join(state_mod, config, preflight=False)

        assert result["result"] is False
        assert TOKEN not in result["comment"]
        assert "<redacted>" in result["comment"]
        assert not config.exists()

    def test_preflight_failure_stops_before_join(self, state_mod, tmp_path):
        state_mod.__salt__["cmd.run_all"].return_value = {
            "retcode": 1, "stdout": "", "stderr": "[ERROR Swap]",
        }

        result = self._join(state_mod, tmp_path / "join.yaml")

        assert result["result"] is False
        assert "preflight" in result["comment"]
        assert state_mod.__salt__["cmd.run_all"].call_count == 1

    def test_output_never_contains_the_token(self, state_mod, tmp_path):
        state_mod.__salt__["cmd.run_all"].return_value = {
            "retcode": 0, "stdout": f"joined with {TOKEN}", "stderr": "",
        }

        result = self._join(state_mod, tmp_path / "join.yaml")

        assert TOKEN not in repr(result)

    def test_test_mode_shows_redacted_config_and_writes_nothing(
        self, state_mod, tmp_path
    ):
        state_mod.__opts__["test"] = True
        config = tmp_path / "join.yaml"

        result = self._join(state_mod, config)

        assert result["result"] is None
        assert "JoinConfiguration" in result["comment"]
        assert TOKEN not in repr(result)
        assert "token: <redacted>" in result["comment"]
        assert not config.exists()
        state_mod.__salt__["cmd.run_all"].assert_not_called()
