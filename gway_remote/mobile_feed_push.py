"""Opt-in FCM wake-ups for accepted MUD watch receipts; never export Feed text."""
from contextlib import closing
from datetime import datetime
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import threading
import time

from .activity_feed_http import _respond, _unique_pairs
from .mobile_feed_read import verify_mobile_key

PATH = "/api/v1/feed/push-registration"
MAX_INSTALLATIONS = 8
LEASE_SECONDS = 24 * 3600
WAKE_TYPE = "gway_mud_watch_v1"


def is_mud_watch(row, now):
    event = row["event"]
    data = event["data"]
    try:
        age = now - datetime.fromisoformat(row["received_at"].replace("Z", "+00:00")).timestamp()
    except (ValueError, OverflowError):
        return False
    return (0 <= age <= 120 and event["type"] == "notification.requested" and event["source"] == "/nodes/gway-001"
            and data.get("node") == "gway-001" and data.get("repository") is None
            and data["category"] == "notification" and data["title"] == "MUD watch"
            and bool(data["summary"]))


def envelope(project_package, token, binding):
    # No matches, messages, identifiers of Feed entries or credential material.
    return {"message": {"token": token, "data": {"kind": WAKE_TYPE, "binding": binding},
                        "android": {"priority": "high", "ttl": "120s",
                                    "collapse_key": "gway_mud_watch",
                                    "restricted_package_name": project_package}}}


class FcmSender:
    def __init__(self, project, *, package="com.arthexis.gwayremote", credentials_file=None):
        if not re.fullmatch(r"[a-z][a-z0-9-]{4,28}[a-z0-9]", project):
            raise ValueError("invalid FCM project")
        if package not in ("com.arthexis.gwayremote", "com.arthexis.gwayremote.canary"):
            raise ValueError("invalid FCM Android package")
        self.package = package
        # Optional dependency and ADC must be explicitly provisioned on Watchtower.
        import google.auth
        from google.auth.transport.requests import AuthorizedSession

        scopes = ["https://www.googleapis.com/auth/firebase.messaging"]
        if credentials_file is None:
            credentials, _ = google.auth.default(scopes=scopes)
        else:
            if package != "com.arthexis.gwayremote.canary":
                raise ValueError("explicit credentials are lab-only")
            credentials, _ = google.auth.load_credentials_from_file(str(credentials_file), scopes=scopes)
        self.session = AuthorizedSession(credentials, refresh_timeout=4)
        self.url = f"https://fcm.googleapis.com/v1/projects/{project}/messages:send"

    def __call__(self, token, binding):
        response = self.session.post(self.url, json=envelope(self.package, token, binding),
                                     allow_redirects=False, timeout=4, max_allowed_time=8)
        if response.status_code == 200:
            return "sent"
        if response.status_code == 404:
            try:
                details = response.json()["error"]["details"]
                if any(isinstance(item, dict) and item.get("errorCode") == "UNREGISTERED"
                       for item in details):
                    return "invalid"
            except (ValueError, KeyError, TypeError):
                pass
        return "retry"


class CanaryBindingDenied(PermissionError):
    """An authenticated registration is not for the configured lab device."""


