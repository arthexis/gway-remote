"""Bounded, pinned HTTPS client for the private Operator Requests API.

Credentials live in a separately provisioned owner-only file, never in argv
or tool arguments. This client does not retry uncertain writes automatically.
The caller retains the original immutable request or answer ID for replay.
"""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import time
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, build_opener, ProxyHandler

from .activity_feed import _canonical, _utc
from .activity_feed_cli import NoRedirect, read_private
from .operator_requests import _ID, _identifier, validate_request, validate_answer
from .operator_requests_http import PATH, parse_body

CONFIG = Path.home() / ".config/gway-remote/operator-requests.json"
MAX_RESPONSE = 1024 * 1024
MAX_WAIT = 3600


class RequestClientError(RuntimeError):
    def __init__(self, status):
        self.status = status
        super().__init__(f"operator request HTTP {status}")


def load_config(path=CONFIG):
    path = Path(path)
    if path == CONFIG and not path.exists() and not path.is_symlink():
        # Reuse the already provisioned Feed publisher without copying its key.
        from .activity_feed_cli import load_config as load_feed_config
        feed = load_feed_config()
        if feed["endpoint"] != "https://remote.arthexis.com/api/feed/events":
            raise ValueError("trusted Feed origin required")
        return {"endpoint": "https://remote.arthexis.com" + PATH,
                "token_file": feed["token_file"], "role": "producer"}
    config = parse_body(read_private(path, 4096))
    if type(config) is not dict or set(config) != {"endpoint", "token_file", "role"}:
        raise ValueError("invalid operator request configuration")
    endpoint = config["endpoint"]
    if type(endpoint) is not str or any(c.isspace() or c == "\\" for c in endpoint):
        raise ValueError("invalid endpoint")
    parsed = urlsplit(endpoint)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
            or parsed.password is not None or parsed.path != PATH or "?" in endpoint or "#" in endpoint):
        raise ValueError("pinned HTTPS operator request endpoint required")
    if parsed.port is not None and not 1 <= parsed.port <= 65535:
        raise ValueError("invalid endpoint port")
    if config["role"] not in ("producer", "responder"):
        raise ValueError("invalid role")
    if type(config["token_file"]) is not str or not Path(config["token_file"]).is_absolute():
        raise ValueError("absolute credential path required")
    return config


class RequestClient:
    def __init__(self, config, *, opener=None):
        self.config = config
        self.opener = opener or build_opener(ProxyHandler({}), NoRedirect())

    def _require(self, role):
        if self.config["role"] != role:
            raise PermissionError("request role not permitted")

    def _call(self, method, suffix="", body=None):
        token = read_private(self.config["token_file"], 256).decode("ascii").strip()
        if not re.fullmatch(r"gwr_[a-f0-9]{24}_[A-Za-z0-9_-]{1,128}", token):
            raise ValueError("invalid scoped credential format")
        headers = {"Authorization": "Bearer " + token, "Accept": "application/json"}
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = _canonical(body).encode("ascii")
        req = Request(self.config["endpoint"] + suffix, data=data, headers=headers, method=method)
        try:
            with self.opener.open(req, timeout=4) as resp:
                if resp.status not in (200, 201):
                    raise RequestClientError(resp.status)
                raw = resp.read(MAX_RESPONSE + 1)
                if len(raw) > MAX_RESPONSE:
                    raise ValueError("response exceeds limit")
                value = json.loads(raw)
                if type(value) is not dict:
                    raise ValueError("invalid response")
                return value
        except HTTPError as exc:
            code = exc.code
            exc.close()
            raise RequestClientError(code) from None

    @staticmethod
    def _receipt(record, request_id):
        if (type(record) is not dict or type(record.get("request")) is not dict
                or record["request"].get("id") != request_id
                or record.get("state") not in ("pending", "answered", "cancelled", "expired")):
            raise ValueError("invalid request receipt")
        request = validate_request(record["request"])
        if record["state"] == "answered":
            validate_answer(record.get("answer"), request)
        elif record.get("answer") is not None:
            raise ValueError("unexpected answer")
        return record

    def create(self, request):
        self._require("producer")
        request = validate_request(request)
        record = self._receipt(self._call("POST", body=request), request["id"])
        if validate_request(record["request"]) != request:
            raise ValueError("request receipt mismatch")
        return record

    def get(self, request_id):
        request_id = _identifier(request_id, _ID)
        return self._receipt(self._call("GET", "/" + request_id), request_id)

    def cancel(self, request_id):
        self._require("producer")
        request_id = _identifier(request_id, _ID)
        return self._receipt(self._call("POST", "/" + request_id + "/cancel", {}), request_id)

    def pending(self, *, after=0, limit=20):
        self._require("responder")
        if type(after) is not int or not 0 <= after < 2**63 or type(limit) is not int or not 1 <= limit <= 20:
            raise ValueError("invalid pagination")
        result = self._call("GET", "?" + urlencode({"after": after, "limit": limit}))
        if type(result.get("items")) is not list or len(result["items"]) > limit:
            raise ValueError("invalid pending response")
        return result

    def answer(self, request_id, answer):
        self._require("responder")
        request_id = _identifier(request_id, _ID)
        request = self.get(request_id)["request"]
        answer = validate_answer(answer, request)
        record = self._receipt(self._call("POST", "/" + request_id + "/answer", answer), request_id)
        if record["state"] != "answered" or record.get("answer") != answer:
            raise ValueError("answer receipt mismatch")
        return record

    def wait(self, request_id, seconds, *, clock=time.monotonic, sleep=time.sleep):
        """Bounded local polling only; no model calls or automatic task resumption."""
        if type(seconds) is not int or not 1 <= seconds <= MAX_WAIT:
            raise ValueError("wait must be 1..3600 seconds")
        deadline = clock() + seconds
        while True:
            record = self.get(request_id)
            remaining = deadline - clock()
            if record["state"] != "pending" or remaining <= 0:
                return record
            sleep(min(5, remaining))


def expiry(value, now=None):
    match = re.fullmatch(r"([1-9][0-9]{0,5})([smhd])", value)
    if not match:
        raise ValueError("expiry duration requires s, m, h, or d")
    seconds = int(match[1]) * {"s": 1, "m": 60, "h": 3600, "d": 86400}[match[2]]
    if seconds > 7 * 86400:
        raise ValueError("expiry exceeds seven days")
    return _utc(((now or datetime.now(timezone.utc)) + timedelta(seconds=seconds)).isoformat())
