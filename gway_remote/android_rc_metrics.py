"""Owner-side bounded Android delivery telemetry; never grants authority."""
from contextlib import contextmanager, nullcontext
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import re
import sqlite3
import time

# Only exact immutable Git objects or comparisons. Never cache current main,
# environment pins, releases, dispatch listings, run state or protection rules.
_SHA = r"[0-9a-f]{40}"
_IMMUTABLE = re.compile(
    rf"(?:git/(?:commits|trees)/{_SHA}|compare/{_SHA}\.\.\.{_SHA}|contents/[^?]+\?ref={_SHA})\Z")
STAGES = frozenset({
    "advance", "wait", "build", "sign", "sign_authorization", "premerge_ci",
    "build_reconcile", "sign_reconcile", "review_ready", "promotion_preflight",
    "promotion_draft", "promotion_verify_draft", "promotion_publish",
    "promotion_verify_published",
})
MAX_EVENTS = 128


class PipelineGate:
    """Process-scoped immutable object cache, fresh mutable reads, bounded metrics.

    CI proof is reused only within a reconciliation tick, never across polling
    or in the independent publication workflow.
    """
    def __init__(self, gate, ledger, candidate, *, clock=time.monotonic):
        self._gate = gate
        self.ledger = ledger
        self.candidate = candidate
        self.clock = clock
        self.objects = {}
        self.proofs = {}
        self.calls = 0
        self.hits = 0
        ledger.db.execute("""CREATE TABLE IF NOT EXISTS pipeline_timing (
            candidate_id TEXT NOT NULL REFERENCES candidate(id),
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            stage TEXT NOT NULL, started_utc TEXT NOT NULL,
            elapsed_ms INTEGER NOT NULL, gate_calls INTEGER NOT NULL,
            cache_hits INTEGER NOT NULL, result TEXT NOT NULL)""")

    def __getattr__(self, name):
        return getattr(self._gate, name)

    def api(self, path, *args, **kwargs):
        immutable = not args and not kwargs and _IMMUTABLE.fullmatch(path)
        if immutable and path in self.objects:
            self.hits += 1
            return deepcopy(self.objects[path])
        self.calls += 1
        result = self._gate.api(path, *args, **kwargs)
        if immutable and len(self.objects) < 128:
            self.objects[path] = deepcopy(result)
        return result

    def api_many(self, *paths):
        """Independent read-only GETs, at most four concurrent requests.
        Cache and telemetry are updated on the calling thread, not workers.
        """
        if not 1 <= len(paths) <= 8 or len(set(paths)) != len(paths):
            raise ValueError("invalid_parallel_read_batch")
        results, missing = {}, []
        for path in paths:
            if not isinstance(path,str) or not re.fullmatch(r"[A-Za-z0-9_./?=&%+:-]+",path) or path.startswith("/") or ".." in path.split("/"):
                raise ValueError("invalid_parallel_read_path")
            if _IMMUTABLE.fullmatch(path) and path in self.objects:
                self.hits += 1
                results[path]=deepcopy(self.objects[path])
            else:
                missing.append(path)
        self.calls += len(missing)
        if missing:
            with ThreadPoolExecutor(max_workers=min(4,len(missing))) as pool:
                values=list(pool.map(self._gate.api,missing))
            for path,value in zip(missing,values):
                results[path]=value
                if _IMMUTABLE.fullmatch(path) and len(self.objects)<128:
                    self.objects[path]=deepcopy(value)
        return tuple(results[path] for path in paths)

    def gh(self, *args, **kwargs):
        self.calls += 1
        return self._gate.gh(*args, **kwargs)

    def create_run(self, *args, **kwargs):
        self.calls += 1
        return self._gate.create_run(*args, **kwargs)

    def pages(self, *args, **kwargs):
        self.calls += 1
        return self._gate.pages(*args, **kwargs)

    def download(self, *args, **kwargs):
        self.calls += 1
        return self._gate.download(*args, **kwargs)

    def wait_run(self, *args, **kwargs):
        self.calls += 1
        return self._gate.wait_run(*args, **kwargs)

    def await_dispatch_visibility(self, *args, **kwargs):
        self.calls += 1
        return self._gate.await_dispatch_visibility(*args, **kwargs)

    def new_tick(self):
        self.proofs.clear()

    def premerge(self, candidate, load):
        key = candidate.candidate_id
        if key in self.proofs:
            self.hits += 1
            return deepcopy(self.proofs[key])
        with self.measure("premerge_ci"):
            proof = load(self, candidate)
        if len(self.proofs) < 16:
            self.proofs[key] = deepcopy(proof)
        return proof

    @contextmanager
    def measure(self, stage):
        if stage not in STAGES:
            raise ValueError("invalid_pipeline_stage")
        start, calls, hits = self.clock(), self.calls, self.hits
        stamp = datetime.now(timezone.utc).isoformat()
        result = "ok"
        try:
            yield
        except BaseException:
            result = "error"
            raise
        finally:
            row = (stage, stamp, max(0, round((self.clock()-start)*1000)),
                   self.calls-calls, self.hits-hits, result)
            # Metrics must never turn an already committed mutation into a retry.
            try:
                self.ledger.db.execute(
                    "INSERT INTO pipeline_timing(candidate_id,stage,started_utc,elapsed_ms,gate_calls,cache_hits,result) VALUES (?,?,?,?,?,?,?)",
                    (self.candidate.candidate_id,*row))
                self.ledger.db.execute(
                    "DELETE FROM pipeline_timing WHERE candidate_id=? AND seq NOT IN "
                    "(SELECT seq FROM pipeline_timing WHERE candidate_id=? ORDER BY seq DESC LIMIT ?)",
                    (self.candidate.candidate_id,self.candidate.candidate_id,MAX_EVENTS))
                print(json.dumps({"pipeline_timing":{"stage":stage,"started_utc":stamp,
                    "elapsed_ms":row[2],"gate_calls":row[3],"cache_hits":row[4],"result":result}},
                    sort_keys=True),flush=True)
            except (sqlite3.Error, OSError):
                # The immutable evidence and dispatch intent remain authoritative.
                print('{"pipeline_timing":"unavailable"}',flush=True)


def api_many(gate, *paths):
    return gate.api_many(*paths) if isinstance(gate,PipelineGate) else tuple(gate.api(p) for p in paths)


def measure(gate, stage):
    return gate.measure(stage) if isinstance(gate, PipelineGate) else nullcontext()


def read_timings(ledger, identifier):
    if not ledger.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='pipeline_timing'").fetchone():
        return []
    rows = ledger.db.execute(
        "SELECT stage,started_utc,elapsed_ms,gate_calls,cache_hits,result FROM pipeline_timing "
        "WHERE candidate_id=? ORDER BY seq DESC LIMIT ?", (identifier,MAX_EVENTS)).fetchall()
    out = []
    for stage,stamp,ms,calls,hits,result in reversed(rows):
        if (stage not in STAGES or result not in {"ok","error"}
                or not all(type(x) is int and 0 <= x <= 86400000 for x in (ms,calls,hits))
                or not isinstance(stamp,str) or len(stamp)>40):
            continue
        try:
            if datetime.fromisoformat(stamp).tzinfo is None:
                continue
        except ValueError:
            continue
        out.append({"stage":stage,"started_utc":stamp,"elapsed_ms":ms,
                    "gate_calls":calls,"cache_hits":hits,"result":result})
    return out
