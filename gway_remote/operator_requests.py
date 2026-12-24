"""Operator request ledger, isolated from the globally readable activity feed.

No execution, HTTP authentication, or credentials are implemented here.
The trusted adapter supplies authenticated producer/responder principals after
checking the corresponding live grants; never trust principals in client JSON.
"""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import re
import sqlite3

from .activity_feed import ActivityFeedStore, EventConflict, FeedCapacityError, _canonical, _text, _token, _utc
from .activity_feed_quota import provision_database, configure, admit

MAX_ROWS = 4096
MAX_TTL = timedelta(days=7)
DB_BYTES = 64 * 1024 * 1024
WAL_BYTES = 8 * 1024 * 1024
APPLICATION_ID = 0x47575251
_ID = re.compile(r"[a-f0-9]{32}\Z")
_PRINCIPAL = re.compile(r"[a-f0-9]{24}\Z")
_CHOICE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")


class RequestClosed(EventConflict):
    """The request is no longer pending."""


def _identifier(value, pattern):
    if type(value) is not str or not pattern.fullmatch(value):
        raise ValueError("invalid identifier")
    return value


def _principal(value):
    return _identifier(value, _PRINCIPAL)


def _stamp(value):
    return _utc(value.isoformat())


def validate_request(value):
    required = {"id", "task_id", "title", "question", "choices", "multiple", "allow_text", "expires_at"}
    if type(value) is not dict or set(value) != required:
        raise ValueError("invalid request fields")
    if type(value["multiple"]) is not bool or type(value["allow_text"]) is not bool:
        raise ValueError("invalid selection flags")
    choices = value["choices"]
    if type(choices) is not list or len(choices) > 8 or not (choices or value["allow_text"]):
        raise ValueError("request requires choices or text")
    if value["multiple"] and len(choices) < 2:
        raise ValueError("multiple selection requires two choices")
    normalized = []
    seen = set()
    for choice in choices:
        if type(choice) is not dict or set(choice) != {"id", "label"}:
            raise ValueError("invalid choice")
        key = _identifier(choice["id"], _CHOICE)
        if key in seen:
            raise ValueError("duplicate choice")
        seen.add(key)
        normalized.append({"id": key, "label": _text(choice["label"], 160)})
    result = {"id": _identifier(value["id"], _ID), "task_id": _token(value["task_id"]),
              "title": _text(value["title"], 160), "question": _text(value["question"], 2048),
              "choices": normalized, "multiple": value["multiple"], "allow_text": value["allow_text"],
              "expires_at": _utc(value["expires_at"])}
    _canonical(result)
    return result


def validate_answer(value, request):
    if type(value) is not dict or set(value) != {"id", "selected", "text"}:
        raise ValueError("invalid answer fields")
    selected = value["selected"]
    if type(selected) is not list or len(selected) > len(request["choices"]):
        raise ValueError("invalid selections")
    allowed = [choice["id"] for choice in request["choices"]]
    for key in selected:
        _identifier(key, _CHOICE)
        if key not in allowed:
            raise ValueError("unknown choice")
    if len(set(selected)) != len(selected) or (len(selected) > 1 and not request["multiple"]):
        raise ValueError("invalid choice cardinality")
    text = value["text"]
    if text is not None:
        if not request["allow_text"]:
            raise ValueError("text response not allowed")
        text = _text(text, 2048)
    if not selected and text is None:
        raise ValueError("empty answer")
    result = {"id": _identifier(value["id"], _ID),
              "selected": [key for key in allowed if key in selected], "text": text}
    _canonical(result)
    return result


