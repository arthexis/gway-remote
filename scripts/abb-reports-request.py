"""Select/observe one exact Reports revision using the existing ABB broker."""
import hashlib
import json
import pathlib
import re
import sys
import time

APP = "ocpp_reports"
SHA = re.compile(r"[a-f0-9]{40}")
RID = re.compile(r"[a-f0-9]{32}")


def request_id(target):
    if not SHA.fullmatch(target):
        raise ValueError("invalid exact Reports revision")
    return hashlib.sha256(("reports-main-v1:" + target).encode()).hexdigest()[:32]


def select(rows, target, active):
    stable = request_id(target)
    if not SHA.fullmatch(active):
        raise ValueError("invalid installed Reports revision")
    matching = []
    for rid, row in rows.items():
        if (not RID.fullmatch(rid) or row.get("request_id") != rid
                or row.get("state") not in {"accepted", "running", "succeeded", "failed", "uncertain"}):
            raise RuntimeError("invalid deployment receipt")
        if rid == stable and (row.get("application") != APP or row.get("revision") != target):
            raise RuntimeError("deployment request binding mismatch")
        exact = row.get("application") == APP and row.get("revision") == target
        if exact:
            matching.append((rid, row))
        if row["state"] not in {"succeeded", "failed"} and not (exact and row["state"] in {"accepted", "running"}):
            raise RuntimeError("unresolved deployment receipt")
    if len(matching) > 1:
        raise RuntimeError("multiple receipts for exact target; reconcile")
    if matching:
        rid, row = matching[0]
        if row["state"] == "failed":
            raise RuntimeError("exact target failed; reconcile before retry")
        if row["state"] == "succeeded":
            if active != target or row.get("exit_code") != 0 or row.get("cleanup_verified") is not True:
                raise RuntimeError("success receipt does not match active verified release")
            return rid, "reconcile"
        return rid, "observe"
    if active == target:
        return stable, "reconcile"
    return stable, "stage"


def broker():
    # Use the installed, existing unprivileged broker (not arbitrary shell).
    sys.path.insert(0, str(pathlib.Path("/opt/gway-remote/gway_remote").resolve().parent))
    from gway_remote import mcp_deployment_broker
    return mcp_deployment_broker


def receipts(service):
    rows = {}
    for path in service.STATE_DIR.glob("request-*.json"):
        if path.is_symlink():
            raise RuntimeError("unsafe receipt path")
        row = json.loads(path.read_text())
        rid = path.stem.removeprefix("request-")
        if row.get("request_id") != rid:
            raise RuntimeError("receipt filename mismatch")
        rows[rid] = service.request_status(row["application"], rid)
    return rows


def check_pin(service, target):
    if not SHA.fullmatch(target) or service.preview(APP)["revision"] != target:
        raise RuntimeError("Reports declaration not bound to reviewed main")


def run(service, target, rid, action, *, sleep=time.sleep, monotonic=time.monotonic):
    check_pin(service, target)
    if not RID.fullmatch(rid) or action not in {"stage", "observe"}:
        raise ValueError("invalid request/action")
    if action == "stage" and rid != request_id(target):
        raise RuntimeError("new request must be stable for target")
    row = (service.accept(APP, rid, expected_revision=target) if action == "stage"
           else service.request_status(APP, rid))
    deadline = monotonic() + 1860
    while True:
        if row.get("application") != APP or row.get("revision") != target or row.get("request_id") != rid:
            raise RuntimeError("deployment receipt binding mismatch")
        print(json.dumps(row, sort_keys=True), flush=True)
        if row["state"] == "succeeded":
            if row.get("exit_code") != 0 or row.get("cleanup_verified") is not True:
                raise RuntimeError("unverified success receipt")
            return row
        if row["state"] not in {"accepted", "running"} or monotonic() >= deadline:
            raise RuntimeError("deployment incomplete; reconcile exact receipt")
        sleep(5)
        row = service.request_status(APP, rid)


def main(argv):
    service = broker()
    if len(argv) == 3 and argv[0] == "select":
        rows = receipts(service)
        rid, action = select(rows, argv[1], argv[2])
        if action in {"stage", "reconcile"} and not service.deployments_drained():
            raise RuntimeError("deployment cleanup pending")
        print(rid, action)
    elif len(argv) == 2 and argv[0] == "verify-pin":
        check_pin(service, argv[1])
    elif len(argv) == 4 and argv[0] == "run":
        run(service, argv[1], argv[2], argv[3])
    else:
        raise ValueError("invalid Reports reconciliation command")


if __name__ == "__main__":
    main(sys.argv[1:])
