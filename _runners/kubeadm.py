"""Cluster-level helpers used by kubeadm orchestration states.

Read-only functions may be called at render time. Mutating functions take
an explicit ``test`` argument and change nothing when it is true; they are
called from master-side ``kubeadm_orch`` states, never at render time.
"""

from __future__ import annotations

import hashlib
import json
import re
import shlex
import socket
import ssl
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

import salt.client
import salt.client.ssh.client
import salt.utils.minions


def _client(transport):
    if transport == "minion":
        return salt.client.LocalClient()
    if transport == "ssh":
        return salt.client.ssh.client.SSHClient()
    raise ValueError(f"Unknown transport: {transport}")


def _cmd(target, fun, arg=None, kwarg=None, transport="minion", tgt_type=None):
    client = _client(transport)
    call_kwargs = {"arg": arg, "kwarg": kwarg}
    if tgt_type is not None:
        call_kwargs["tgt_type"] = tgt_type
    result = client.cmd(target, fun, **call_kwargs)
    if transport == "ssh":
        result = _unwrap_ssh_result(result)
    return result


def _unwrap_ssh_result(result):
    """Reduce SSHClient's ``{node: {"return": value, ...}}`` to ``{node: value}``.

    LocalClient returns bare values; without this, metadata such as
    ``success: True`` would be mistaken for a truthy function result.
    """
    if not isinstance(result, dict):
        return result
    return {
        node: value["return"]
        if isinstance(value, dict) and "return" in value
        else value
        for node, value in result.items()
    }


def _endpoint_url(endpoint, path):
    endpoint = str(endpoint or "").strip()
    if not endpoint:
        return ""
    if "://" not in endpoint:
        endpoint = f"https://{endpoint}"
    return f"{endpoint.rstrip('/')}/{path.lstrip('/')}"


def _http_check(url, timeout=3):
    if not url:
        return False
    context = ssl._create_unverified_context() if url.startswith("https://") else None
    try:
        request = Request(url, method="GET")
        with urlopen(request, timeout=timeout, context=context) as response:
            return response.status == 200
    except (OSError, ValueError):
        return False


def _truthy_result(result):
    if isinstance(result, dict):
        return any(_truthy_result(value) for value in result.values())
    return result is True


def _expected_members(nodegroup, transport="minion"):
    """Return accepted minion IDs of a nodegroup, or None for salt-ssh.

    LocalClient silently omits minions that do not answer, so the expected
    set is resolved from the master's key store. SSHClient returns an entry
    for every roster target, including failed ones.
    """
    if transport != "minion":
        return None
    nodegroups = __opts__.get("nodegroups") or {}
    if nodegroup not in nodegroups:
        raise RuntimeError(f"Unknown nodegroup: {nodegroup}")
    expression = salt.utils.minions.nodegroup_comp(nodegroup, nodegroups)
    found = salt.utils.minions.CkMinions(__opts__).check_minions(
        expression, "compound"
    )
    return sorted(found.get("minions", []))


def _file_exists_on_all(nodegroup, path, transport, expected):
    """Check ``path`` on every member; raise if any answer is unusable."""
    result = _cmd(
        nodegroup,
        "file.file_exists",
        arg=[path],
        transport=transport,
        tgt_type="nodegroup",
    )
    if not isinstance(result, dict):
        result = {}
    unverified = sorted(
        node for node, value in result.items() if not isinstance(value, bool)
    )
    unverified += sorted(set(expected or []) - set(result))
    if unverified or not result:
        nodes = ", ".join(unverified) or f"nodegroup {nodegroup} (no replies)"
        raise RuntimeError(f"Unable to verify cluster state ({path}) on: {nodes}")
    return any(result.values())