class OperatorRequestStore:
    def __init__(self, path, *, clock=None, max_rows=MAX_ROWS):
        if type(max_rows) is not int or not 1 <= max_rows <= MAX_ROWS:
            raise ValueError("invalid request capacity")
        self.path = provision_database(path)
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.max_rows = max_rows
        with closing(self._connect()) as db:
            if db.execute("PRAGMA journal_mode=WAL").fetchone()[0] != "wal":
                raise RuntimeError("request ledger requires WAL")
            with ActivityFeedStore._write(db):
                version = db.execute("PRAGMA user_version").fetchone()[0]
                app_id = db.execute("PRAGMA application_id").fetchone()[0]
                if (version == 1 and app_id != APPLICATION_ID) or (version == 0 and app_id != 0):
                    raise RuntimeError("not an operator request ledger")
                if version not in (0, 1):
                    raise RuntimeError("unsupported request ledger schema")
                if not version:
                    db.execute("""CREATE TABLE requests (
                        seq INTEGER PRIMARY KEY AUTOINCREMENT,
                        id TEXT NOT NULL UNIQUE, producer TEXT NOT NULL,
                        responder TEXT NOT NULL, payload TEXT NOT NULL,
                        created_at TEXT NOT NULL, expires_at TEXT NOT NULL,
                        state TEXT NOT NULL CHECK(state IN ('pending','answered','cancelled','expired')),
                        resolved_at TEXT, answer TEXT,
                        CHECK(producer != responder))""")
                    db.execute("CREATE INDEX requests_responder ON requests(responder,seq)")
                    db.execute("CREATE INDEX requests_expiry ON requests(state,expires_at)")
                    db.execute("CREATE TABLE request_clock (slot INTEGER PRIMARY KEY CHECK(slot=1), stamp TEXT NOT NULL)")
                    db.execute(f"PRAGMA application_id={APPLICATION_ID}")
                    db.execute("PRAGMA user_version=1")

    def _connect(self):
        db = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            configure(db, DB_BYTES, WAL_BYTES)
            db.execute("PRAGMA synchronous=FULL")
        except BaseException:
            db.close()
            raise
        return db

    def _now(self):
        value = self.clock()
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("clock must be timezone-aware")
        return value.astimezone(timezone.utc)

    def _clock_stamp(self, db):
        # A durable high-water mark prevents observed expiry from reversing
        # when NTP or an operator moves the wall clock backwards. All callers
        # hold a write transaction; no separate background timer is needed.
        now = _stamp(self._now())
        row = db.execute("SELECT stamp FROM request_clock WHERE slot=1").fetchone()
        if row is not None and row[0] >= now:
            return row[0]
        admit(self.path, WAL_BYTES)
        db.execute("INSERT INTO request_clock VALUES(1,?) ON CONFLICT(slot) DO UPDATE SET stamp=excluded.stamp", (now,))
        return now

    @staticmethod
    def _record(row, now):
        # Logical expiry needs no background worker or write on read.
        state = row["state"]
        resolved = row["resolved_at"]
        if state == "pending" and row["expires_at"] <= now:
            state, resolved = "expired", row["expires_at"]
        return {"seq": row["seq"], "request": json.loads(row["payload"]),
                "state": state, "created_at": row["created_at"], "resolved_at": resolved,
                "answer": json.loads(row["answer"]) if row["answer"] else None}

    @staticmethod
    def _row(db, identity, actor, role):
        identity = _identifier(identity, _ID)
        actor = _principal(actor)
        if role not in ("producer", "responder"):
            raise ValueError("invalid role")
        # Same not-found result for absent and other-principal requests.
        row = db.execute("SELECT * FROM requests WHERE id=? AND " + role + "=?", (identity, actor)).fetchone()
        if row is None:
            raise KeyError("request not found")
        return row

    def create(self, value, *, producer, responder):
        producer, responder = _principal(producer), _principal(responder)
        if producer == responder:
            raise PermissionError("producer cannot answer its own request")
        request = validate_request(value)
        payload = _canonical(request)
        with closing(self._connect()) as db, ActivityFeedStore._write(db):
            stamp = self._clock_stamp(db)
            now = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
            old = db.execute("SELECT * FROM requests WHERE id=?", (request["id"],)).fetchone()
            if old:
                if old["producer"] != producer or old["responder"] != responder or old["payload"] != payload:
                    raise EventConflict("request identity already exists")
                return self._record(old, stamp), False
            if not stamp < request["expires_at"] <= _stamp(now + MAX_TTL):
                raise ValueError("expiry outside allowed horizon")
            if db.execute("SELECT COUNT(*) FROM requests").fetchone()[0] >= self.max_rows:
                raise FeedCapacityError("operator request capacity reached")
            admit(self.path, WAL_BYTES)
            db.execute("""INSERT INTO requests(id,producer,responder,payload,created_at,expires_at,state)
                       VALUES(?,?,?,?,?,?,'pending')""",
                       (request["id"], producer, responder, payload, stamp, request["expires_at"]))
            return self._record(self._row(db, request["id"], producer, "producer"), stamp), True

    def get(self, identity, *, actor, role):
        with closing(self._connect()) as db, ActivityFeedStore._write(db):
            row = self._row(db, identity, actor, role)
            return self._record(row, self._clock_stamp(db))

    def list_pending(self, *, responder, after=0, limit=20, producer=None):
        responder = _principal(responder)
        if producer is not None:
            producer = _principal(producer)
        if type(after) is not int or not 0 <= after <= 2**63 - 1:
            raise ValueError("invalid cursor")
        if type(limit) is not int or not 1 <= limit <= 20:
            raise ValueError("invalid limit")
        with closing(self._connect()) as db, ActivityFeedStore._write(db):
            now = self._clock_stamp(db)
            rows = db.execute("""SELECT * FROM requests WHERE responder=? AND seq>?
                              AND state='pending' AND expires_at>? AND (? IS NULL OR producer=?) ORDER BY seq LIMIT ?""",
                              (responder, after, now, producer, producer, limit + 1)).fetchall()
            items = [self._record(row, now) for row in rows[:limit]]
            return {"items": items, "next_cursor": items[-1]["seq"] if items else after,
                    "has_more": len(rows) > limit}

    def answer(self, identity, value, *, responder, producer=None):
        with closing(self._connect()) as db, ActivityFeedStore._write(db):
            row = self._row(db, identity, responder, "responder")
            if producer is not None and row["producer"] != _principal(producer):
                raise KeyError("request not found")
            now = self._clock_stamp(db)
            current = self._record(row, now)
            if current["state"] == "expired":
                # Preserve the observed clock floor even on a rejected late action.
                db.commit()
                raise RequestClosed("request is closed")
            answer = validate_answer(value, current["request"])
            payload = _canonical(answer)
            if current["state"] == "answered" and row["answer"] == payload:
                return current, False
            if current["state"] != "pending":
                raise RequestClosed("request is closed")
            admit(self.path, WAL_BYTES)
            db.execute("UPDATE requests SET state='answered',answer=?,resolved_at=? WHERE id=?",
                       (payload, now, identity))
            return self._record(self._row(db, identity, responder, "responder"), now), True

    def cancel(self, identity, *, producer):
        with closing(self._connect()) as db, ActivityFeedStore._write(db):
            row = self._row(db, identity, producer, "producer")
            now = self._clock_stamp(db)
            current = self._record(row, now)
            if current["state"] == "expired":
                # Preserve the observed clock floor even on a rejected late action.
                db.commit()
                raise RequestClosed("request is closed")
            if current["state"] == "cancelled":
                return current, False
            if current["state"] != "pending":
                raise RequestClosed("request is closed")
            admit(self.path, WAL_BYTES)
            db.execute("UPDATE requests SET state='cancelled',resolved_at=? WHERE id=?", (now, identity))
            return self._record(self._row(db, identity, producer, "producer"), now), True
