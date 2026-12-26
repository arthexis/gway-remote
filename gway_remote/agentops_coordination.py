"""Authenticated quota relay. Synthetic dispatch is isolated to the canary.
Production initializes from validated membership with no dispatch history.
"""
from __future__ import annotations

from contextlib import closing, contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import secrets
import sqlite3
import stat
import subprocess
import time

from .agentops_wire import HEX, TOKEN, NODE, OPS, batch, entry, matches, require

MAX_HISTORY = 100000
QUOTA_BACKOFF = {'eligible': 60, 'denied': 300, 'unknown': 120}
CONFIG = Path("/etc/gway-mcp/agentops-coordination.json")
DATABASE = Path("/var/lib/gway-mcp-exec/agentops-coordination.sqlite3")
CANARY_CONFIG = CONFIG.with_name("agentops-coordination-canary.json")
CANARY_DATABASE = DATABASE.with_name("agentops-coordination-canary.sqlite3")


def now():
    return datetime.now(timezone.utc).isoformat()


def membership(epoch, members):
    require(matches(TOKEN, epoch) and type(members) is list
            and 1 <= len(members) <= 32 and len(set(members)) == len(members)
            and all(matches(NODE, node) for node in members))


class QuotaScopeDenied(ValueError):
    """No new grant; a stale request must not block other valid decisions."""


def validate_quota_scopes(scopes, members):
    require(type(scopes) is list and len(scopes) <= 16)
    seen = set()
    issues = set()
    for scope in scopes:
        require(type(scope) is dict and set(scope) == {
            "node", "issue_identity", "account_partition", "probe_identity", "expires_at"})
        require(scope["node"] == "gway-001" and scope["node"] in members and all(matches(HEX, scope[k]) for k in
                ("issue_identity", "account_partition", "probe_identity")))
        require(scope["issue_identity"] != scope["probe_identity"]
                and scope["probe_identity"] not in seen
                and scope["issue_identity"] not in issues
                and type(scope["expires_at"]) is str)
        stamp = datetime.fromisoformat(scope["expires_at"].replace("Z", "+00:00"))
        require(stamp.tzinfo is not None and stamp.utcoffset().total_seconds() == 0)
        seen.add(scope["probe_identity"])
        issues.add(scope["issue_identity"])
    return scopes