def cluster_exists(nodegroup, transport="minion"):
    """Return true when either the API or local master files indicate a cluster.

    Fail-closed: if any master does not give a usable answer and the API is
    not reachable, raise instead of reporting "no cluster".
    """
    endpoint = (
        __pillar__.get("kubeadm", {})
        .get("cluster", {})
        .get("controlPlaneEndpoint", "")
    )
    endpoint_exists = _http_check(_endpoint_url(endpoint, "/readyz"))
    try:
        expected = _expected_members(nodegroup, transport)
        admin_conf = _file_exists_on_all(
            nodegroup, "/etc/kubernetes/admin.conf", transport, expected
        )
        etcd_manifest = _file_exists_on_all(
            nodegroup, "/etc/kubernetes/manifests/etcd.yaml", transport, expected
        )
    except RuntimeError:
        if endpoint_exists:
            return True
        raise
    return endpoint_exists or admin_conf or etcd_manifest


def endpoint_precheck(endpoint, timeout=3):
    """Check that a control-plane endpoint resolves and accepts TCP connections."""
    value = str(endpoint).strip()
    parsed = urlsplit(value if "://" in value else f"//{value}")
    host = parsed.hostname
    port = parsed.port or 6443
    if not host:
        raise RuntimeError("controlPlaneEndpoint has no hostname")
    try:
        addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        if not addresses:
            raise RuntimeError(f"Unable to resolve controlPlaneEndpoint: {host}")
        connection = socket.create_connection((host, port), timeout=float(timeout))
        connection.close()
        return True
    except (OSError, TypeError, ValueError) as error:
        raise RuntimeError(
            f"Unable to connect to controlPlaneEndpoint {host}:{port}: {error}"
        ) from error


def _nodegroup_members(nodegroup, transport="minion"):
    result = _cmd(
        nodegroup,
        "test.ping",
        transport=transport,
        tgt_type="nodegroup",
    )
    if not isinstance(result, dict):
        return []
    return sorted(node for node, available in result.items() if available)


def pick_init_node(nodegroup, source_ip=None, transport="minion"):
    """Pick an explicit bootstrap node or the first nodegroup member."""
    if source_ip:
        return source_ip
    members = _nodegroup_members(nodegroup, transport)
    if not members:
        raise RuntimeError(f"No nodes found in nodegroup: {nodegroup}")
    return members[0]


def _single_value(result, node):
    if isinstance(result, dict):
        return result.get(node)
    return result


def _remote_http_ok(node, url, transport):
    result = _cmd(
        node,
        "http.query",
        arg=[url],
        kwarg={
            "status": True,
            "text": True,
            "decode": True,
            "verify_ssl": False,
        },
        transport=transport,
    )
    value = _single_value(result, node)
    if not isinstance(value, dict):
        return False
    try:
        return int(value.get("status", 0)) == 200
    except (TypeError, ValueError):
        return False


ADMIN_CONF = "/etc/kubernetes/admin.conf"
CA_CERT = "/etc/kubernetes/pki/ca.crt"
KUBELET_CONF = "/etc/kubernetes/kubelet.conf"
MANAGED_LABELS = "kubeadm.salt/managed-labels"
MANAGED_TAINTS = "kubeadm.salt/managed-taints"
TOKEN_RE = re.compile(r"\b[a-z0-9]{6}\.[a-z0-9]{16}\b")
TOKEN_TTL = "15m"
# Passed instead of a real token under test=True; never valid for kubeadm.
TEST_TOKEN = "<issued-at-join>"
# What Salt >= 3008 returns for pillar strings without ``unmask=True``.
MASKED_PILLAR = "**********"


def _redact(text):
    return TOKEN_RE.sub("<redacted>", str(text if text is not None else ""))


def _run_on(node, command, transport="minion"):
    """Run ``command`` (argv list) on ``node``; return the cmd.run_all dict.

    The argv goes as one shell-quoted string: salt-ssh puts positional args
    on the salt-call command line and cannot pass a nested list, and with
    ``python_shell=False`` Salt splits the string back with shlex.
    """
    result = _cmd(
        node,
        "cmd.run_all",
        arg=[shlex.join(command)],
        kwarg={"python_shell": False},
        transport=transport,
    )
    value = _single_value(result, node)
    if not isinstance(value, dict):
        return {"retcode": 1, "stdout": "", "stderr": _redact(value)}
    return value


