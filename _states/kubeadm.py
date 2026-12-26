"""States for bootstrapping and checking a kubeadm control plane."""

from __future__ import annotations

import glob
import os
import re
import shutil
import tempfile
import time


__virtualname__ = "kubeadm"

# kubeadm writes `init --dry-run` output to <dir>/kubeadm-init-dryrun*.
DRYRUN_TMP_DIR = "/etc/kubernetes/tmp"
KUBELET_CONF = "/etc/kubernetes/kubelet.conf"
# Bootstrap token format: [a-z0-9]{6}.[a-z0-9]{16}
TOKEN_RE = re.compile(r"\b[a-z0-9]{6}\.[a-z0-9]{16}\b")


def __virtual__():
    return __virtualname__


def _ret(name, result, comment, changes=None):
    return {
        "name": name,
        "result": result,
        "changes": changes or {},
        "comment": comment,
    }


def _run(command):
    return __salt__["cmd.run_all"](
        command,
        python_shell=False,
        redirect_stderr=False,
    )


def _append_ignored_preflights(command, ignore_preflight_errors):
    if ignore_preflight_errors:
        command.append(
            "--ignore-preflight-errors=" + ",".join(ignore_preflight_errors)
        )


def preflight(
    name,
    config,
    pull_images=True,
    ignore_preflight_errors=None,
):
    """Run kubeadm preflight checks and optionally pre-pull images."""
    preflight_command = [
        "kubeadm",
        "init",
        "phase",
        "preflight",
        "--config",
        config,
    ]
    _append_ignored_preflights(preflight_command, ignore_preflight_errors)
    commands = [preflight_command]
    if pull_images:
        commands.append(
            ["kubeadm", "config", "images", "pull", "--config", config]
        )

    if __opts__.get("test"):
        rendered = " && ".join(" ".join(command) for command in commands)
        return _ret(name, None, f"Would run: {rendered}")

    completed = []
    for command in commands:
        result = _run(command)
        if result.get("retcode", 1) != 0:
            error = result.get("stderr") or result.get("stdout") or "unknown error"
            return _ret(
                name,
                False,
                f"kubeadm preflight failed: {error}",
                {"completed": completed},
            )
        completed.append(" ".join(command))

    return _ret(
        name,
        True,
        "kubeadm preflight checks passed",
        {"completed": completed},
    )


def initialized(
    name,
    config,
    upload_certs=True,
    skip_phases=None,
    ignore_preflight_errors=None,
    rendered_config=None,
    dry_run=False,
):
    """Initialize a control plane unless ``admin.conf`` already exists.

    With ``dry_run`` and ``test=True``, also run ``kubeadm init --dry-run``
    against the rendered config; its temp files are removed afterwards.

    Patches are applied from ``InitConfiguration.patches.directory`` in
    ``config``: kubeadm rejects the ``--patches`` flag together with
    ``--config``.
    """
    if __salt__["file.file_exists"]("/etc/kubernetes/admin.conf"):
        return _ret(name, True, "Kubernetes is already initialized")

    command = ["kubeadm", "init", "--config", config]
    if upload_certs:
        command.append("--upload-certs")
    if skip_phases:
        command.append(f"--skip-phases={','.join(skip_phases)}")
    _append_ignored_preflights(command, ignore_preflight_errors)

    if __opts__.get("test"):
        if rendered_config is None:
            try:
                rendered_config = __salt__["file.read"](config)
            except (OSError, KeyError) as error:
                rendered_config = f"Unable to read {config}: {error}"
        comment = (
            "Would initialize Kubernetes with the rendered config:\n"
            f"{rendered_config}"
        )
        result = None
        if dry_run:
            passed, report = _init_dry_run(
                rendered_config, skip_phases, ignore_preflight_errors
            )
            comment = f"{comment}\n{report}"
            if passed is False:
                result = False
        return _ret(name, result, comment, {"command": " ".join(command)})

    result = _run(command)
    if result.get("retcode", 1) != 0:
        error = result.get("stderr") or result.get("stdout") or "unknown error"
        return _ret(name, False, f"kubeadm init failed: {error}")

    return _ret(
        name,
        True,
        result.get("stdout") or "Kubernetes control plane initialized",
        {"initialized": "/etc/kubernetes/admin.conf"},
    )


def _redact(text):
    """Hide bootstrap tokens and any `token:` value in ``text``."""
    text = TOKEN_RE.sub("<redacted>", str(text or ""))
    return re.sub(r"(?m)^(\s*token:\s*)\S+", r"\1<redacted>", text)


def _write_private(path, contents):
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, mode=0o700, exist_ok=True)
    handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(handle, "w", encoding="utf-8") as stream:
        stream.write(contents)
    os.chmod(path, 0o600)


