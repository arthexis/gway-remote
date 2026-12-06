"""Fixed Watchtower-local Odoo read adapter; owns no credentials or executables."""
import errno
import json
from pathlib import Path
import socket
import stat
import sys

SOCKET = Path("/run/gway-odoo-reads.sock")
NAME = "odoo__crm_opportunity_search"
MAX_REQUEST = 4096
MAX_RESULT = 256 * 1024


class NotDispatched(Exception):
    """No request reached the local owner; existing Odoo route remains safe."""


def can_read(name, args):
    if name != NAME or type(args) is not dict or "node" in args:
        return False
    from .mcp_principal_admission import owner_bound
    if owner_bound("odoo"):
        return False
    from .mcp_gateway_federation import FederatedProviders
    # Use the exact existing typed direct-read contract, without changing the
    # caller's node or granting generic local execution on Watchtower.
    class _Contract:
        canonical = True
    return (FederatedProviders.bounded_read_provider(_Contract(), name, {"node": "gway-001", **args})
            == "odoo" and args.get("limit", 20) <= 20)


def call(args, path=SOCKET):
    if not can_read(NAME, args):
        raise PermissionError("local_odoo_read_not_admitted")
    try:
        details = path.lstat()
    except FileNotFoundError:
        raise NotDispatched() from None
    if (not stat.S_ISSOCK(details.st_mode) or details.st_uid != 0
            or stat.S_IMODE(details.st_mode) != 0o660):
        raise PermissionError("untrusted_local_odoo_socket")
    payload = json.dumps({"operation": "crm_opportunity_search", "arguments": args},
                         ensure_ascii=True, allow_nan=False, separators=(",", ":")).encode() + b"\n"
    if len(payload) > MAX_REQUEST:
        raise ValueError("local_odoo_request_too_large")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(10)
        try:
            client.connect(str(path))
        except OSError as exc:
            if exc.errno in (errno.ENOENT, errno.ECONNREFUSED):
                raise NotDispatched() from None
            raise
        # Never fall back after the request may have reached Odoo.
        client.sendall(payload)
        with client.makefile("rb") as stream:
            raw = stream.readline(MAX_RESULT + 2)
    if len(raw) > MAX_RESULT + 1 or not raw.endswith(b"\n"):
        raise RuntimeError("invalid_local_odoo_reply")
    reply = json.loads(raw)
    if type(reply) is not dict or set(reply) != {"result"} or type(reply["result"]) is not list:
        raise RuntimeError("local_odoo_read_failed")
    rows = reply["result"]
    if len(rows) > args.get("limit", 20) or any(type(row) is not dict for row in rows):
        raise RuntimeError("invalid_local_odoo_result")
    return {"content": [{"type": "text", "text": json.dumps(rows, ensure_ascii=False)}]}


def local_result(name, args, env):
    if env.get("GWAY_ODOO_WATCHTOWER_LOCAL_READ") != "1" or not can_read(name, args):
        return None
    try:
        result = call(args)
    except NotDispatched:
        return None
    # Operator verification counts delivery without logging records or query.
    try:
        print("watchtower_odoo_local_read=returned", file=sys.stderr, flush=True)
    except OSError:
        pass
    return result
