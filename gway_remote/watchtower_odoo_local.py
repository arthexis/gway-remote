"""Fixed Watchtower-local Odoo read adapter; owns no credentials or executables."""
import errno
import json
from pathlib import Path
import socket
import stat
import sys

SOCKET = Path("/run/gway-odoo-reads.sock")
NAME = "odoo__crm_opportunity_search"
LISTS = {"odoo__crm_stage_list", "odoo__crm_team_list"}
DETAIL = "odoo__crm_opportunity_get"
VEHICLE_GET = "odoo__vehicle_get"
VEHICLE_SEARCH = "odoo__vehicle_search"
VEHICLE_READS = {VEHICLE_GET, VEHICLE_SEARCH}
QUOTE_SEARCH = "odoo__quotation_search"
PREVIEW = "odoo__quotation_preview"
BLOG_SEARCH = "odoo__blog_post_search"
BLOG_GET = "odoo__blog_post_get"
BLOG_READS = {BLOG_GET, BLOG_SEARCH}
TOOLS = {NAME, DETAIL, QUOTE_SEARCH, PREVIEW} | LISTS | VEHICLE_READS | BLOG_READS
MAX_REQUEST = 4096
MAX_RESULT = 256 * 1024


class NotDispatched(Exception):
    """No request reached the local owner; existing Odoo route remains safe."""


def encode_request(name, args):
    return json.dumps({"operation": name.removeprefix("odoo__"), "arguments": args},
                      ensure_ascii=True, allow_nan=False, separators=(",", ":")).encode() + b"\n"


def can_preview(args):
    if set(args) != {"manifest"} or type(args["manifest"]) is not dict:
        return False
    manifest = args["manifest"]
    if set(manifest) - {"template_id", "customer", "edits", "inserts", "naming"}:
        return False
    tid, customer = manifest.get("template_id"), manifest.get("customer")
    if (type(tid) is not int or not 1 <= tid < 2**31 or type(customer) is not dict
            or set(customer) - {"name", "email", "phone"} or type(customer.get("name")) is not str
            or not 2 <= len(customer["name"]) <= 150
            or any(type(value) is not str for value in customer.values())):
        return False
    for key in ("edits", "inserts"):
        entries = manifest.get(key, [])
        if type(entries) is not list or len(entries) > 200 or any(type(e) is not dict for e in entries):
            return False
    try:
        return len(encode_request(PREVIEW, args)) <= MAX_REQUEST
    except (TypeError, ValueError, RecursionError):
        return False


def can_read(name, args):
    if name not in TOOLS or type(args) is not dict or "node" in args:
        return False
    from .mcp_principal_admission import owner_bound
    if owner_bound("odoo"):
        return False
    if name == PREVIEW:
        return can_preview(args)
    if name in (DETAIL, VEHICLE_GET, BLOG_GET):
        return set(args) == {"id"} and type(args["id"]) is int and 1 <= args["id"] < 2**31
    if name in (QUOTE_SEARCH, BLOG_SEARCH):
        query, limit = args.get("query"), args.get("limit", 10)
        return (set(args) <= {"query", "limit"} and type(query) is str and 1 <= len(query) <= 120
                and (name == BLOG_SEARCH or query.strip()) and not any(ord(char) < 32 for char in query)
                and type(limit) is int and 1 <= limit <= 20)
    if name == VEHICLE_SEARCH:
        query, limit = args.get("query"), args.get("limit", 10)
        return (set(args) <= {"query", "limit", "field"} and args.get("field") == "vin"
                and type(query) is str and 1 <= len(query) <= 120
                and not any(ord(char) < 32 for char in query)
                and type(limit) is int and 1 <= limit <= 20)
    if name in LISTS:
        limit, offset = args.get("limit", 20), args.get("offset", 0)
        return (set(args) <= {"limit", "offset"} and type(limit) is int and 1 <= limit <= 20
                and type(offset) is int and 0 <= offset <= 200)
    from .mcp_gateway_federation import FederatedProviders
    # Use the exact existing typed direct-read contract, without changing the
    # caller's node or granting generic local execution on Watchtower.
    class _Contract:
        canonical = True
    return (FederatedProviders.bounded_read_provider(_Contract(), name, {"node": "gway-001", **args})
            == "odoo" and args.get("limit", 20) <= 20)


