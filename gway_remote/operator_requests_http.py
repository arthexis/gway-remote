"""Opt-in private HTTP interface. No command execution or global feed projection."""
from pathlib import Path
import json
import http.client
import re
import sqlite3
from urllib.parse import parse_qs, urlsplit

from .activity_feed import EventConflict, FeedCapacityError, MAX_EVENT_BYTES
from .activity_feed_http import _respond, _number, _unique_pairs, _invalid_constant
from .lcd_sound_grant_store import load_operator_grants
from .operator_requests import _principal, _ID, RequestClosed

PATH = "/api/operator-requests"
GRANTS = Path("/etc/gway-remote/operator-requests.json")
PUBLISH = "gway:request-publish"
RESPOND = "gway:feed-respond"
# Reserved logical operator inbox, authenticated by the existing mobile API.
MOBILE_OPERATOR = "000000000000000000000000"


def is_request_path(path):
    raw = path.split("?", 1)[0]
    return raw == PATH or raw.startswith(PATH + "/")


def validate_grants(grants):
    """Each producer has exactly one designated enabled responder."""
    if type(grants) is not dict or len(grants) > 64:
        raise ValueError("invalid request grants")
    for principal, rule in grants.items():
        _principal(principal)
        if type(rule) is not dict or type(rule.get("enabled")) is not bool:
            raise ValueError("invalid request grant")
        if rule.get("role") == "producer":
            if (set(rule) not in ({"enabled", "role", "responder"}, {"enabled", "role", "responder", "local_reply"})
                    or ("local_reply" in rule and type(rule["local_reply"]) is not bool)
                    or principal == MOBILE_OPERATOR):
                raise ValueError("invalid producer grant")
            target = _principal(rule["responder"])
            target_rule = grants.get(target)
            if target == principal or (rule.get("local_reply") and target != MOBILE_OPERATOR) or type(target_rule) is not dict or target_rule.get("role") != "responder":
                raise ValueError("invalid responder binding")
        elif rule.get("role") == "responder":
            if set(rule) != {"enabled", "role"}:
                raise ValueError("invalid responder grant")
        else:
            raise ValueError("unknown request role")
    return grants


def load_request_grants():
    return validate_grants(load_operator_grants(GRANTS, reject_duplicates=True))


def parse_body(raw):
    if not 0 < len(raw) <= MAX_EVENT_BYTES:
        raise ValueError("invalid body size")
    return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_pairs,
                      parse_constant=_invalid_constant)


