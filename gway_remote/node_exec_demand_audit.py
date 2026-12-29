"""Fixed owner-local, aggregate-only demand audit of Watchtower requests."""

import argparse
from collections import Counter
from datetime import date, datetime, timedelta, timezone
import json
import sqlite3
import sys
import time

from .node_exec_contract import validate_request_id
from .watchtower_exec_transport import RequestLedger

MAX_WINDOW_DAYS = 62
MAX_ROWS = 50_000
PAGE_ROWS = 128
MAX_COMMAND_BYTES = 64 * 1024
SQLITE_STEPS = 5_000_000
TIME_SECONDS = 15
MIN_COMBINATION_COUNT = 5
MAX_COMBINATIONS = 25

# The historical schema uses a shared requests table. A deployment-shaped
# command may have been submitted as ordinary shell, so report the exclusion
# as ambiguous, rather than treating the prefix as proof of deployment.
# Ledger creation dates are UTC ISO 8601. Compare the date portion so SQLite
# cannot round a sub-millisecond timestamp across the midnight boundary.
_PAGE = """
SELECT rowid, request_id, state,
       CASE WHEN substr(command,1,11)='deployment:' THEN 'deployment_marker'
            WHEN length(CAST(command AS BLOB))>? THEN 'command_limit'
            ELSE 'execution' END,
       CASE WHEN length(CAST(command AS BLOB))<=?
                 AND substr(command,1,11)!='deployment:'
            THEN command END
FROM requests
WHERE rowid>=? AND julianday(created_at) IS NOT NULL
              AND (substr(created_at,-6)='+00:00' OR substr(created_at,-1)='Z')
              AND substr(created_at,1,10)>=? AND substr(created_at,1,10)<?
ORDER BY rowid LIMIT ?
"""


class AuditUnavailable(RuntimeError):
    """No complete snapshot could be reported within the operation budget."""


def _bounds(end_date, days):
    if type(end_date) is not date or type(days) is not int or not 1 <= days <= MAX_WINDOW_DAYS:
        raise ValueError("invalid audit window")
    end = datetime.combine(end_date, datetime.min.time(), tzinfo=timezone.utc)
    return end - timedelta(days=days), end


class _Counters:
    def __init__(self):
        self.coverage = Counter()
        self.steps = Counter()
        self.forms = Counter()
        self.reducibility = Counter()
        self.features = Counter()
        self.intersections = Counter()
        self.states = Counter()
        self.combinations = Counter()

    def add(self, shape, state):
        self.coverage[shape.outcome] += 1
        self.steps[shape.steps] += 1
        self.forms[shape.sequence] += 1
        self.reducibility[shape.reducibility] += 1
        self.features.update(shape.flags)
        self.intersections.update((shape.sequence, flag) for flag in shape.flags)
        self.states[(shape.sequence, state)] += 1
        if shape.combo:
            self.combinations[shape.combo] += 1

    def result(self):
        popular = sorted(
            ((combo, count) for combo, count in self.combinations.items()
             if count >= MIN_COMBINATION_COUNT),
            key=lambda item: (-item[1], item[0]),
        )[:MAX_COMBINATIONS]
        reported = sum(count for _, count in popular)
        return {
            "parser": dict(self.coverage),
            "substantive_step_buckets": dict(self.steps),
            "sequence_syntax": dict(self.forms),
            "reducibility": dict(self.reducibility),
            "features_overlap": dict(self.features),
            "sequence_by_feature": [[*key, n] for key, n in sorted(self.intersections.items())],
            "sequence_by_ledger_state": [[*key, n] for key, n in sorted(self.states.items())],
            "family_combinations": [[list(key), n] for key, n in popular],
            "combination_omitted_requests": sum(self.combinations.values()) - reported,
            "combination_min_count": MIN_COMBINATION_COUNT,
        }


def report(db, start, end, *, clock=time.monotonic):
    """Read one bounded snapshot from RequestLedger.read_connection()."""
    from ._node_exec_demand_classifier import STATUS, VERSION, Shape, analyze

    if (_bounds(end.date(), (end - start).days) != (start, end)
            or db.in_transaction or db.execute("PRAGMA query_only").fetchone()[0] != 1):
        raise ValueError("expected a clean read-only connection and UTC day window")
    deadline = clock() + TIME_SECONDS
    remaining = SQLITE_STEPS

    def over_budget():
        return clock() >= deadline

    def checks():
        nonlocal remaining
        remaining -= 1000
        return remaining <= 0 or over_budget()

    counts = Counter({"requests": 0, "legacy_shell_candidates": 0, "deployment_marker_excluded": 0})
    classified = _Counters()
    next_row = -(2 ** 63)
    db.execute("PRAGMA busy_timeout=50")
    db.set_progress_handler(checks, 1000)
    try:
        db.execute("BEGIN")
        while next_row <= 2 ** 63 - 1:
            read = min(PAGE_ROWS, MAX_ROWS - counts["requests"] + 1)
            cursor = db.execute(_PAGE, (
                MAX_COMMAND_BYTES, MAX_COMMAND_BYTES, next_row,
                start.date().isoformat(), end.date().isoformat(), read,
            ))
            page = cursor.fetchmany(read)
            cursor.close()
            if not page:
                break
            for rowid, request_id, state, classification, command in page:
                if counts["requests"] >= MAX_ROWS or over_budget():
                    raise AuditUnavailable("incomplete audit")
                try:
                    validate_request_id(request_id)
                except ValueError:
                    raise AuditUnavailable("incomplete audit") from None
                counts["requests"] += 1
                next_row = rowid + 1
                if classification == "deployment_marker":
                    counts["deployment_marker_excluded"] += 1
                    continue
                counts["legacy_shell_candidates"] += 1
                shape = (Shape("command_limit") if classification == "command_limit"
                         else analyze(command, "posix-sh"))
                classified.add(shape, state if state in STATUS else "unknown")
        if over_budget():
            raise AuditUnavailable("incomplete audit")
    except sqlite3.Error:
        raise AuditUnavailable("incomplete audit") from None
    finally:
        db.set_progress_handler(None, 0)
        db.rollback()
    return {
        "schema": 1,
        "classifier_version": VERSION,
        "start": start.isoformat(),
        "end_exclusive": end.isoformat(),
        "denominators": dict(counts),
        **classified.result(),
    }


def main(argv=None, *, ledger_factory=RequestLedger, clock=time.monotonic):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--end-date", required=True, type=date.fromisoformat,
                        help="exclusive UTC date, YYYY-MM-DD")
    parser.add_argument("--days", default=60, type=int)
    args = parser.parse_args(argv)
    try:
        start, end = _bounds(args.end_date, args.days)
        if args.end_date > datetime.now(timezone.utc).date():
            raise ValueError("future audit window")
        with ledger_factory().read_connection() as db:
            result = report(db, start, end, clock=clock)
        encoded = json.dumps(result, sort_keys=True, separators=(",", ":"))
    except (OSError, ValueError, sqlite3.Error, ImportError, RuntimeError, OverflowError):
        print("node_exec demand audit unavailable; no aggregate emitted", file=sys.stderr)
        return 1
    print(encoded)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