class PushRelay:
    def __init__(self, path, feed, sender, *, clock=time.time, canary_binding=None):
        if canary_binding is not None and (
                type(canary_binding) is not str or not re.fullmatch(r"[0-9a-f]{32}", canary_binding)):
            raise ValueError("invalid canary binding")
        self.canary_binding = canary_binding
        self.path, self.feed, self.sender, self.clock = Path(path), feed, sender, clock
        # Never create a public token database or write to the Feed DB itself.
        directory = self.path.parent.lstat()
        if (not self.path.is_absolute() or self.path.parent.resolve() != self.path.parent
                or self.path.parent == self.path
                or not stat.S_ISDIR(directory.st_mode) or directory.st_uid != os.geteuid()
                or directory.st_mode & 0o077 or self.path == Path(feed.path).resolve()):
            raise PermissionError("private dedicated push directory required")
        fd = os.open(self.path, os.O_CREAT | os.O_NOFOLLOW | os.O_RDONLY, 0o600)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
                raise PermissionError("private push database required")
        finally:
            os.close(fd)
        with closing(self._db()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS installations(
                       binding TEXT PRIMARY KEY, token TEXT UNIQUE NOT NULL,
                       cursor INTEGER NOT NULL, expires INTEGER NOT NULL)""")
        self.stop = threading.Event()
        self.thread = None
        self.retry_after = {}

    def _db(self):
        return sqlite3.connect(self.path, timeout=2)

    def register(self, binding, token):
        if (type(binding) is not str or not re.fullmatch(r"[0-9a-f]{32}", binding)
                or type(token) is not str or not re.fullmatch(r"[A-Za-z0-9:_-]{24,512}", token)):
            raise ValueError("invalid registration")
        if self.canary_binding is not None and binding != self.canary_binding:
            raise CanaryBindingDenied("registration outside device canary")
        latest = self.feed.list_recent(limit=1, category="notification")["items"]
        cursor = latest[0]["seq"] if latest else 0
        now = int(self.clock())
        with closing(self._db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM installations WHERE expires <= ? OR (token = ? AND binding != ?)",
                       (now, token, binding))
            present = db.execute("SELECT 1 FROM installations WHERE binding = ?", (binding,)).fetchone()
            if not present and db.execute("SELECT count(*) FROM installations").fetchone()[0] >= MAX_INSTALLATIONS:
                raise OverflowError("push installation limit")
            db.execute("""INSERT INTO installations VALUES (?, ?, ?, ?)
                       ON CONFLICT(binding) DO UPDATE SET token=excluded.token, expires=excluded.expires""",
                       (binding, token, cursor, now + LEASE_SECONDS))

    def lab_ready(self):
        if self.canary_binding is None:
            return False
        with closing(self._db()) as db:
            return db.execute("SELECT 1 FROM installations WHERE binding=? AND expires>?",
                              (self.canary_binding, int(self.clock()))).fetchone() is not None

    def dispatch(self):
        now = self.clock()
        with closing(self._db()) as db:
            devices = db.execute(
                "SELECT binding,token,cursor FROM installations WHERE expires > ?"
                " AND (? IS NULL OR binding = ?)",
                (int(now), self.canary_binding, self.canary_binding)).fetchall()
        self.retry_after = {item[0]: self.retry_after[item[0]] for item in devices
                            if self.retry_after.get(item[0], 0) > now}
        for binding, token, cursor in devices:
            if self.stop.is_set():
                break
            if binding in self.retry_after:
                continue
            rows = self.feed.list_after(cursor, limit=50, category="notification")["items"]
            if not rows:
                continue
            # No network task can hold the Feed transaction or fail a publish.
            if any(is_mud_watch(row, now) for row in rows):
                try:
                    outcome = self.sender(token, binding)
                except Exception:  # An optional network integration cannot fail the gateway.
                    outcome = "retry"
            else:
                outcome = "sent"
            if outcome not in ("sent", "invalid"):
                self.retry_after[binding] = now + 30
                continue
            with closing(self._db()) as db, db:
                if outcome == "invalid":
                    db.execute("DELETE FROM installations WHERE binding=? AND token=?", (binding, token))
                else:
                    db.execute("UPDATE installations SET cursor=? WHERE binding=? AND token=? AND cursor=?",
                               (rows[-1]["seq"], binding, token, cursor))

    def run(self):
        while not self.stop.wait(1):
            try:
                self.dispatch()
            except (OSError, ValueError, sqlite3.Error):
                if self.stop.wait(5):
                    return

    def __enter__(self):
        self.thread = threading.Thread(target=self.run, name="activity-feed-fcm", daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.stop.set()
        self.thread.join(timeout=9)


def handle_registration(handler, *, verify=verify_mobile_key):
    handler.close_connection = True
    relay = getattr(handler.server, "mobile_feed_push", None)
    if relay is None or handler.path != PATH:
        return _respond(handler, 404, {"error": "not_found"})
    headers = handler.headers
    auth = headers.get_all("Authorization", [])
    if headers.get("Origin") is not None:
        return _respond(handler, 403, {"error": "forbidden"})
    if len(auth) != 1 or not re.fullmatch(r"Bearer [!-~]{1,153}", auth[0]):
        return _respond(handler, 401, {"error": "unauthorized"})
    lengths = headers.get_all("Content-Length", [])
    if (headers.get("Transfer-Encoding") is not None or len(lengths) != 1
            or not re.fullmatch(r"[1-9][0-9]{0,3}", lengths[0])
            or int(lengths[0]) > 1024 or headers.get_all("Content-Type", []) != ["application/json"]):
        return _respond(handler, 400, {"error": "invalid_request"})
    try:
        authorized = verify(auth[0])
    except (OSError, ValueError, RuntimeError, HTTPException):
        return _respond(handler, 503, {"error": "mobile_auth_unavailable"})
    if authorized is not True:
        return _respond(handler, 401, {"error": "unauthorized"})
    try:
        handler.connection.settimeout(5)
        raw = handler.rfile.read(int(lengths[0]))
        if len(raw) != int(lengths[0]):
            raise ValueError("short request")
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_pairs)
        if type(data) is not dict or set(data) != {"binding", "token"}:
            raise ValueError("invalid registration")
        relay.register(data["binding"], data["token"])
    except CanaryBindingDenied:
        return _respond(handler, 403, {"error": "forbidden"})
    except (ValueError, RecursionError):
        return _respond(handler, 400, {"error": "invalid_request"})
    except (OSError, sqlite3.Error, OverflowError):
        return _respond(handler, 503, {"error": "registration_unavailable"})
    return _respond(handler, 200, {"registered": True})