class OperatorRequestAPI:
    def __init__(self, store, verifier, load_grants=load_request_grants, *, mobile_verify=None, feed_grants=None):
        self.store, self.verifier, self.load_grants = store, verifier, load_grants
        self.mobile_verify = mobile_verify
        self.feed_grants = feed_grants

    def authenticate(self, bearer):
        for role, scope in (("producer", PUBLISH), ("responder", RESPOND)):
            if self.verifier.verify(bearer, required_scope=scope):
                actor = self.verifier.request_principal(bearer, scope=scope)
                grants = validate_grants(self.load_grants())
                grant = grants.get(actor, {})
                if actor == MOBILE_OPERATOR or grant.get("enabled") is not True or grant.get("role") != role:
                    raise PermissionError("request grant required")
                return actor, role, grants
        # The existing feed publisher is scoped to its own explicit routing
        # grant, and must remain enabled in the feed policy.
        if self.feed_grants is not None and self.verifier.verify(bearer, required_scope="gway:feed-publish"):
            actor = self.verifier.feed_principal(bearer)
            grants = validate_grants(self.load_grants())
            grant = grants.get(actor, {})
            feed = self.feed_grants().get(actor, {})
            if (actor == MOBILE_OPERATOR or grant.get("enabled") is not True
                    or grant.get("role") != "producer" or feed.get("enabled") is not True
                    or feed.get("source") != "/nodes/gway-001" or "gway-001" not in feed.get("nodes", [])):
                raise PermissionError("request publisher not permitted")
            return actor, "producer", grants
        # Never reinterpret an MCP-format bearer as a mobile credential.
        # All authenticated mobile devices share the existing operator inbox.
        if (self.mobile_verify is not None and not bearer.startswith("gwr_")
                and re.fullmatch(r"[!-~]{1,153}", bearer)):
            grants = validate_grants(self.load_grants())
            if grants.get(MOBILE_OPERATOR) == {"enabled": True, "role": "responder"}:
                if self.mobile_verify("Bearer " + bearer):
                    return MOBILE_OPERATOR, "responder", grants
        raise PermissionError("request credential required")

    def dispatch(self, method, path, identity, body=None):
        actor, role, grants = identity
        if len(path) > 2048:
            raise ValueError("path too long")
        parsed = urlsplit(path)
        if parsed.scheme or parsed.netloc or parsed.fragment:
            raise ValueError("invalid path")
        if parsed.path == PATH:
            if method == "POST":
                if parsed.query:
                    raise ValueError("unexpected query")
                if role != "producer":
                    raise PermissionError("producer required")
                target = grants[actor]["responder"]
                if grants[target]["enabled"] is not True:
                    raise PermissionError("responder disabled")
                record, inserted = self.store.create(body, producer=actor, responder=target)
                return (201 if inserted else 200), record
            if method == "GET":
                local = role == "producer" and grants[actor].get("local_reply") is True and grants.get(MOBILE_OPERATOR, {}).get("enabled") is True
                if role != "responder" and not local:
                    raise PermissionError("responder required")
                query = parse_qs(parsed.query, keep_blank_values=True, strict_parsing=True,
                                 max_num_fields=2, encoding="utf-8", errors="strict")
                if set(query) - {"after", "limit"} or any(len(v) != 1 for v in query.values()):
                    raise ValueError("invalid query")
                return 200, self.store.list_pending(responder=MOBILE_OPERATOR if local else actor,
                    producer=actor if local else None, after=_number(query.get("after", ["0"])[0], 2**63 - 1),
                    limit=_number(query.get("limit", ["20"])[0], 20, 1))
        parts = parsed.path[len(PATH)+1:].split("/")
        if (not parsed.path.startswith(PATH + "/") or parsed.query
                or not _ID.fullmatch(parts[0])):
            raise KeyError("unknown path")
        request_id = parts[0]
        if method == "GET" and len(parts) == 1:
            return 200, self.store.get(request_id, actor=actor, role=role)
        if method == "POST" and len(parts) == 2:
            if parts[1] == "answer":
                local = role == "producer" and grants[actor].get("local_reply") is True and grants.get(MOBILE_OPERATOR, {}).get("enabled") is True
                if role != "responder" and not local:
                    raise PermissionError("responder required")
                record, _ = self.store.answer(request_id, body, responder=MOBILE_OPERATOR if local else actor,
                                              producer=actor if local else None)
                return 200, record
            if parts[1] == "cancel":
                if role != "producer":
                    raise PermissionError("producer required")
                if type(body) is not dict or body:
                    raise ValueError("empty object required")
                record, _ = self.store.cancel(request_id, producer=actor)
                return 200, record
        raise KeyError("unknown path")


def handle(handler, method):
    handler.close_connection = True
    api = getattr(handler.server, "operator_requests", None)
    if api is None:
        return _respond(handler, 404, {"error": "not_found"})
    headers = handler.headers
    if headers.get("Origin") is not None or headers.get("Transfer-Encoding") is not None:
        return _respond(handler, 403, {"error": "forbidden"})
    auth = headers.get_all("Authorization", [])
    if len(auth) != 1 or not auth[0].startswith("Bearer ") or len(auth[0]) > 256:
        return _respond(handler, 401, {"error": "unauthorized"})
    try:
        identity = api.authenticate(auth[0][7:])
        lengths = headers.get_all("Content-Length", [])
        body = None
        if method == "GET":
            if lengths:
                raise ValueError("unexpected body")
        elif method == "POST":
            if len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,10}", lengths[0]):
                raise ValueError("invalid body length")
            length = int(lengths[0])
            if not 0 < length <= MAX_EVENT_BYTES:
                return _respond(handler, 413, {"error": "request_too_large"})
            types = headers.get_all("Content-Type", [])
            if len(types) != 1 or types[0].strip().lower() != "application/json":
                return _respond(handler, 415, {"error": "unsupported_media_type"})
            handler.connection.settimeout(5)
            raw = handler.rfile.read(length)
            if len(raw) != length:
                raise ValueError("incomplete body")
            body = parse_body(raw)
        else:
            return _respond(handler, 405, {"error": "method_not_allowed"})
        status, value = api.dispatch(method, handler.path, identity, body)
    except PermissionError:
        status, value = 403, {"error": "forbidden"}
    except KeyError:
        status, value = 404, {"error": "not_found"}
    except RequestClosed:
        status, value = 409, {"error": "request_closed"}
    except EventConflict:
        status, value = 409, {"error": "request_conflict"}
    except (ValueError, TypeError, UnicodeError, RecursionError):
        status, value = 400, {"error": "invalid_request"}
    except (FeedCapacityError, sqlite3.Error, OSError, RuntimeError, http.client.HTTPException):
        status, value = 503, {"error": "requests_unavailable"}
    return _respond(handler, status, value)