def _kubectl(source, args, transport="minion"):
    command = ["kubectl", "--kubeconfig", ADMIN_CONF, *args]
    result = _run_on(source, command, transport)
    if result.get("retcode") != 0:
        error = result.get("stderr") or result.get("stdout") or "unknown error"
        raise RuntimeError(
            f"kubectl {' '.join(args[:2])} failed on {source}: {_redact(error)}"
        )
    return result.get("stdout") or ""


def _node_ready(node_data):
    conditions = node_data.get("status", {}).get("conditions", [])
    return any(
        item.get("type") == "Ready" and item.get("status") == "True"
        for item in conditions
    )


def _check_master_health(node, transport, require_ready=False):
    admin = _cmd(
        node,
        "file.file_exists",
        arg=[ADMIN_CONF],
        transport=transport,
    )
    if not _truthy_result(admin):
        return False
    if not _remote_http_ok(node, "https://127.0.0.1:6443/readyz", transport):
        return False
    if not _remote_http_ok(node, "http://127.0.0.1:2381/health", transport):
        return False
    if not require_ready:
        # Node Ready needs a CNI, which is installed after bootstrap.
        return True

    command = _run_on(
        node,
        ["kubectl", "--kubeconfig", ADMIN_CONF, "get", "node", node, "-o", "json"],
        transport,
    )
    if command.get("retcode") != 0:
        return False
    try:
        node_data = json.loads(command.get("stdout") or "{}")
    except (TypeError, json.JSONDecodeError):
        return False
    return _node_ready(node_data)


def pick_source(nodegroup, transport="minion", source_ip=None, require_ready=False):
    """Return an explicitly selected or first healthy control-plane node.

    Healthy = ``admin.conf`` present, local ``/readyz`` and etcd ``/health``
    ok; Node Ready only with ``require_ready`` (no CNI right after init).
    """
    candidates = [source_ip] if source_ip else _nodegroup_members(
        nodegroup, transport
    )
    for node in candidates:
        if _check_master_health(node, transport, require_ready=require_ready):
            return node
    raise RuntimeError("No healthy master is available")


def nodes(source, transport="minion"):
    """Return ``{node name: {"ready": bool}}`` for every Node in the cluster."""
    output = _kubectl(source, ["get", "nodes", "-o", "json"], transport)
    try:
        items = json.loads(output or "{}").get("items", [])
    except (TypeError, json.JSONDecodeError) as error:
        raise RuntimeError(f"Unable to parse Node list from {source}") from error
    return {
        item["metadata"]["name"]: {"ready": _node_ready(item)} for item in items
    }


def _nodegroup_list(nodegroup, transport="minion"):
    """Configured nodegroup members, whether they answer or not."""
    if transport == "ssh":
        listed = (__opts__.get("ssh_list_nodegroups") or {}).get(nodegroup)
        if listed is not None:
            if isinstance(listed, str):
                listed = listed.split(",")
            return sorted(str(item).strip() for item in listed if item)
        return _nodegroup_members(nodegroup, transport)
    return _expected_members(nodegroup, transport)


def _as_list(value):
    if not value:
        return []
    if isinstance(value, str):
        value = value.split(",")
    return [str(item).strip() for item in value if str(item).strip()]


def join_plan(
    masters,
    workers,
    transport="minion",
    source_ip=None,
    targets=None,
    decommissioned=None,
):
    """Return ``{"source": master, "targets": [...]}`` for a worker join.

    Default targets: members of the ``workers`` nodegroup without a Node
    object. Explicit ``targets`` are kept as given (a registered one is
    refused later by ``join_precheck``). Decommissioned nodes are skipped.
    """
    source = pick_source(
        masters, transport, source_ip=source_ip, require_ready=False
    )
    skip = set(_as_list(decommissioned))
    explicit = _as_list(targets)
    if explicit:
        selected = [node for node in explicit if node not in skip]
    else:
        registered = set(nodes(source, transport))
        selected = [
            node
            for node in _nodegroup_list(workers, transport)
            if node not in registered and node not in skip
        ]
    return {"source": source, "targets": selected}


