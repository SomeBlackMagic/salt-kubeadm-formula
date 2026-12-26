"""Master-side states for ``orch.kubeadm.*`` orchestrations.

Unlike ``salt.runner``, which only reports "would be executed" under
``test=True``, these states run in test mode too:

- ``event`` sends progress events. In test mode the tag gets a ``test``
  segment (``kubeadm/bootstrap/done/x`` becomes
  ``kubeadm/test/bootstrap/done/x``), so reactors bound to real scenario
  tags never fire on a dry run.
- ``endpoint_reachable`` is read-only and checks the endpoint in both modes.
- Join steps (``join_precheck``, ``nodes_joined``, ``nodes_registered``,
  ``node_meta``, ``join_cleanup``, ``failure_budget``) wrap ``kubeadm``
  runner functions and pass ``test`` explicitly, so a dry run shows the
  real plan (targets, rendered JoinConfiguration with the token redacted,
  label/taint changes) instead of "would be executed".

Orchestrate loads them from the master's extension modules: run
``salt-run saltutil.sync_states`` (or ``sync_all``) after installing the
formula. Node states never send events; salt-ssh nodes have no event bus.
"""

from __future__ import annotations

import time

import salt.utils.event


__virtualname__ = "kubeadm_orch"


def __virtual__():
    return __virtualname__


def _ret(name, result, comment, changes=None):
    return {
        "name": name,
        "result": result,
        "changes": changes or {},
        "comment": comment,
    }


def _test():
    return bool(__opts__.get("test"))


def _runner(fun, **kwargs):
    """Call a runner; return ``(ok, value)``.

    ``saltutil.runner`` returns a runner exception as a string, and none of
    the wrapped functions returns a string on success.
    """
    try:
        value = __salt__["saltutil.runner"](fun, **kwargs)
    except Exception as error:  # pylint: disable=broad-except
        return False, str(error)
    if isinstance(value, str):
        return False, value
    return True, value


def _test_tag(tag):
    head, _, rest = tag.partition("/")
    return f"{head}/test/{rest}" if rest else f"{tag}/test"


def event(name, tag, data=None):
    """Fire ``tag`` on the master event bus, also under ``test=True``."""
    data = dict(data or {})
    if __opts__.get("test"):
        tag = _test_tag(tag)
        data["test"] = True

    bus = salt.utils.event.get_master_event(
        __opts__, __opts__["sock_dir"], listen=False
    )
    try:
        sent = bus.fire_event(data, tag)
    finally:
        bus.destroy()

    if not sent:
        return _ret(name, False, f"Unable to send event {tag}")
    return _ret(name, True, f"Sent event {tag}")


def endpoint_reachable(name, endpoint, timeout=3):
    """Check that ``endpoint`` resolves and accepts TCP, in both modes."""
    try:
        result = __salt__["saltutil.runner"](
            "kubeadm.endpoint_precheck", endpoint=endpoint, timeout=timeout
        )
    except Exception as error:  # pylint: disable=broad-except
        result = str(error)

    # A runner exception comes back from saltutil.runner as a string.
    if result is not True:
        return _ret(name, False, f"controlPlaneEndpoint check failed: {result}")
    return _ret(name, True, f"controlPlaneEndpoint {endpoint} is reachable")


def join_precheck(name, source, targets, transport="minion", replace=False):
    """Refuse targets with an existing Node; with ``replace`` delete NotReady ones."""
    ok, value = _runner(
        "kubeadm.join_precheck",
        source=source,
        targets=targets,
        transport=transport,
        replace=replace,
        test=_test(),
    )
    if not ok:
        return _ret(name, False, f"Join precheck failed: {value}")
    deleted = value.get("deleted") or []
    if not deleted:
        return _ret(name, True, "No join target is registered yet")
    if _test():
        return _ret(name, None, "Would delete NotReady Node: " + ", ".join(deleted))
    return _ret(
        name,
        True,
        "Deleted NotReady Node: " + ", ".join(deleted),
        {"deleted": deleted},
    )