def joined(
    name,
    config,
    config_contents,
    preflight=True,
    ignore_preflight_errors=None,
):
    """Join this node unless ``kubelet.conf`` already exists.

    ``config_contents`` (a JoinConfiguration with a bootstrap token) is
    written to ``config`` with mode 0600 only for the duration of
    ``kubeadm join phase preflight`` + ``kubeadm join`` and removed
    afterwards, also on failure. The token never reaches the command line,
    and is redacted from comments and test-mode output.
    """
    if __salt__["file.file_exists"](KUBELET_CONF):
        return _ret(name, True, "Node has already joined the cluster")

    commands = []
    if preflight:
        preflight_command = [
            "kubeadm", "join", "phase", "preflight", "--config", config
        ]
        _append_ignored_preflights(preflight_command, ignore_preflight_errors)
        commands.append(("preflight", preflight_command))
    join_command = ["kubeadm", "join", "--config", config]
    _append_ignored_preflights(join_command, ignore_preflight_errors)
    commands.append(("join", join_command))

    if __opts__.get("test"):
        rendered = " && ".join(" ".join(command) for _step, command in commands)
        return _ret(
            name,
            None,
            "Would join the cluster with the rendered config:\n"
            f"{_redact(config_contents)}",
            {"command": rendered},
        )

    output = ""
    try:
        _write_private(config, config_contents)
        for step, command in commands:
            result = _run(command)
            if result.get("retcode", 1) != 0:
                error = (
                    result.get("stderr") or result.get("stdout") or "unknown error"
                )
                return _ret(
                    name, False, f"kubeadm join {step} failed: {_redact(error)}"
                )
            output = result.get("stdout") or ""
    finally:
        try:
            os.unlink(config)
        except FileNotFoundError:
            pass

    tail = "\n".join(output.splitlines()[-10:])
    return _ret(
        name,
        True,
        _redact(tail) or "Node joined the cluster",
        {"joined": KUBELET_CONF},
    )


def _dryrun_dirs():
    return set(glob.glob(os.path.join(DRYRUN_TMP_DIR, "kubeadm-init-dryrun*")))


def _init_dry_run(rendered_config, skip_phases, ignore_preflight_errors):
    """Run ``kubeadm init --dry-run``; return ``(passed, report)``.

    ``passed`` is None when the dry run cannot be attempted.
    """
    if not __salt__["cmd.which"]("kubeadm"):
        return None, "Dry-run skipped: kubeadm is not installed yet"

    tmp_dir_existed = os.path.isdir(DRYRUN_TMP_DIR)
    before = _dryrun_dirs()
    handle, path = tempfile.mkstemp(prefix="kubeadm-init-", suffix=".yaml")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(rendered_config)
        command = ["kubeadm", "init", "--dry-run", "--config", path]
        if skip_phases:
            command.append(f"--skip-phases={','.join(skip_phases)}")
        _append_ignored_preflights(command, ignore_preflight_errors)
        result = _run(command)
    finally:
        os.unlink(path)
        for leftover in _dryrun_dirs() - before:
            shutil.rmtree(leftover, ignore_errors=True)
        if not tmp_dir_existed and os.path.isdir(DRYRUN_TMP_DIR):
            try:
                os.rmdir(DRYRUN_TMP_DIR)
            except OSError:
                pass

    if result.get("retcode", 1) != 0:
        error = result.get("stderr") or result.get("stdout") or "unknown error"
        return False, f"kubeadm init --dry-run failed: {error}"
    tail = "\n".join((result.get("stdout") or "").splitlines()[-20:])
    return True, f"kubeadm init --dry-run passed:\n{tail}"


def _http_ok(url):
    try:
        response = __salt__["http.query"](
            url,
            status=True,
            text=True,
            decode=True,
            verify_ssl=False,
        )
    except Exception:  # pylint: disable=broad-except
        return False
    try:
        return int(response.get("status", 0)) == 200
    except (TypeError, ValueError):
        return False


def _check(check):
    if check == "readyz":
        return _http_ok("https://127.0.0.1:6443/readyz")
    if check == "etcd":
        return _http_ok("http://127.0.0.1:2381/health")
    if check == "kubelet":
        return bool(__salt__["service.status"]("kubelet"))
    if check == "kubelet_conf":
        return bool(__salt__["file.file_exists"](KUBELET_CONF))
    raise ValueError(f"Unknown kubeadm health check: {check}")


def healthy(name, checks=None, retries=30, interval=10):
    """Check local control-plane health, retrying only in apply mode."""
    checks = checks or ["readyz", "etcd", "kubelet"]
    attempts = 1 if __opts__.get("test") else max(1, int(retries))
    failed = list(checks)

    for attempt in range(attempts):
        failed = []
        for check in checks:
            try:
                passed = _check(check)
            except (KeyError, ValueError):
                passed = False
            if not passed:
                failed.append(check)
        if not failed:
            break
        if attempt + 1 < attempts:
            time.sleep(max(0, float(interval)))

    if __opts__.get("test"):
        status = "healthy" if not failed else f"unhealthy: {', '.join(failed)}"
        return _ret(name, None, f"Current kubeadm health is {status}")
    if failed:
        return _ret(
            name,
            False,
            f"Health checks failed after {attempts} attempts: {', '.join(failed)}",
        )
    return _ret(name, True, "All requested kubeadm health checks passed")