def ca_cert_hash(source, transport="minion"):
    """Return the ``sha256:<hex>`` discovery hash of the cluster CA."""
    # Imported lazily: only needed on the master, ships with Salt onedir.
    # pylint: disable=import-outside-toplevel
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization

    result = _cmd(source, "file.read", arg=[CA_CERT], transport=transport)
    pem = _single_value(result, source)
    if not isinstance(pem, str) or "BEGIN CERTIFICATE" not in pem:
        raise RuntimeError(f"Unable to read {CA_CERT} on {source}")
    certificate = x509.load_pem_x509_certificate(pem.encode())
    spki = certificate.public_key().public_bytes(
        serialization.Encoding.DER,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return "sha256:" + hashlib.sha256(spki).hexdigest()


def _create_token(source, transport, description):
    result = _run_on(
        source,
        [
            "kubeadm", "token", "create",
            "--ttl", TOKEN_TTL,
            "--description", description,
        ],
        transport,
    )
    token = (result.get("stdout") or "").strip()
    if result.get("retcode") != 0 or not TOKEN_RE.fullmatch(token):
        error = result.get("stderr") or "unexpected output"
        raise RuntimeError(
            f"Unable to create a bootstrap token on {source}: {_redact(error)}"
        )
    return token


def _state_outcome(value, test):
    """Reduce a ``state.apply`` reply to ``(result, comment)``."""
    if not isinstance(value, dict) or not value:
        return False, _redact(value)
    if not all(isinstance(item, dict) for item in value.values()):
        return False, _redact(value)
    failed = [item for item in value.values() if item.get("result") is False]
    shown = failed or list(value.values())
    comment = "; ".join(_redact(item.get("comment", "")) for item in shown)
    if failed:
        return False, comment
    return (None if test else True), comment


def join_node(
    targets,
    source,
    transport="minion",
    test=False,
    ignore_preflight_errors=None,
):
    """Join ``targets`` as workers with a fresh bootstrap token.

    The token (TTL 15m) is created on ``source``, passed to ``kubeadm.join``
    through the step pillar only, and deleted after the batch. Under
    ``test`` no token is issued and ``kubeadm.join`` runs with test=True.
    Returns ``{node: {"result": True|False|None, "comment": str}}``; the
    token never appears in it.
    """
    targets = _as_list(targets)
    join = {"ca_cert_hashes": [ca_cert_hash(source, transport)]}
    token = None
    try:
        if test:
            join["token"] = TEST_TOKEN
        else:
            token = _create_token(
                source, transport, "salt orch.kubeadm.join-worker"
            )
            join["token"] = token
        pillar = {"kubeadm": {"_join": join}}
        if ignore_preflight_errors:
            pillar["kubeadm"]["_ignore_preflight_errors"] = list(
                ignore_preflight_errors
            )
        reply = _cmd(
            targets,
            "state.apply",
            arg=["kubeadm.join"],
            kwarg={"pillar": pillar, "test": bool(test)},
            transport=transport,
            tgt_type="list",
        )
    finally:
        if token:
            # The token ID is public; the secret part stays out of argv.
            token_id = token.split(".", 1)[0]
            _run_on(
                source, ["kubeadm", "token", "delete", token_id], transport
            )

    reply = reply if isinstance(reply, dict) else {}
    outcome = {}
    for node in targets:
        if node not in reply:
            outcome[node] = {"result": False, "comment": "no reply from node"}
            continue
        result, comment = _state_outcome(reply[node], test)
        outcome[node] = {"result": result, "comment": comment}
    return outcome


def node_status(source, targets, transport="minion", wait_ready=False):
    """Return ``{node: ""}`` for joined targets, else a failure reason.

    Joined = ``kubelet.conf`` present, kubelet running and a Node object
    registered (and Ready with ``wait_ready``).
    """
    targets = _as_list(targets)
    registered = nodes(source, transport)
    kubelet_conf = _cmd(
        targets, "file.file_exists", arg=[KUBELET_CONF],
        transport=transport, tgt_type="list",
    )
    kubelet = _cmd(
        targets, "service.status", arg=["kubelet"],
        transport=transport, tgt_type="list",
    )
    kubelet_conf = kubelet_conf if isinstance(kubelet_conf, dict) else {}
    kubelet = kubelet if isinstance(kubelet, dict) else {}

    status = {}
    for node in targets:
        reasons = []
        if kubelet_conf.get(node) is not True:
            reasons.append("kubelet.conf missing")
        if kubelet.get(node) is not True:
            reasons.append("kubelet not running")
        if node not in registered:
            reasons.append("Node not registered")
        elif wait_ready and not registered[node]["ready"]:
            reasons.append("Node NotReady")
        status[node] = ", ".join(reasons)
    return status


def _merge_meta(base, overlay):
    result = dict(base or {})
    for key, value in (overlay or {}).items():
        if value is None:
            result.pop(key, None)
        else:
            result[key] = value
    return result


def _label_value(value):
    if isinstance(value, bool):
        return str(value).lower()
    return str(value)


def _desired_meta(pillar):
    """Labels and taints for a node: role layer, then node layer."""
    pillar = pillar if isinstance(pillar, dict) else {}
    node = pillar.get("node") or {}
    role = (pillar.get("roles") or {}).get(node.get("role") or "", {}) or {}
    labels = _merge_meta(role.get("labels"), node.get("labels"))
    taints = _merge_meta(role.get("taints"), node.get("taints"))
    return (
        {key: _label_value(value) for key, value in labels.items()},
        {
            key: {
                "value": "" if (value or {}).get("value") is None
                else str(value["value"]),
                "effect": (value or {}).get("effect", "NoSchedule"),
            }
            for key, value in taints.items()
        },
    )


def _taint_id(key, effect):
    return f"{key}:{effect}"


def _taint_arg(key, taint):
    value = f"={taint['value']}" if taint["value"] else ""
    return f"{key}{value}:{taint['effect']}"


def _managed(annotations, key):
    try:
        value = json.loads(annotations.get(key) or "[]")
    except (TypeError, json.JSONDecodeError):
        return []
    return [str(item) for item in value] if isinstance(value, list) else []


def _masked(value):
    if isinstance(value, dict):
        return any(_masked(item) for item in value.values())
    if isinstance(value, list):
        return any(_masked(item) for item in value)
    return value == MASKED_PILLAR


def _node_pillar(node, transport="minion"):
    """The ``kubeadm`` pillar of ``node`` with its real values.

    Salt >= 3008 returns every pillar string as ``**********`` to remote
    callers unless ``unmask=True``; older Salt rejects that argument, so the
    call is repeated without it.
    """
    value = _single_value(
        _cmd(
            node, "pillar.get", arg=["kubeadm"],
            kwarg={"unmask": True}, transport=transport,
        ),
        node,
    )
    if isinstance(value, str) and "unmask" in value:
        value = _single_value(
            _cmd(node, "pillar.get", arg=["kubeadm"], transport=transport),
            node,
        )
    if value == "":
        return {}
    if not isinstance(value, dict):
        raise RuntimeError(
            f"Unable to read the kubeadm pillar of {node}: {_redact(value)}"
        )
    if _masked(value):
        raise RuntimeError(f"The kubeadm pillar of {node} came back masked")
    return value


def node_meta(source, node, transport="minion", test=False):
    """Reconcile labels and taints of ``node`` with its pillar.

    Only keys the formula owns are touched: they are recorded in the
    ``kubeadm.salt/managed-labels`` / ``-taints`` annotations, and a key that
    disappears from pillar is removed only if it is listed there.
    Kubelet cannot set ``node-role.kubernetes.io/*`` labels itself
    (NodeRestriction), hence this runs from a master.
    """
    labels, taints = _desired_meta(_node_pillar(node, transport))
    current = json.loads(
        _kubectl(source, ["get", "node", node, "-o", "json"], transport) or "{}"
    )
    metadata = current.get("metadata", {})
    current_labels = metadata.get("labels") or {}
    annotations = metadata.get("annotations") or {}
    current_taints = {
        _taint_id(item.get("key"), item.get("effect")): item
        for item in current.get("spec", {}).get("taints") or []
    }

    set_labels = {
        key: value for key, value in sorted(labels.items())
        if current_labels.get(key) != value
    }
    removed_labels = sorted(
        key for key in _managed(annotations, MANAGED_LABELS)
        if key not in labels and key in current_labels
    )
    added_taints = []
    for key, taint in sorted(taints.items()):
        present = current_taints.get(_taint_id(key, taint["effect"]))
        if not present or (present.get("value") or "") != taint["value"]:
            added_taints.append(_taint_arg(key, taint))
    wanted_taints = {_taint_id(key, t["effect"]) for key, t in taints.items()}
    removed_taints = sorted(
        item for item in _managed(annotations, MANAGED_TAINTS)
        if item not in wanted_taints and item in current_taints
    )

    if not test:
        if set_labels or removed_labels:
            _kubectl(
                source,
                ["label", "node", node, "--overwrite"]
                + [f"{key}={value}" for key, value in set_labels.items()]
                + [f"{key}-" for key in removed_labels],
                transport,
            )
        if added_taints or removed_taints:
            _kubectl(
                source,
                ["taint", "node", node, "--overwrite"]
                + added_taints
                + [f"{item}-" for item in removed_taints],
                transport,
            )
        managed = {
            MANAGED_LABELS: json.dumps(sorted(labels)),
            MANAGED_TAINTS: json.dumps(sorted(wanted_taints)),
        }
        stale = [
            f"{key}={value}" for key, value in managed.items()
            if annotations.get(key) != value
        ]
        if stale:
            _kubectl(
                source,
                ["annotate", "node", node, "--overwrite"] + stale,
                transport,
            )

    return {
        "labels": {"set": set_labels, "removed": removed_labels},
        "taints": {"added": added_taints, "removed": removed_taints},
    }


def join_precheck(source, targets, transport="minion", replace=False, test=False):
    """Refuse targets that already have a Node object.

    With ``replace`` a NotReady Node is deleted (not under ``test``) so the
    host can join again; a Ready Node is never deleted.
    """
    registered = nodes(source, transport)
    existing = [node for node in _as_list(targets) if node in registered]
    if existing and not replace:
        raise RuntimeError(
            "Node already registered: " + ", ".join(existing)
            + "; remove it first (orch.kubeadm.remove-node) or set replace"
        )
    ready = [node for node in existing if registered[node]["ready"]]
    if ready:
        raise RuntimeError(
            "Refusing to replace Ready Node: " + ", ".join(ready)
        )
    if not test:
        for node in existing:
            _kubectl(source, ["delete", "node", node], transport)
    return {"deleted": existing}


def join_cleanup(source, targets, transport="minion", keep_failed=False, test=False):
    """Reset failed targets of a join and delete their Node objects.

    Only targets that ``node_status`` does not report as joined are touched.
    """
    status = node_status(source, targets, transport)
    failed = [node for node, reason in status.items() if reason]
    if keep_failed:
        return {"reset": [], "kept": failed}
    if not test:
        for node in failed:
            _cmd(
                node,
                "state.apply",
                arg=["kubeadm.reset"],
                kwarg={"pillar": {"kubeadm": {"confirm_reset": True}}},
                transport=transport,
            )
            _run_on(
                source,
                [
                    "kubectl", "--kubeconfig", ADMIN_CONF,
                    "delete", "node", node, "--ignore-not-found",
                ],
                transport,
            )
    return {"reset": failed, "kept": []}
