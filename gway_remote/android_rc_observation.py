"""Owner-only observation of an already published APK. Never installs or promotes."""
import argparse
import hashlib
import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from gway_remote import android_release_gate as gate
from gway_remote.android_rc_coordinator import read_intent, signing_snapshot, tracked, verified_run
from gway_remote.android_rc_external import (
    ExternalGate, SigningBackend, canonical_ledger, validate_signed_evidence,
)
from gway_remote.android_rc_external_promotion import validate_stage, verify_release
from gway_remote.android_release_candidate import CandidateLedger, RepositoryCandidate, HEX, require

AUDIT = "android-canary-certificate.yml"


def audited_apk(run_id, revision):
    run = verified_run(gate, AUDIT, run_id, revision)
    require(run["status"] == "completed" and run["conclusion"] == "success"
            and all(run[k]["id"] == SigningBackend.REPOSITORY_ID
                    for k in ("repository", "head_repository")), "audit_origin_invalid")
    jobs = gate.api(f"actions/runs/{run_id}/attempts/1/jobs")
    require(jobs["total_count"] == len(jobs["jobs"]) == 1, "ambiguous_audit")
    job = jobs["jobs"][0]
    require(job["name"] == "audit" and job["conclusion"] == "success"
            and job["runner_name"] == "gway-001" and job["run_id"] == run_id,
            "wrong_audit_runner")
    log = gate.gh("run", "view", "-R", gate.REPO, "--job", str(job["id"]), "--log")
    rows = [json.loads(line[line.index("{"):]) for line in log.splitlines()
            if line.startswith("audit\tRead installed public APK evidence only\t")
            and '"installed_apk_v2_certificate_evidence"' in line]
    require(len(rows) == 1, "ambiguous_audit_receipt")
    return rows[0]


def signed_candidate(ledger, cid):
    state = ledger.read(cid)
    c = RepositoryCandidate(**state["allocated"])
    require("installed" not in state and read_intent(ledger, c, "installed") is None
            and tracked(ledger, c, "install") is None, "reconcile_existing_install_instead")
    intent = read_intent(ledger, c, "signed")
    require(c.candidate_id == cid and intent and intent[0] == state["signed"]["run_id"],
            "observation_signing_intent_invalid")
    validate_signed_evidence(c, state["built"], state["signed"], intent[1])
    return c, state


def verify_identity(base, target, published, release, certificate, audit, live):
    target.require_newer_than(base.version_code, base.version_code)
    expected = dict(package=base.package, version_code=base.version_code,
                    certificate_sha256=certificate, apk_sha256=published["apk_sha256"],
                    scope="installed_apk_v2_certificate_evidence")
    require(HEX.fullmatch(certificate) and published["certificate_sha256"] == certificate
            and published["destination"] == base.repository
            and published["lab_install_run"] is None
            and published["candidate_id"] == base.candidate_id
            and published["release_id"] == release["id"]
            and release["tag_name"] == "android-v" + base.version_name
            and release["target_commitish"] == base.source_sha
            and release["draft"] is False and release["prerelease"] is False,
            "published_identity_mismatch")
    assets = [a for a in release["assets"] if a["name"] == "gway-remote.apk"]
    require(len(assets) == 1 and assets[0]["state"] == "uploaded"
            and assets[0]["digest"] == "sha256:" + expected["apk_sha256"],
            "published_asset_mismatch")
    require(audit == live == expected and type(audit["version_code"]) is int
            and type(live["version_code"]) is int, "observed_apk_mismatch")
    return expected


