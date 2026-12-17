"""Secret-free presentation of Watchtower registration metadata."""
from datetime import datetime


def _local_time(value):
    return datetime.fromisoformat(value).astimezone().strftime("%Y-%m-%d %H:%M:%S %Z") if value else "-"


def _table(headers, rows):
    if not rows:
        return "No registration records."
    widths = [max(len(header), *(len(row[i]) for row in rows))
              for i, header in enumerate(headers)]
    return "\n".join("  ".join(value.ljust(widths[i]) for i, value in enumerate(row)).rstrip()
                     for row in [headers, *rows])


def render_status(rows):
    headers = ("NODE", "ENROLLMENT", "HOST", "BOOTSTRAP", "PROFILE", "EXPIRES (LOCAL)", "REACHABILITY", "EXECUTION", "RESET", "HISTORY")
    return _table(headers, [
        (row["device"], row["enrollment"], row["host_attestation"], row["bootstrap"],
         row["profile"] or "-", _local_time(row["expires_at"]), row["reachability"],
         row["execution_eligibility"], row.get("reset", "absent"), str(row["historical_count"]))
        for row in rows
    ])


def render_history(rows):
    return _table(("NODE", "SESSION ID", "PROFILE", "EXPIRES (LOCAL)", "CONSUMED", "REVOKED"), [
        (row["device"], row["id"], row.get("profile") or "-", _local_time(row["expires_at"]),
         _local_time(row["consumed_at"]), _local_time(row["revoked_at"]))
        for row in rows
    ])
