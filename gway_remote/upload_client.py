"""Explicit local-file client for the existing TLS MCP endpoint."""
import argparse
import base64
import hashlib
import http.client
import json
import os
import secrets
import stat
import sys

from .node_file_upload import BASE, CHUNK, MAX_SIZE, validate


def request(arguments):
    # Do not forward credentials or file bytes through redirects.
    rpc_id = secrets.token_hex(16)
    payload = {"jsonrpc": "2.0", "id": rpc_id, "method": "tools/call",
               "params": {"name": "node_file_upload", "arguments": arguments}}
    client = http.client.HTTPSConnection("remote.arthexis.com", timeout=45)
    try:
        client.request("POST", "/mcp", json.dumps(payload).encode(), {
            "Content-Type": "application/json", "MCP-Protocol-Version": "2025-03-26",
            "Authorization": "Bearer " + os.environ["GWAY_UPLOAD_BEARER"]})
        response = client.getresponse()
        if response.status != 200:
            raise ValueError("upload unavailable")
        data = json.loads(response.read(8192))
        if data["id"] != rpc_id or data["result"].get("isError"):
            raise ValueError("upload rejected")
        return json.loads(data["result"]["content"][0]["text"])
    finally:
        client.close()


def transfer(stream, node, rid, *, call=request, action="begin"):
    info = os.fstat(stream.fileno())
    if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_SIZE:
        raise ValueError("unsupported source")
    digest = hashlib.sha256()
    remaining = info.st_size
    while remaining:
        block = stream.read(min(remaining, 256 * 1024))
        if not block:
            raise ValueError("source shortened")
        digest.update(block)
        remaining -= len(block)
    manifest = dict(node=node, request_id=rid, destination="staging",
                    size=info.st_size, sha256=digest.hexdigest())

    def send(operation, **fields):
        args = dict(manifest, action=operation, **fields)
        validate(args)
        result = call(args)
        if type(result) is not dict or any(result.get(k) != args[k] for k in BASE):
            raise ValueError("uncorrelated receipt")
        return result

    receipt = send(action)
    if action != "begin" or receipt["status"] != "partial":
        return receipt
    offset = receipt["offset"]
    if type(offset) is not int or not 0 <= offset <= info.st_size:
        raise ValueError("invalid resume point")
    stream.seek(offset)
    while offset < info.st_size:
        chunk = stream.read(min(CHUNK, info.st_size - offset))
        receipt = send("append", offset=offset, data=base64.b64encode(chunk).decode())
        if receipt["status"] != "partial":
            return receipt
        offset += len(chunk)
        if receipt["offset"] != offset:
            raise ValueError("unexpected offset")
    return send("complete")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("node")
    parser.add_argument("file")
    parser.add_argument("--request-id", required=True)
    parser.add_argument("--action", choices=("begin", "status", "cancel"), default="begin")
    args = parser.parse_args()
    try:
        fd = os.open(args.file, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as stream:
            result = transfer(stream, args.node, args.request_id, action=args.action)
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError, http.client.HTTPException):
        parser.exit(1, "Upload unconfirmed. Check status with the same request ID.\n")
    print(json.dumps(result, sort_keys=True))
    return 0 if result["status"] in ("complete", "cancelled", "partial", "missing") else 1


if __name__ == "__main__":
    sys.exit(main())