def append_observation(db, event):
    """Caller holds BEGIN IMMEDIATE. Replays retain the first timestamp."""
    db.execute("""CREATE TABLE IF NOT EXISTS android_baseline_observation (
        target TEXT PRIMARY KEY REFERENCES candidate(id), audit_run INTEGER UNIQUE NOT NULL,
        observed_at TEXT NOT NULL, payload TEXT NOT NULL)""")
    raw = json.dumps(event, sort_keys=True, separators=(",", ":"))
    key = event["target"]
    prior = db.execute("SELECT audit_run,observed_at,payload FROM android_baseline_observation "
                       "WHERE target=?", (key,)).fetchone()
    if prior:
        require(prior[0] == event["audit_run"] and prior[2] == raw, "observation_conflict")
        return prior[1]
    now = datetime.now(timezone.utc).isoformat()
    db.execute("INSERT INTO android_baseline_observation VALUES (?,?,?,?)",
               (key, event["audit_run"], now, raw))
    return now


def observe(ledger, args, device, inspect):
    base, history = signed_candidate(ledger, args.baseline)
    target, pending = signed_candidate(ledger, args.target)
    require(ledger.db.execute("SELECT MAX(version) FROM candidate").fetchone()[0]
            == target.version_code and "published" not in pending, "stale_target")
    validate_stage(ledger, base, "published", history["published"])
    client = ExternalGate(gate)
    require(client.api("branches/main")["commit"]["sha"] == target.source_sha,
            "candidate_superseded")
    cert = signing_snapshot(gate, {"RC_PRODUCTION_CERT_SHA256"})["RC_PRODUCTION_CERT_SHA256"]
    require(pending["signed"]["certificate_sha256"] == cert and
            pending["signed"]["workflow_sha"] == args.audit_revision, "target_identity_mismatch")
    audit = audited_apk(args.audit_run, args.audit_revision)
    release = client.api("releases/latest")
    verify_release(history["published"], release, draft=False)
    require(client.api("commits/android-v" + base.version_name)["sha"] == base.source_sha,
            "published_tag_mismatch")
    serial = device.serial()
    status = device.status(serial)
    require(status["usb"] == "authorized" and status["model"] == args.model, "wrong_usb_device")
    def bound_call(argv, timeout):
        from gway_remote.android_canary_install import run_command
        if "-s" in argv:
            require(argv[1:3] == ["-s", serial], "usb_device_changed")
        return run_command(argv, timeout)
    live = inspect(base.package, call=bound_call)
    require(device.serial() == serial, "usb_device_changed")
    identity = verify_identity(base, target, history["published"], release, cert, audit, live)
    return dict(kind="observed", schema=1, node="gway-001", model=args.model,
                device_digest=hashlib.sha256((args.target + serial).encode()).hexdigest(),
                baseline=args.baseline, target=args.target, identity=identity,
                release_id=release["id"], audit_run=args.audit_run, audit_revision=args.audit_revision,
                target_apk=pending["signed"]["apk_sha256"], target_artifact=pending["signed"]["artifact_id"])


def main():
    from gway_remote.android_canary_certificate import installed_evidence
    from gway_remote.mcp_android import Device, _device_session
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("baseline", "target", "audit-revision", "model"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--audit-run", type=int, required=True)
    parser.add_argument("--record", action="store_true")
    args = parser.parse_args()
    path = Path.home() / ".local/state/gway-android-rc/ledger.sqlite"
    canonical_ledger(path)
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    require(args.audit_run > 0 and args.model.strip(), "invalid_observation_request")
    branch = gate.api("branches/main")
    require(branch["protected"] is True and branch["commit"]["sha"] == head and
            not subprocess.check_output(["git", "status", "--porcelain"]), "trusted_main_required")
    with _device_session():
        ledger = CandidateLedger(path, read_only=not args.record)
        try:
            ledger.db.execute("BEGIN IMMEDIATE" if args.record else "BEGIN")
            event = observe(ledger, args, Device(), installed_evidence)
            when = append_observation(ledger.db, event) if args.record else None
            ledger.db.commit()
            print(json.dumps(dict(kind="observed", target=args.target, recorded_at=when,
                                  audit_run=args.audit_run, install_authorized=False)))
        finally:
            ledger.close()


if __name__ == "__main__":
    main()
