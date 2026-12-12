"""Scoped mail admission and durable, content-free receipts."""
import re
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass

ID = re.compile(r"[0-9a-f]{32}")
FIELDS = {"schema", "request_id", "purpose", "recipient", "subject", "body", "expires_at"}


@dataclass(frozen=True)
class MailPolicy:
    sender: str
    recipients: frozenset
    purposes: frozenset
    hourly_limit: int = 20


class MailDenied(ValueError):
    pass


class MailService:
    def __init__(self, database, policies, send, clock=time.time):
        self.database = database
        self.policies = dict(policies)
        self.send = send
        self.clock = clock
        with closing(self.connect()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS mail_receipt (
                principal TEXT NOT NULL, request_id TEXT NOT NULL,
                state TEXT NOT NULL, created INTEGER NOT NULL,
                PRIMARY KEY(principal, request_id))""")

    def connect(self):
        db = sqlite3.connect(self.database, timeout=5)
        db.execute("PRAGMA synchronous=FULL")
        return db

    def receipt(self, principal, request_id):
        if principal not in self.policies or not isinstance(request_id, str) or not ID.fullmatch(request_id):
            raise MailDenied("Mail request denied")
        with closing(self.connect()) as db:
            row = db.execute("SELECT state FROM mail_receipt WHERE principal=? AND request_id=?",
                             (principal, request_id)).fetchone()
        return {"request_id": request_id, "state": row[0] if row else "not_found"}

    def submit(self, principal, payload):
        policy = self.policies.get(principal)
        if policy is None or type(payload) is not dict or set(payload) != FIELDS:
            raise MailDenied("Mail request denied")
        if type(payload["schema"]) is not int or payload["schema"] != 1:
            raise MailDenied("Unsupported mail schema")
        rid = payload["request_id"]
        purpose, to, subject, body = (payload[k] for k in ("purpose", "recipient", "subject", "body"))
        now = int(self.clock())
        expiry = payload["expires_at"]
        if (not isinstance(rid, str) or not ID.fullmatch(rid)
                or any(type(v) is not str for v in (purpose, to, subject, body))
                or purpose not in policy.purposes or to not in policy.recipients
                or not 0 < len(subject) <= 200 or any(c in subject for c in "\r\n")
                or not 0 < len(body.encode("utf-8")) <= 65536
                or type(expiry) is not int or not now < expiry <= now + 1800):
            raise MailDenied("Mail request denied")
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT state FROM mail_receipt WHERE principal=? AND request_id=?",
                             (principal, rid)).fetchone()
            if row:
                return {"request_id": rid, "state": row[0]}
            count = db.execute("SELECT count(*) FROM mail_receipt WHERE principal=? AND created>?",
                               (principal, now - 3600)).fetchone()[0]
            if count >= policy.hourly_limit:
                raise MailDenied("Mail quota exhausted")
            db.execute("INSERT INTO mail_receipt VALUES(?,?,?,?)", (principal, rid, "attempting", now))
        state = "uncertain"
        try:
            if self.clock() < expiry and self.send(policy.sender, to, subject, body):
                state = "accepted"
        except Exception:
            pass
        with closing(self.connect()) as db, db:
            db.execute("UPDATE mail_receipt SET state=? WHERE principal=? AND request_id=?",
                       (state, principal, rid))
        return {"request_id": rid, "state": state}
