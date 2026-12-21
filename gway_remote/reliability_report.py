"""Operator-only aggregate report over the existing Watchtower request ledger."""
import argparse
from collections import Counter
from datetime import datetime, timedelta, timezone
import json
from math import ceil, isfinite


def rate(numerator, denominator):
    return {"count": numerator, "total": denominator,
            "percent": round(100 * numerator / denominator, 3) if denominator else None}


def report(db, start, end, events=()):
    """UTC half-open window. Never select commands, principals or output for export."""
    if start >= end:
        raise ValueError("empty window")
    counts = Counter()
    latency = []
    for state, rejected, expired, probe, elapsed in db.execute("""
        SELECT r.state, j.request_id IS NOT NULL, x.request_id IS NOT NULL,
               r.command IN ('hostname','id -un'),
               (julianday(r.updated_at)-julianday(r.created_at))*86400
          FROM requests r
          LEFT JOIN request_runtime_rejection j USING(request_id)
          LEFT JOIN request_runtime_expiry x USING(request_id)
         WHERE julianday(r.created_at)>=julianday(?) AND julianday(r.created_at)<julianday(?)
    """, (start.isoformat(), end.isoformat())):
        counts["requests"] += 1
        if rejected or expired:
            counts["admission_failures"] += 1
        elif state in ("unknown", "uncertain"):
            counts["indeterminate"] += 1
        elif state == "succeeded":
            counts["succeeded"] += 1
            if probe and elapsed is not None and elapsed >= 0:
                latency.append(round(elapsed, 3))
        elif state in ("failed", "timed_out"):
            counts["unclassified_failure"] += 1
        else:
            counts["other_or_active"] += 1
    # Operator-reviewed observations use independent denominators. Never add
    # them to ledger counts, where the same request may already be represented.
    samples = Counter()
    fields = {"available_execution": "success", "infrastructure_failure": "actionable",
              "transient_failure": "auto_recovered", "deployment": "intervention",
              "retry": "duplicate_effect"}
    diagnostics = []
    for line in events:
        item = json.loads(line)
        at = datetime.fromisoformat(item["at"])
        if not start <= at < end:
            continue
        kind = item["kind"]
        if kind == "diagnostic":
            seconds = item["seconds"]
            if type(seconds) not in (float, int) or not isfinite(seconds) or seconds < 0:
                raise ValueError("invalid duration")
            diagnostics.append(seconds)
            continue
        value = item[fields[kind]]
        if type(value) is not bool:
            raise ValueError("boolean evidence required")
        samples[kind] += 1
        samples[fields[kind]] += value

    def distribution(values):
        values.sort()
        return {"n": len(values), **{
            f"p{p}_seconds": values[ceil(len(values)*p/100)-1] if values else None
            for p in (50, 95)}}

    return {"start": start.isoformat(), "end_exclusive": end.isoformat(),
            "ledger": {k: counts[k] for k in (
                "requests", "succeeded", "admission_failures", "indeterminate",
                "unclassified_failure", "other_or_active")},
            "successful_probe_receipt_latency": distribution(latency),
            "diagnostic_latency": distribution(diagnostics),
            "reviewed": {field: rate(samples[field], samples[kind])
                         for kind, field in fields.items()}}


def main():
    from .watchtower_exec_transport import RequestLedger
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, default=14)
    parser.add_argument("--events", type=argparse.FileType("r"))
    args = parser.parse_args()
    if not 1 <= args.days <= 365:
        parser.error("expected 1..365 days")
    end = datetime.now(timezone.utc)
    with RequestLedger().read_connection() as db:
        result = report(db, end - timedelta(days=args.days), end, args.events or ())
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()


def owner_baseline(registry, token, execution):
    """Best-effort fixed window; never return request data or affect admission."""
    import sqlite3
    import time
    try:
        if not registry.owner_execution_principal(token):
            return None
        end = datetime.now(timezone.utc)
        with execution.ledger.read_connection() as db:
            db.execute("PRAGMA busy_timeout=50")
            deadline = time.monotonic() + 0.25
            db.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
            try:
                return report(db, end - timedelta(days=14), end)
            finally:
                db.set_progress_handler(None, 0)
    except (AttributeError, OSError, ValueError, TypeError, sqlite3.Error):
        return None