def nodes_joined(
    name, source, targets, transport="minion", ignore_preflight_errors=None
):
    """Join ``targets`` with a fresh bootstrap token from ``source``."""
    ok, value = _runner(
        "kubeadm.join_node",
        targets=targets,
        source=source,
        transport=transport,
        test=_test(),
        ignore_preflight_errors=ignore_preflight_errors or [],
    )
    if not ok:
        return _ret(name, False, f"Join failed: {value}")
    lines = [f"{node}: {item.get('comment', '')}" for node, item in value.items()]
    failed = sorted(
        node for node, item in value.items() if item.get("result") is False
    )
    comment = "\n".join(lines)
    if failed:
        return _ret(name, False, f"Join failed on {', '.join(failed)}:\n{comment}")
    if _test():
        return _ret(name, None, comment)
    return _ret(name, True, comment, {"joined": sorted(value)})


def nodes_registered(
    name,
    source,
    targets,
    transport="minion",
    wait_ready=False,
    retries=30,
    interval=10,
):
    """Wait until every target has joined (kubelet, kubelet.conf, Node)."""
    if _test():
        return _ret(
            name,
            None,
            "Would check kubelet, kubelet.conf and Node registration"
            + (" and Ready" if wait_ready else "")
            + " on: " + ", ".join(targets),
        )
    attempts = max(1, int(retries))
    failed = {}
    for attempt in range(attempts):
        ok, value = _runner(
            "kubeadm.node_status",
            source=source,
            targets=targets,
            transport=transport,
            wait_ready=wait_ready,
        )
        failed = (
            {node: reason for node, reason in value.items() if reason}
            if ok else {"<runner>": value}
        )
        if not failed:
            return _ret(name, True, "Joined: " + ", ".join(targets))
        if attempt + 1 < attempts:
            time.sleep(max(0, float(interval)))
    details = "; ".join(f"{node}: {reason}" for node, reason in failed.items())
    return _ret(name, False, f"Postcheck failed after {attempts} attempts: {details}")


def node_meta(name, source, targets, transport="minion"):
    """Reconcile formula-owned labels and taints of every target."""
    changes = {}
    errors = []
    for node in targets:
        ok, value = _runner(
            "kubeadm.node_meta",
            source=source,
            node=node,
            transport=transport,
            test=_test(),
        )
        if not ok:
            errors.append(f"{node}: {value}")
            continue
        if any(value["labels"].values()) or any(value["taints"].values()):
            changes[node] = value
    if errors:
        if _test():
            return _ret(
                name, None,
                "Labels and taints are applied after join: " + "; ".join(errors),
            )
        return _ret(name, False, "Label/taint update failed: " + "; ".join(errors))
    if _test():
        comment = f"Would change: {changes}" if changes else "Labels and taints in sync"
        return _ret(name, None if changes else True, comment)
    return _ret(
        name,
        True,
        "Labels and taints updated" if changes else "Labels and taints in sync",
        changes,
    )


def join_cleanup(name, source, targets, transport="minion", keep_failed=False):
    """Reset failed targets and delete their Nodes (unless ``keep_failed``)."""
    ok, value = _runner(
        "kubeadm.join_cleanup",
        source=source,
        targets=targets,
        transport=transport,
        keep_failed=keep_failed,
        test=_test(),
    )
    if not ok:
        return _ret(name, False, f"Cleanup failed: {value}")
    if value.get("kept"):
        return _ret(
            name, True,
            "Failed nodes kept for debugging (keep_failed): "
            + ", ".join(value["kept"]),
        )
    reset = value.get("reset") or []
    if not reset:
        return _ret(name, True, "No failed node to clean up")
    if _test():
        return _ret(name, None, "Would reset: " + ", ".join(reset))
    return _ret(name, True, "Reset: " + ", ".join(reset), {"reset": reset})


def failure_budget(name, source, targets, transport="minion", max_fail=0):
    """Stop when more than ``max_fail`` earlier targets failed to join."""
    if _test():
        return _ret(
            name, None,
            f"Would allow up to {max_fail} failed node(s) of: " + ", ".join(targets),
        )
    ok, value = _runner(
        "kubeadm.node_status", source=source, targets=targets, transport=transport
    )
    if not ok:
        return _ret(name, False, f"Unable to count failed nodes: {value}")
    failed = sorted(node for node, reason in value.items() if reason)
    if len(failed) > int(max_fail):
        return _ret(
            name, False,
            f"{len(failed)} node(s) failed to join (max_fail {max_fail}): "
            + ", ".join(failed),
        )
    return _ret(name, True, f"{len(failed)} failed node(s), max_fail {max_fail}")
