"""Private, owner-scoped disk objects with a transactional SQLite receipt.

No arbitrary paths, public URLs or bearer credentials. A pending object is
never downloadable. Chunk writes are serialized and recover from a crash
between file fsync and the SQLite commit by truncating uncommitted bytes.
"""
import base64
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import re
import secrets
import sqlite3
import stat
import struct
import time

MAX_IMAGE = 16 * 1024 * 1024
CHUNK = 64 * 1024
DEFAULT_QUOTA = 1024 * 1024 * 1024
DEFAULT_TTL = 86400
PNG = b"\x89PNG\r\n\x1a\n"
ID = re.compile(r"[0-9a-f]{32}\Z")
SHA = re.compile(r"[0-9a-f]{64}\Z")
OWNER = re.compile(r"[0-9a-f]{24}\Z")


def valid_id(value):
    if type(value) is not str or not ID.fullmatch(value):
        raise ValueError("invalid_artifact_id")
    return value


def valid_owner(value):
    if type(value) is not str or not OWNER.fullmatch(value):
        raise PermissionError("owner_required")
    return value


def manifest(value):
    if type(value) is not dict or set(value) != {"size", "sha256", "width", "height"}:
        raise ValueError("invalid_manifest")
    if type(value["size"]) is not int or not 45 <= value["size"] <= MAX_IMAGE:
        raise ValueError("invalid_size")
    if type(value["sha256"]) is not str or not SHA.fullmatch(value["sha256"]):
        raise ValueError("invalid_hash")
    if any(type(value[k]) is not int or not 1 <= value[k] <= 8192 for k in ("width", "height")):
        raise ValueError("invalid_dimensions")
    if value["width"] * value["height"] > 32_000_000:
        raise ValueError("invalid_dimensions")
    return value


def png_manifest(data):
    if (len(data) < 45 or data[:8] != PNG or data[8:16] != b"\x00\x00\x00\x0dIHDR"
            or data[-12:] != b"\x00\x00\x00\x00IEND\xaeB\x60\x82"):
        raise ValueError("invalid_png")
    width, height = struct.unpack(">II", data[16:24])
    return manifest({"size": len(data), "sha256": hashlib.sha256(data).hexdigest(),
                     "width": width, "height": height})


