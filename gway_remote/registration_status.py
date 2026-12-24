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


def next_action(row):
    """Fixed inspection advice only. Never infer permission to reissue or reset."""
    if row.get("reset") == "pending":
        return "review_reset_plan"
    if row.get("execution_hold"):
        return "review_execution_hold"
    if row.get("operation_unresolved") or row["enrollment"] == "pending":
        return "reconcile_enrollment"
    if row["enrollment"] not in ("active", "absent") or row["host_attestation"] == "revoked":
        return "review_identity"
    if row.get("bootstrap_incomplete"):
        return "inspect_completion"
    if row["bootstrap"] == "available":
        return "check_existing_session"
    if row["enrollment"] == "absent":
        return {"expired": "review_expiry", "revoked": "review_revocation",
                "consumed": "inspect_history"}.get(row["bootstrap"], "review_registration")
    if row["host_attestation"] != "active":
        return "inspect_attestation"
    if row["reachability"] != "reachable":
        return "inspect_connectivity"
    if row["execution_eligibility"] != "eligible":
        return "inspect_eligibility"
    return "verify_readiness"


def render_status(rows):
    headers = ("NODE", "ENROLLMENT", "HOST", "BOOTSTRAP", "PROFILE", "EXPIRES (LOCAL)", "REACHABILITY", "EXECUTION", "RESET", "HISTORY", "NEXT CHECK")
    return _table(headers, [
        (row["device"], row["enrollment"], row["host_attestation"], row["bootstrap"],
         row["profile"] or "-", _local_time(row["expires_at"]), row["reachability"],
         row["execution_eligibility"], row.get("reset", "absent"), str(row["historical_count"]), next_action(row))
        for row in rows
    ])


def render_history(rows):
    return _table(("NODE", "SESSION ID", "PROFILE", "EXPIRES (LOCAL)", "CONSUMED", "REVOKED"), [
        (row["device"], row["id"], row.get("profile") or "-", _local_time(row["expires_at"]),
         _local_time(row["consumed_at"]), _local_time(row["revoked_at"]))
        for row in rows
    ])