def call(args, path=SOCKET, *, name=NAME):
    if not can_read(name, args):
        raise PermissionError("local_odoo_read_not_admitted")
    try:
        details = path.lstat()
    except FileNotFoundError:
        raise NotDispatched() from None
    if (not stat.S_ISSOCK(details.st_mode) or details.st_uid != 0
            or stat.S_IMODE(details.st_mode) != 0o660):
        raise PermissionError("untrusted_local_odoo_socket")
    payload = encode_request(name, args)
    if len(payload) > MAX_REQUEST:
        raise ValueError("local_odoo_request_too_large")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(25 if name in (QUOTE_SEARCH, PREVIEW) else 10)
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
    if name == PREVIEW and type(reply) is dict:
        if reply in ({"error": "quotation_preview_template_missing"}, {"error": "quotation_preview_unavailable"}):
            if reply["error"] == "quotation_preview_template_missing":
                try:
                    print("watchtower_odoo_preview=template_missing", file=sys.stderr, flush=True)
                except OSError:
                    pass
            return {"content": [{"type": "text", "text": json.dumps({"error": "quotation_preview_unavailable"})}],
                    "isError": True}
        if (set(reply) != {"result"} or type(reply["result"]) is not dict
                or reply["result"].get("status") != "preview_only"):
            raise RuntimeError("invalid_local_odoo_preview_result")
        return {"content": [{"type": "text", "text": json.dumps(reply["result"], ensure_ascii=False)}]}
    if type(reply) is not dict or set(reply) != {"result"} or type(reply["result"]) is not list:
        raise RuntimeError("local_odoo_read_failed")
    rows = reply["result"]
    default_limit = 10 if name in (VEHICLE_SEARCH, QUOTE_SEARCH, BLOG_SEARCH) else 20
    limit = 1 if name in (DETAIL, VEHICLE_GET, BLOG_GET) else args.get("limit", default_limit)
    if len(rows) > limit or any(type(row) is not dict for row in rows):
        raise RuntimeError("invalid_local_odoo_result")
    return {"content": [{"type": "text", "text": json.dumps(rows, ensure_ascii=False)}]}


def local_result(name, args, env):
    if (env.get("GWAY_ODOO_WATCHTOWER_LOCAL_READ") != "1" or not can_read(name, args)
            or (name == PREVIEW and env.get("GWAY_ODOO_WATCHTOWER_PREVIEW") != "1")
            or (name in BLOG_READS and env.get("GWAY_ODOO_WATCHTOWER_BLOG_READS") != "1")
            or (name == QUOTE_SEARCH and env.get("GWAY_ODOO_WATCHTOWER_QUOTE_SEARCH") != "1")
            or (name in VEHICLE_READS and env.get("GWAY_ODOO_WATCHTOWER_VEHICLE_READS") != "1")
            or (name in (LISTS | {DETAIL}) and env.get("GWAY_ODOO_WATCHTOWER_CRM_READS") != "1")):
        return None
    try:
        result = call(args, name=name)
    except NotDispatched:
        return None
    # Operator verification counts delivery without logging records or query.
    try:
        print("watchtower_odoo_local_read=returned", file=sys.stderr, flush=True)
        if name in VEHICLE_READS:
            print("watchtower_odoo_vehicle_read=returned", file=sys.stderr, flush=True)
        if name == QUOTE_SEARCH:
            print("watchtower_odoo_quote_search=returned", file=sys.stderr, flush=True)
        if name in BLOG_READS:
            print("watchtower_odoo_blog_read=returned", file=sys.stderr, flush=True)
        if name == PREVIEW and result.get("isError") is not True:
            print("watchtower_odoo_preview=returned", file=sys.stderr, flush=True)
    except OSError:
        pass
    return result
