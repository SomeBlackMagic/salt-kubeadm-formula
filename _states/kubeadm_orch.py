"""Master-side states for ``orch.kubeadm.*`` orchestrations.

Unlike ``salt.runner``, which only reports "would be executed" under
``test=True``, these states run in test mode too:

- ``event`` sends progress events. In test mode the tag gets a ``test``
  segment (``kubeadm/bootstrap/done/x`` becomes
  ``kubeadm/test/bootstrap/done/x``), so reactors bound to real scenario
  tags never fire on a dry run.
- ``endpoint_reachable`` is read-only and checks the endpoint in both modes.

Orchestrate loads them from the master's extension modules: run
``salt-run saltutil.sync_states`` (or ``sync_all``) after installing the
formula. Node states never send events; salt-ssh nodes have no event bus.
"""

from __future__ import annotations

import salt.utils.event


__virtualname__ = "kubeadm_orch"


def __virtual__():
    return __virtualname__


def _ret(name, result, comment):
    return {"name": name, "result": result, "changes": {}, "comment": comment}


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
