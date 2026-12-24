"""Local stdio MCP adapter for the installed, narrowly scoped HTTPS client.

Not advertised in the general execution gateway. A Codex process can use the
producer adapter with its own credential, never the operator responder token.
"""
import argparse
import json
import sys

from .operator_requests_client import CONFIG, RequestClient, RequestClientError, load_config
from .activity_feed_http import _unique_pairs, _invalid_constant

MAX_LINE = 65536
ID = {"type": "string", "pattern": "^[a-f0-9]{32}$"}
CHOICE = {"type": "object", "properties": {"id": {"type": "string"}, "label": {"type": "string"}},
          "required": ["id", "label"], "additionalProperties": False}
CREATE = {
    "id": ID, "task_id": {"type": "string"}, "title": {"type": "string", "maxLength": 160},
    "question": {"type": "string", "maxLength": 2048},
    "choices": {"type": "array", "items": CHOICE, "maxItems": 8},
    "multiple": {"type": "boolean"}, "allow_text": {"type": "boolean"},
    "expires_at": {"type": "string", "description": "Stable absolute RFC3339 expiration, max seven days"},
}


def tool(name, description, props, required, read):
    return {"name": name, "description": description,
            "inputSchema": {"type": "object", "properties": props, "required": list(required),
                            "additionalProperties": False},
            "annotations": {"readOnlyHint": read, "destructiveHint": name == "request_cancel",
                            "idempotentHint": True}}


GET = tool("request_get", "Retrieve your assigned request and its current response.", {"request_id": ID},
           ["request_id"], True)
PRODUCER_TOOLS = (
    tool("request_create", "Submit an immutable question to the configured operator; retain ID and expiration for replay. Does not wait or execute.",
         CREATE, CREATE, False), GET,
    tool("request_cancel", "Cancel your pending question only.", {"request_id": ID}, ["request_id"], False),
)
RESPONDER_TOOLS = (
    tool("request_pending", "List pending questions assigned to this operator.",
         {"after": {"type": "integer", "minimum": 0}, "limit": {"type": "integer", "minimum": 1, "maximum": 20}},
         [], True), GET,
    tool("request_answer", "Submit an explicitly chosen answer; never grants shell or execution approval.",
         {"request_id": ID, "id": ID, "selected": {"type": "array", "items": {"type": "string"}, "maxItems": 8},
          "text": {"type": ["string", "null"], "maxLength": 2048}},
         ["request_id", "id", "selected", "text"], False),
)


def dispatch(client, method, params):
    tools = PRODUCER_TOOLS if client.config["role"] == "producer" else RESPONDER_TOOLS
    if method == "initialize":
        return {"protocolVersion": "2025-03-26", "capabilities": {"tools": {}},
                "serverInfo": {"name": "gway-operator-requests", "version": "1"}}
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": list(tools)}
    if method != "tools/call" or type(params) is not dict or set(params) != {"name", "arguments"}:
        raise ValueError("unsupported method")
    name, args = params["name"], params["arguments"]
    definition = next((t for t in tools if t["name"] == name), None)
    if definition is None or type(args) is not dict:
        raise ValueError("invalid tool")
    schema = definition["inputSchema"]
    if set(args) - schema["properties"].keys() or not set(schema["required"]) <= args.keys():
        raise ValueError("invalid arguments")
    try:
        if name == "request_create":
            value = client.create(args)
        elif name == "request_get":
            value = client.get(args["request_id"])
        elif name == "request_cancel":
            value = client.cancel(args["request_id"])
        elif name == "request_pending":
            value = client.pending(**args)
        else:
            value = client.answer(args["request_id"], {k: args[k] for k in ("id", "selected", "text")})
        error = False
    except RequestClientError as exc:
        value, error = {"error": "request_rejected", "http_status": exc.status}, True
    except (OSError, ValueError, TypeError, RuntimeError, RecursionError):
        value, error = {"error": "request_unavailable_or_invalid"}, True
    return {"content": [{"type": "text", "text": json.dumps(value, ensure_ascii=True)}], "isError": error}


def serve(client, source, target):
    while True:
        raw = source.readline(MAX_LINE + 1)
        if not raw or len(raw) > MAX_LINE or not raw.endswith(b"\n"):
            return
        request_id = None
        try:
            msg = json.loads(raw, object_pairs_hook=_unique_pairs, parse_constant=_invalid_constant)
            if type(msg) is not dict or msg.get("jsonrpc") != "2.0":
                raise ValueError("invalid request")
            if "id" not in msg:
                continue
            request_id = msg["id"]
            if type(request_id) not in (str, int):
                request_id = None
                raise ValueError("invalid request id")
            result = {"result": dispatch(client, msg.get("method"), msg.get("params", {}))}
        except (ValueError, TypeError, KeyError, RecursionError):
            result = {"error": {"code": -32602, "message": "Invalid or unsupported operator request"}}
        target.write(json.dumps({"jsonrpc": "2.0", "id": request_id, **result}, ensure_ascii=True) + "\n")
        target.flush()


def main(argv=None):
    parser = argparse.ArgumentParser(prog="gway-remote request-mcp")
    parser.add_argument("--config", default=str(CONFIG), help="Private request configuration file")
    args = parser.parse_args(argv)
    try:
        client = RequestClient(load_config(args.config))
    except (OSError, ValueError, TypeError, RuntimeError):
        print("operator request MCP configuration unavailable", file=sys.stderr)
        return 1
    serve(client, sys.stdin.buffer, sys.stdout)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
