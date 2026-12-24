"""Opt-in warm SSH for a narrow, already authorized Android navigation lane."""
from contextlib import contextmanager
from contextvars import ContextVar
import os

from .mcp_warm_status_ssh import _Pool

_FLAG = "GWAY_MCP_WARM_ANDROID_NAVIGATION_001"
_SCOPE = ContextVar("warm_android_navigation", default=None)
_KEYS = frozenset({"BACK", "HOME", "WAKEUP"})
_POOL = _Pool(metric="gway_mcp_warm_navigation_ssh", channels=1)


def _enabled_key(arguments):
    if type(arguments) is not dict or set(arguments) != {"key"}:
        return None
    value = arguments["key"]
    return value if type(value) is str and value in _KEYS else None


@contextmanager
def navigation_scope(name, arguments, routes, *, authorized_scope):
    """Enter only after existing execute admission and owner binding checks.

    This is a transport optimization, never a route or permission grant.
    Match the actual node's canonical route rather than the representative.
    """
    key = None
    if (os.environ.get(_FLAG) == "1" and authorized_scope == "execute"
            and name == "android__key" and type(arguments) is dict
            and set(arguments) == {"node", "key"} and arguments["node"] == "gway-001"):
        route = routes.get(name)
        if type(route) is tuple and len(route) == 6 and type(route[5]) is dict:
            target = route[5].get("gway-001")
            if type(target) is tuple and target[:4] == ("gway-001", "android", "key", "execute"):
                key = _enabled_key({"key": arguments["key"]})
    token = _SCOPE.set(key)
    try:
        yield
    finally:
        _SCOPE.reset(token)


def applies(node, request):
    key = _SCOPE.get()
    return (key is not None and node.node == request.get("node") == "gway-001"
            and request.get("operation") == "provider_call"
            and request.get("provider") == "android" and request.get("tool") == "key"
            and _enabled_key(request.get("arguments")) == key)


def run(node, argv, runner, **kwargs):
    return _POOL.run(node, argv, runner, **kwargs)