class ArtifactStore:
    def __init__(self, root, *, quota=DEFAULT_QUOTA, ttl=DEFAULT_TTL, clock=time.time, init_timeout=3):
        self.root = Path(root)
        self.quota, self.ttl, self.clock = quota, ttl, clock
        if not self.root.is_absolute() or self.root.resolve() != self.root:
            raise PermissionError("unsafe_store")
        self.root.mkdir(mode=0o700, parents=False, exist_ok=True)
        self._check_dir(self.root)
        self.objects = self.root / "objects"
        self.objects.mkdir(mode=0o700, exist_ok=True)
        self._check_dir(self.objects)
        self.db = self.root / "artifacts.sqlite"
        fd = os.open(self.db, os.O_CREAT | os.O_NOFOLLOW | os.O_RDWR, 0o600)
        try:
            self._check_file(os.fstat(fd))
        finally:
            os.close(fd)
        with self._tx(timeout=init_timeout) as con:
            con.execute("""CREATE TABLE IF NOT EXISTS objects (
                id TEXT PRIMARY KEY, owner TEXT NOT NULL, request_id TEXT NOT NULL,
                created INTEGER NOT NULL, expires INTEGER NOT NULL,
                state TEXT NOT NULL, size INTEGER, sha256 TEXT, width INTEGER,
                height INTEGER, received INTEGER NOT NULL DEFAULT 0,
                UNIQUE(owner, request_id))""")
            con.execute("CREATE INDEX IF NOT EXISTS owner_created ON objects(owner,created,id)")

    @staticmethod
    def _check_dir(path):
        info = path.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise PermissionError("unsafe_store")

    @staticmethod
    def _check_file(info):
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_mode & 0o077 or info.st_nlink != 1):
            raise PermissionError("unsafe_object")

    @contextmanager
    def _tx(self, *, timeout=3):
        self._check_dir(self.root)
        self._check_dir(self.objects)
        self._check_file(self.db.lstat())
        con = sqlite3.connect(self.db, timeout=timeout)
        con.row_factory = sqlite3.Row
        try:
            con.execute("PRAGMA synchronous=FULL")
            con.execute("BEGIN IMMEDIATE")
            yield con
            con.commit()
        except BaseException:
            con.rollback()
            raise
        finally:
            con.close()

    def _path(self, aid):
        return self.objects / (valid_id(aid) + ".png")

    def _open(self, aid, flags):
        fd = os.open(self._path(aid), flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            self._check_file(os.fstat(fd))
            return fd
        except BaseException:
            os.close(fd)
            raise

    def _purge(self, con, now):
        for row in con.execute("SELECT id FROM objects WHERE expires<=?", (now,)):
            self._path(row["id"]).unlink(missing_ok=True)
        con.execute("DELETE FROM objects WHERE expires<=?", (now,))

    def purge(self):
        """Bounded idle cleanup for the already-running central gateway."""
        with self._tx(timeout=0.05) as con:
            rows = list(con.execute("SELECT id FROM objects WHERE expires<=? LIMIT 64",
                                    (int(self.clock()),)))
            for row in rows:
                self._path(row["id"]).unlink(missing_ok=True)
                con.execute("DELETE FROM objects WHERE id=?", (row["id"],))
            return len(rows)

    @staticmethod
    def _public(row):
        return {"artifact_id": row["id"], "node": "gway-001", "mime_type": "image/png",
                "created_at": row["created"], "expires_at": row["expires"],
                "status": row["state"], "size": row["size"], "sha256": row["sha256"],
                "width": row["width"], "height": row["height"], "received": row["received"]}

    def _get(self, con, owner, aid, *, allow_deleted=False):
        row = con.execute("SELECT * FROM objects WHERE id=? AND owner=? AND expires>?",
                          (valid_id(aid), valid_owner(owner), int(self.clock()))).fetchone()
        if row is None or (row["state"] == "deleted" and not allow_deleted):
            raise LookupError("not_found")
        return row

    def reserve(self, owner, request_id, *, artifact_id=None):
        valid_owner(owner)
        valid_id(request_id)
        if artifact_id is not None:
            valid_id(artifact_id)
        with self._tx() as con:
            now = int(self.clock())
            self._purge(con, now)
            existing = con.execute("SELECT * FROM objects WHERE owner=? AND request_id=?",
                                   (owner, request_id)).fetchone()
            if existing:
                if artifact_id is not None and artifact_id != existing["id"]:
                    raise ValueError("request_conflict")
                return self._public(existing), False
            used, count = con.execute("""SELECT COALESCE(SUM(CASE WHEN state='deleted' THEN 0
                ELSE COALESCE(size,?) END),0),COUNT(*) FROM objects""", (MAX_IMAGE,)).fetchone()
            owner_count = con.execute("SELECT COUNT(*) FROM objects WHERE owner=?", (owner,)).fetchone()[0]
            if used + MAX_IMAGE > self.quota or count >= 4096 or owner_count >= 128:
                raise RuntimeError("artifact_quota")
            aid = artifact_id or secrets.token_hex(16)
            con.execute("INSERT INTO objects(id,owner,request_id,created,expires,state) VALUES(?,?,?,?,?,?)",
                        (aid, owner, request_id, now, now + self.ttl, "pending"))
            return self._public(self._get(con, owner, aid)), True

    def info(self, owner, aid):
        with self._tx() as con:
            self._purge(con, int(self.clock()))
            return self._public(self._get(con, owner, aid))

    def set_manifest(self, owner, aid, value):
        value = manifest(value)
        with self._tx() as con:
            row = self._get(con, owner, aid)
            if row["size"] is not None:
                if any(row[k] != v for k, v in value.items()):
                    raise ValueError("manifest_conflict")
            elif row["state"] == "pending":
                con.execute("UPDATE objects SET size=?,sha256=?,width=?,height=? WHERE id=?",
                            (value["size"], value["sha256"], value["width"], value["height"], aid))
            else:
                raise ValueError("invalid_state")
            return self._public(self._get(con, owner, aid))

    def put(self, owner, aid, data):
        """Publish one locally captured object using a single bounded write."""
        value = png_manifest(data)
        with self._tx() as con:
            row = self._get(con, owner, aid)
            if row["state"] != "pending" or row["size"] is not None or row["received"]:
                raise ValueError("invalid_state")
            with os.fdopen(self._open(aid, os.O_CREAT | os.O_RDWR), "r+b") as stream:
                stream.truncate(0)
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            con.execute("UPDATE objects SET size=?,sha256=?,width=?,height=?,received=?,state='available' WHERE id=?",
                        (value["size"], value["sha256"], value["width"], value["height"], value["size"], aid))
            return self._public(self._get(con, owner, aid))

    def append(self, owner, aid, offset, data):
        if type(offset) is not int or offset < 0 or type(data) is not bytes or not 0 < len(data) <= CHUNK:
            raise ValueError("invalid_chunk")
        with self._tx() as con:
            row = self._get(con, owner, aid)
            if row["state"] != "pending" or row["size"] is None or offset != row["received"] or offset + len(data) > row["size"]:
                raise ValueError("chunk_conflict")
            fd = self._open(aid, os.O_CREAT | os.O_RDWR)
            with os.fdopen(fd, "r+b") as stream:
                if os.fstat(stream.fileno()).st_size < offset:
                    raise RuntimeError("object_incomplete")
                stream.truncate(offset)
                stream.seek(offset)
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
                end = offset + len(data)
                if end == row["size"]:
                    stream.seek(0)
                    whole = stream.read(MAX_IMAGE + 1)
                    if png_manifest(whole) != {k: row[k] for k in ("size", "sha256", "width", "height")}:
                        raise ValueError("integrity_mismatch")
                con.execute("UPDATE objects SET received=?,state=? WHERE id=?",
                            (end, "available" if end == row["size"] else "pending", aid))
            return self._public(self._get(con, owner, aid))

    def download(self, owner, aid, offset=0):
        if type(offset) is not int or offset < 0:
            raise ValueError("invalid_offset")
        with self._tx() as con:
            row = self._get(con, owner, aid)
            if row["state"] != "available" or offset > row["size"]:
                raise LookupError("not_found")
            with os.fdopen(self._open(aid, os.O_RDONLY), "rb") as stream:
                if os.fstat(stream.fileno()).st_size != row["size"]:
                    raise RuntimeError("object_incomplete")
                stream.seek(offset)
                data = stream.read(CHUNK)
            end = offset + len(data)
            return {**self._public(row), "offset": offset, "data": base64.b64encode(data).decode("ascii"),
                    "next_offset": end if end < row["size"] else None}

    def whole(self, owner, aid):
        with self._tx() as con:
            row = self._get(con, owner, aid)
            if row["state"] != "available":
                raise LookupError("not_found")
            with os.fdopen(self._open(aid, os.O_RDONLY), "rb") as stream:
                data = stream.read(MAX_IMAGE + 1)
            if png_manifest(data) != {k: row[k] for k in ("size", "sha256", "width", "height")}:
                raise ValueError("integrity_mismatch")
            return data

    def list(self, owner, limit=20):
        valid_owner(owner)
        if type(limit) is not int or not 1 <= limit <= 50:
            raise ValueError("invalid_limit")
        with self._tx() as con:
            now = int(self.clock())
            self._purge(con, now)
            rows = con.execute("SELECT * FROM objects WHERE owner=? AND state!='deleted' AND expires>? ORDER BY created DESC,id DESC LIMIT ?",
                               (owner, now, limit))
            return [self._public(row) for row in rows]

    def delete(self, owner, aid):
        with self._tx() as con:
            row = self._get(con, owner, aid, allow_deleted=True)
            self._path(aid).unlink(missing_ok=True)
            con.execute("UPDATE objects SET state='deleted',received=0 WHERE id=?", (aid,))
            return {"artifact_id": row["id"], "status": "deleted"}
