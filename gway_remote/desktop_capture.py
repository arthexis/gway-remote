"""Canary-only, independently consented full compositor capture.

No browser access, input injection, caller-selected path or shell. This provider
is deliberately execute-scoped: visible desktop pixels may contain private data.
"""
import base64
import json
import os
from pathlib import Path
import pwd
import selectors
import socket
import stat
import struct
import subprocess
import sys
import time

POLICY = Path("/etc/gway-desktop/capture.json")
MAX_PNG = 180_000  # base64 + JSON stays below the 262144-byte stdio limit
MAX_REQUEST = 8192
MAX_CONSENT_SECONDS = 1800
TIMEOUT = 5
PNG = b"\x89PNG\r\n\x1a\n"


class CaptureDenied(Exception):
    pass


class CaptureFailed(Exception):
    pass


def validate_consent(value, now):
    if (type(value) is not dict or set(value) != {"expires_at"} or
            type(value["expires_at"]) is not int or
            not 0 < value["expires_at"] - now <= MAX_CONSENT_SECONDS):
        raise CaptureDenied("consent_absent")
    return value["expires_at"]


def read_consent():
    try:
        parent = POLICY.parent.lstat()
        if (not stat.S_ISDIR(parent.st_mode) or parent.st_uid != 0 or
                parent.st_mode & 0o022):
            raise CaptureDenied("consent_absent")
        fd = os.open(POLICY, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or
                    info.st_mode & 0o022 or info.st_size > 1024):
                raise CaptureDenied("consent_absent")
            raw = os.read(fd, 1025)
        finally:
            os.close(fd)
        if len(raw) > 1024:
            raise CaptureDenied("consent_absent")
        return validate_consent(json.loads(raw), time.time())
    except (OSError, ValueError, UnicodeError):
        raise CaptureDenied("consent_absent") from None


def compositor_env():
    uid = os.geteuid()
    if (socket.gethostname() != "gway-001" or uid == 0 or
            pwd.getpwuid(uid).pw_name != "arthe"):
        raise CaptureDenied("desktop_not_approved")
    runtime = Path("/run/user") / str(uid)
    try:
        directory = runtime.lstat()
        display = (runtime / "wayland-0").lstat()
        if (not stat.S_ISDIR(directory.st_mode) or directory.st_uid != uid or
                directory.st_mode & 0o022 or not stat.S_ISSOCK(display.st_mode) or
                display.st_uid != uid):
            raise CaptureDenied("desktop_not_approved")
    except OSError:
        raise CaptureDenied("desktop_not_approved") from None
    return {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8",
            "XDG_RUNTIME_DIR": str(runtime), "WAYLAND_DISPLAY": "wayland-0"}


def capture_png(env, *, scale=0.5, max_png=MAX_PNG):
    deadline = time.monotonic() + TIMEOUT
    output = bytearray()
    try:
        argv = ["/usr/bin/grim", "-t", "png"]
        if scale is not None:
            argv += ["-s", str(scale)]
        proc = subprocess.Popen(
            argv + ["-"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, env=env)
    except OSError:
        raise CaptureFailed("capture_unavailable") from None
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(proc.stdout, selectors.EVENT_READ)
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not selector.select(remaining):
                    raise CaptureFailed("capture_timeout")
                chunk = os.read(proc.stdout.fileno(), min(65536, max_png + 1 - len(output)))
                if not chunk:
                    break
                output.extend(chunk)
                if len(output) > max_png:
                    raise CaptureFailed("capture_too_large")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise CaptureFailed("capture_timeout")
        if proc.wait(timeout=remaining) != 0:
            raise CaptureFailed("capture_unavailable")
        return bytes(output)
    except subprocess.TimeoutExpired:
        raise CaptureFailed("capture_timeout") from None
    except OSError:
        raise CaptureFailed("capture_unavailable") from None
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        proc.stdout.close()


def png_info(data):
    if (not 33 <= len(data) <= MAX_PNG or data[:8] != PNG or
            data[8:16] != b"\x00\x00\x00\x0dIHDR" or
            data[-12:] != b"\x00\x00\x00\x00IEND\xaeB\x60\x82"):
        raise CaptureFailed("capture_invalid")
    width, height = struct.unpack(">II", data[16:24])
    if not (0 < width <= 4096 and 0 < height <= 4096):
        raise CaptureFailed("capture_invalid")
    return width, height


def declarations():
    return [{"name": "capture",
             "description": "Capture one complete gway-001 compositor PNG. Private visible data; independent short-lived operator consent required.",
             "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
             "annotations": {"readOnlyHint": False, "destructiveHint": False}}]


def capture():
    consent = read_consent()
    env = compositor_env()
    data = capture_png(env)
    width, height = png_info(data)
    # An expired or revoked grant never releases the captured pixels.
    if read_consent() != consent:
        raise CaptureDenied("consent_changed")
    return {"content": [
        {"type": "text", "text": json.dumps({"width": width, "height": height,
            "scale": 0.5, "mime_type": "image/png"}, separators=(",", ":"))},
        {"type": "image", "mimeType": "image/png",
         "data": base64.b64encode(data).decode("ascii")}], "isError": False}


def dispatch(method, params):
    if method == "initialize":
        return {"protocolVersion": "2025-03-26", "capabilities": {"tools": {}},
                "serverInfo": {"name": "gway-desktop", "version": "1"}}
    if method == "tools/list":
        return {"tools": declarations()}
    if method != "tools/call" or params != {"name": "capture", "arguments": {}}:
        raise ValueError("invalid_request")
    try:
        return capture()
    except (CaptureDenied, CaptureFailed) as error:
        return {"content": [{"type": "text", "text": json.dumps(
            {"ok": False, "state": str(error)}, separators=(",", ":"))}],
            "isError": True}


def main():
    while True:
        raw = sys.stdin.buffer.readline(MAX_REQUEST + 1)
        if not raw or len(raw) > MAX_REQUEST or not raw.endswith(b"\n"):
            return
        request_id = None
        try:
            msg = json.loads(raw)
            if type(msg) is not dict or msg.get("jsonrpc") != "2.0":
                raise ValueError("invalid_request")
            if "id" not in msg:
                continue
            request_id = msg["id"]
            response = {"result": dispatch(msg.get("method"), msg.get("params", {}))}
        except (ValueError, TypeError, KeyError):
            response = {"error": {"code": -32602, "message": "Invalid desktop request"}}
        print(json.dumps({"jsonrpc": "2.0", "id": request_id, **response},
                         separators=(",", ":")), flush=True)


if __name__ == "__main__":
    main()