class Ledger:
    def __init__(self, path, *, epoch, members, external_enabled=False, quota_enabled=False, quota_scopes=None, dispatch_retired=False):
        membership(epoch,members)
        self.path = Path(path)
        self.epoch = epoch
        self.members = sorted(members)
        self.dispatch_retired = dispatch_retired is True
        self.external_enabled = external_enabled is True
        self.quota_enabled = quota_enabled is True
        self.quota_scopes = validate_quota_scopes(quota_scopes if quota_scopes is not None else [], members)

    def _check(self, *, exists=True):
        info = self.path.parent.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid()
                and not info.st_mode & 0o077)
        if exists:
            info = self.path.lstat()
            require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
                    and not info.st_mode & 0o077 and info.st_nlink == 1)

    def initialize(self, history):
        """Explicit, one-time seed. Never silently replace an old ledger."""
        require(type(history) is list and len(history) <= MAX_HISTORY
                and all(matches(HEX,x) for x in history) and len(set(history)) == len(history))
        self._check(exists=False)
        fd = os.open(self.path, os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,0o600)
        os.close(fd)
        db = sqlite3.connect(self.path, timeout=10)
        try:
            with db:
                db.execute("CREATE TABLE meta (epoch TEXT NOT NULL, members TEXT NOT NULL)")
                db.execute("""CREATE TABLE reservations (
                    identity TEXT PRIMARY KEY, repo TEXT, node TEXT, token TEXT,
                    state TEXT NOT NULL CHECK(state IN ('historical','reserved','released')),
                    created_at TEXT NOT NULL, released_at TEXT)""")
                db.execute("INSERT INTO meta VALUES (?,?)",(self.epoch,json.dumps(self.members)))
                db.executemany("INSERT INTO reservations(identity,state,created_at) VALUES (?,'historical',?)",
                               [(identity,now()) for identity in history])
        finally:
            db.close()

    def _verify_membership(self, db):
        require([tuple(r) for r in db.execute("SELECT epoch,members FROM meta")]
                == [(self.epoch,json.dumps(self.members))])

    @contextmanager
    def transaction(self):
        self._check()
        db = sqlite3.connect(self.path.resolve().as_uri()+"?mode=rw",uri=True,timeout=5)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            self._verify_membership(db)
            columns = {r[1] for r in db.execute("PRAGMA table_info(reservations)")}
            if "kind" not in columns:
                db.execute("ALTER TABLE reservations ADD COLUMN kind TEXT NOT NULL DEFAULT 'issue' CHECK(kind IN ('issue','external_repository'))")
            if "issue_key" not in columns:
                db.execute("ALTER TABLE reservations ADD COLUMN issue_key TEXT")
            # Legacy issue labels are correlation data only. The exact
            # invocation identity and external writer checks remain intact.
            db.execute("DROP INDEX IF EXISTS active_issue_key")
            db.execute("""CREATE TABLE IF NOT EXISTS quota_probes (
                identity TEXT PRIMARY KEY, account TEXT NOT NULL, node TEXT NOT NULL,
                token TEXT NOT NULL, state TEXT NOT NULL CHECK(state IN ('reserved','released')),
                outcome TEXT, released_at REAL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS quota_cooldowns (
                account TEXT PRIMARY KEY, not_before REAL NOT NULL)""")
            db.execute("CREATE UNIQUE INDEX IF NOT EXISTS active_quota_probe ON quota_probes(account) WHERE state='reserved'")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def _quota_busy(self, db):
        """A compatible relay update carries live account effects in place."""
        rows = db.execute("""SELECT identity,account,node,token,outcome,released_at
                             FROM quota_probes WHERE state='reserved'""")
        if not self.dispatch_retired:
            return rows.fetchone() is not None
        # No account is freed or reissued by a runtime switch. Validate the
        # native authority before relying on it across process replacement.
        accounts = set()
        for identity, account, node, token, outcome, released_at in rows:
            require(matches(HEX,identity) and matches(HEX,account) and matches(TOKEN,token)
                    and node in self.members and outcome is None and released_at is None
                    and account not in accounts)
            accounts.add(account)
        if accounts:
            index = db.execute("SELECT sql FROM sqlite_master WHERE type='index' AND name='active_quota_probe'").fetchone()
            require(index and index[0] == "CREATE UNIQUE INDEX active_quota_probe ON quota_probes(account) WHERE state='reserved'")
        return False

    def _inspect_gate(self, operation, token):
        """Observe one committed snapshot, including a freshly seeded ledger."""
        self._check()
        uri = self.path.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=5)) as db:
            db.execute("BEGIN")
            self._verify_membership(db)
            # initialize() predates the optional quota and gate structures.
            # A missing optional table is different from an unreadable one.
            tables = dict(db.execute("SELECT lower(name), type FROM sqlite_master "
                                     "WHERE type IN ('table','view')"))
            require(tables.get("reservations") == "table")
            busy = not self.dispatch_retired and db.execute(
                "SELECT 1 FROM reservations WHERE state='reserved' LIMIT 1").fetchone()
            if "quota_probes" in tables:
                require(tables["quota_probes"] == "table")
                busy = self._quota_busy(db) or busy
            gate = "coordination_transition_gate"
            frozen = False
            triggers = dict(db.execute("SELECT lower(name), lower(tbl_name) FROM sqlite_master "
                                       "WHERE type='trigger' AND lower(name) IN "
                                       "('reservations_transition_closed','quota_probes_transition_closed')"))
            if gate in tables or triggers:
                require(tables.get(gate) == "table" and "quota_probes" in tables)
                for table in ("reservations", "quota_probes"):
                    require(triggers.get(table + "_transition_closed") == table)
                owners = db.execute("SELECT singleton,token FROM coordination_transition_gate LIMIT 2").fetchall()
                require(not owners or owners == [(1, token)])
                frozen = bool(owners)
            if operation == "status":
                require(frozen and not busy)
            return {"frozen": frozen, "ready": not busy}

    def transition_gate(self, operation, token):
        require(matches(TOKEN,token))
        if operation in ("owner", "status"):
            return self._inspect_gate(operation, token)
        with self.transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS coordination_transition_gate (
                singleton INTEGER PRIMARY KEY CHECK(singleton=1), token TEXT NOT NULL)""")
            for table in ("reservations","quota_probes"):
                db.execute("CREATE TRIGGER IF NOT EXISTS "+table+"_transition_closed "
                           "BEFORE INSERT ON "+table+" WHEN EXISTS "
                           "(SELECT 1 FROM coordination_transition_gate) "
                           "BEGIN SELECT RAISE(ABORT,'coordination admission closed'); END")
            owner=db.execute("SELECT token FROM coordination_transition_gate").fetchone()
            require(owner is None or owner["token"]==token)
            active = self._quota_busy(db)
            if not self.dispatch_retired:
                active = active or bool(db.execute(
                    "SELECT 1 FROM reservations WHERE state='reserved' LIMIT 1").fetchone())
            if operation=="freeze":
                require(not active)
                db.execute("INSERT OR IGNORE INTO coordination_transition_gate VALUES (1,?)",(token,))
                return {"frozen":True,"ready":True}
            if operation=="thaw":
                if owner is not None:
                    require(not active)
                    db.execute("DELETE FROM coordination_transition_gate WHERE token=?",(token,))
                return {"frozen":False,"ready":not active}
            raise ValueError("invalid coordination transition operation")

    def resolve(self,node,row):
        require(node in self.members)
        entry(row)
        repo,identity,token = row["repo"],row["identity"],row["token"]
        kind = row.get("kind", "issue")
        issue_key = row.get("issue_key")
        require(not self.dispatch_retired or kind == "quota_probe" or row["state"] == "terminal")
        if kind == "quota_probe":
            return self.resolve_quota(node,row)
        with self.transaction() as db:
            # Migrate legacy ledgers in the same validated transaction. The
            # identity primary key and exact owner/token remain authoritative.
            db.execute("DROP INDEX IF EXISTS active_repo")
            old=db.execute("SELECT * FROM reservations WHERE identity=?",(identity,)).fetchone()
            same=bool(old and (old["repo"],old["node"],old["token"],old["kind"],old["issue_key"])==(repo,node,token,kind,issue_key))
            if row["state"]=="terminal":
                # Never release another owner or infer termination from age.
                require(same and old["state"] in ("reserved","released"))
                if old["state"]=="reserved":
                    db.execute("UPDATE reservations SET state='released',released_at=? WHERE identity=?",
                               (now(),identity))
                state="released"
            elif old:
                state="reserved" if same and old["state"]=="reserved" else "replayed"
            else:
                # Existing issue claims coexist; external writers are exclusive.
                require(kind == "issue" or self.external_enabled)
                require(db.execute("SELECT 1 FROM quota_probes WHERE identity=?", (identity,)).fetchone() is None)
                conflicting = db.execute(
                    """SELECT 1 FROM reservations WHERE repo=? AND state='reserved'
                       AND (?='external_repository' OR kind='external_repository') LIMIT 1""",
                    (repo,kind)).fetchone()
                if conflicting:
                    state="busy"
                else:
                    require(db.execute("SELECT count(*) FROM reservations").fetchone()[0]<MAX_HISTORY)
                    db.execute("""INSERT INTO reservations
                       (identity,repo,node,token,state,created_at,released_at,kind,issue_key)
                       VALUES (?,?,?,?,'reserved',?,NULL,?,?)""",
                       (identity,repo,node,token,now(),kind,issue_key))
                    state="reserved"
        return {**row,"state":state}

    def resolve_quota(self,node,row):
        """Separate account authority; never release an issue/repository claim."""
        require(node in self.members and row.get("kind")=="quota_probe")
        entry(row)
        account,ident,token=row["repo"],row["identity"],row["token"]
        with self.transaction() as db:
            old=db.execute("SELECT * FROM quota_probes WHERE identity=?",(ident,)).fetchone()
            same=bool(old and (old["account"],old["node"],old["token"])==(account,node,token))
            # Exact delegation also constrains general mode and retries.
            # Settlement remains possible after revocation or expiry.
            if row["state"] == "pending" and (not old or old["state"] == "reserved"):
                if (not self.quota_enabled or "issue_identity" in row
                        or any(scope["probe_identity"] == ident for scope in self.quota_scopes)):
                    allowed = False
                    for scope in self.quota_scopes:
                        if (scope["node"], scope["account_partition"], scope["probe_identity"]) != (node, account, ident):
                            continue
                        if datetime.now(timezone.utc) >= datetime.fromisoformat(scope["expires_at"].replace("Z", "+00:00")):
                            continue
                        if "issue_identity" in row:
                            # An explicit mismatch is never eligible for fallback.
                            allowed = row["issue_identity"] == scope["issue_identity"]
                        else:
                            # An older destination cannot attest local acceptance.
                            # Only its already-authorized, still-live invocation
                            # can support this exact one-shot probe. No grants
                            # are created, refreshed or issued by this lookup.
                            allowed = db.execute(
                                """SELECT 1 FROM reservations
                                   WHERE identity=? AND node=? AND kind='issue'
                                   AND state='reserved'""",
                                (scope["issue_identity"],node)).fetchone() is not None
                        break
                    if not allowed:
                        raise QuotaScopeDenied("quota_scope_not_authorized")
            if row.get("withdraw"):
                # The node atomically closed admission before any read. Fence an
                # in-flight duplicate using the existing account protocol.
                if old:
                    require(same and (old["state"] == "reserved" or old["outcome"] == "unknown"))
                    db.execute("UPDATE quota_probes SET state='released',outcome='unknown',released_at=? WHERE identity=? AND state='reserved'",
                               (time.time(),ident))
                else:
                    require(db.execute("SELECT count(*) FROM quota_probes").fetchone()[0]<MAX_HISTORY)
                    require(db.execute("SELECT 1 FROM reservations WHERE identity=?",(ident,)).fetchone() is None)
                    db.execute("INSERT INTO quota_probes VALUES (?,?,?,?,'released','unknown',?)",
                               (ident,account,node,token,time.time()))
                state="released"
            elif row["state"]=="terminal":
                require(same)
                outcome=row["outcome"]
                if old["state"]=="released":
                    require(old["outcome"]==outcome)
                else:
                    stamp=time.time()
                    db.execute("UPDATE quota_probes SET state='released',outcome=?,released_at=? WHERE identity=?",
                               (outcome,stamp,ident))
                    db.execute("""INSERT INTO quota_cooldowns(account,not_before) VALUES (?,?)
                        ON CONFLICT(account) DO UPDATE SET not_before=MAX(not_before,excluded.not_before)""",
                        (account,stamp+QUOTA_BACKOFF[outcome]))
                state="released"
            elif old:
                state="reserved" if same and old["state"]=="reserved" else "replayed"
            else:
                require(db.execute("SELECT 1 FROM reservations WHERE identity=?",(ident,)).fetchone() is None)
                cooldown=db.execute("SELECT not_before FROM quota_cooldowns WHERE account=?",(account,)).fetchone()
                if ((cooldown and time.time()<cooldown[0]) or
                        db.execute("SELECT 1 FROM quota_probes WHERE account=? AND state='reserved'",(account,)).fetchone()):
                    state="busy"
                else:
                    require(db.execute("SELECT count(*) FROM quota_probes").fetchone()[0]<MAX_HISTORY)
                    db.execute("INSERT INTO quota_probes VALUES (?,?,?,?,'reserved',NULL,NULL)",
                               (ident,account,node,token))
                    state="reserved"
        row = {k:v for k,v in row.items() if k not in ("issue_identity","withdraw")}
        return {**row,"state":state}

    def counts(self):
        with self.transaction() as db:
            return {r[0]:r[1] for r in db.execute("SELECT state,count(*) FROM reservations GROUP BY state")}


def exchange(transport,node,epoch,operation,decisions=None):
    require(matches(NODE,node) and matches(TOKEN,epoch) and operation in OPS)
    rid=secrets.token_hex(16)
    payload={"node":node,"epoch":epoch,"operation":operation,"request_id":rid}
    if operation=="agentops_coordination_apply":
        payload["decisions"]=batch(decisions,decision=True)
    result=transport.invoke(payload)
    require(type(result) is dict and set(result)=={"node","request_id","result"}
            and result["node"]==node and result["request_id"]==rid)
    data=result["result"]
    require(type(data) is dict and data.get("epoch")==epoch and data.get("node")==node)
    if operation=="agentops_coordination_snapshot":
        require(set(data)=={"epoch","node","intents"})
        return batch(data["intents"])
    if decisions == []:
        require(set(data) in ({"epoch","node","applied"},{"epoch","node","applied","dispatch_cut"})
                and type(data["applied"]) is int and data["applied"]==0)
        return data.get("dispatch_cut") is True
    require(set(data)=={"epoch","node","applied"} and data["applied"]==len(decisions))
    return data["applied"]


def tick(ledger,transport,*,canary=False):
    """One bounded internal poll; no retries of worker launches, no public RPC.
    A committed grant survives an uncertain response. Re-reading the identical
    pending intent returns exactly that grant; terminal proof is idempotent.
    """
    if not canary:
        # Never infer a remote cut from silence or an empty snapshot.
        # Only destinations with old evidence need the extra exchange.
        with ledger.transaction() as db:
            db.execute("DELETE FROM reservations WHERE state='historical'")
            remaining={r[0] for r in db.execute("SELECT DISTINCT node FROM reservations")}
    outcomes={}
    for node in ledger.members:
        try:
            rows=exchange(transport,node,ledger.epoch,"agentops_coordination_snapshot")
            results=[]
            denied=0
            unsupported=0
            for row in rows:
                # An older writer can still acknowledge parking with its
                # original token. Never issue or replay a dispatch grant.
                if not canary and row.get("kind") != "quota_probe" and row["state"] != "terminal":
                    unsupported+=1
                    continue
                try:
                    results.append(ledger.resolve(node,row))
                except QuotaScopeDenied:
                    # Preserve the pending intent; do not fabricate a grant.
                    denied+=1
            if results:
                exchange(transport,node,ledger.epoch,"agentops_coordination_apply",results)
            if not canary and node in remaining and exchange(
                    transport,node,ledger.epoch,"agentops_coordination_apply",[]):
                with ledger.transaction() as db:
                    db.execute("DELETE FROM reservations WHERE node=?",(node,))
            outcomes[node]={"state":"unavailable" if denied or unsupported else "ok","intents":len(rows)}
            if unsupported:
                outcomes[node]["unsupported"]=unsupported
            if denied:
                outcomes[node]["quota_denied"]=denied
        except (OSError,ValueError,RuntimeError,KeyError,TypeError,sqlite3.Error,subprocess.SubprocessError):
            outcomes[node]={"state":"unavailable"}
    return outcomes


def load_config(path=CONFIG):
    info=Path(path).lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid==0 and not info.st_mode&0o022
            and info.st_nlink==1 and info.st_size<=4096)
    def unique(pairs):
        result={}
        for key,value in pairs:
            require(key not in result)
            result[key]=value
        return result
    data=json.loads(Path(path).read_text(),object_pairs_hook=unique)
    require(type(data) is dict and {"schema","epoch","members"} <= set(data) <= {"schema","epoch","members","external_repository_leases","quota_probe_coordination","quota_probe_scopes"} and data["schema"]==1
            and type(data.get("external_repository_leases", False)) is bool
            and type(data.get("quota_probe_coordination", False)) is bool)
    membership(data["epoch"],data["members"])
    validate_quota_scopes(data.get("quota_probe_scopes", []), data["members"])
    return data


def main():
    # Private operator/systemd one-shot entrypoint. No server/listener.
    import argparse
    parser=argparse.ArgumentParser(description="Private Watchtower coordination tick")
    action=parser.add_mutually_exclusive_group()
    action.add_argument("--initialize",action="store_true")
    action.add_argument("--counts",action="store_true")
    parser.add_argument("--canary",action="store_true")
    args=parser.parse_args()
    cfg=load_config(CANARY_CONFIG if args.canary else CONFIG)
    require(not args.canary or not cfg.get("quota_probe_scopes"))
    ledger=Ledger(CANARY_DATABASE if args.canary else DATABASE,
                  epoch=cfg["epoch"],members=cfg["members"],dispatch_retired=not args.canary,
                  external_enabled=cfg.get("external_repository_leases", False),
                  quota_enabled=cfg.get("quota_probe_coordination", False),
                  quota_scopes=cfg.get("quota_probe_scopes", []))
    if args.counts:
        print(json.dumps(ledger.counts(),sort_keys=True))
        return 0
    if args.initialize:
        ledger.initialize([])
        print(json.dumps({"initialized":True,"history_count":0,"canary":args.canary}))
        return 0
    from .watchtower_exec_service import load_service
    service=load_service()
    result=tick(ledger,service.relay.transport,canary=args.canary)
    if not args.canary:
        from .agentops_producer_receipts import poll_configured
        receipts=poll_configured(service,ledger.epoch,ledger.members)
        if receipts is not None:
            result["producer_receipts"]=receipts
    print(json.dumps(result,sort_keys=True))
    return 0


if __name__=="__main__":
    raise SystemExit(main())
