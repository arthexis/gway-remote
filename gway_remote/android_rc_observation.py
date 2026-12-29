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
    verify_executor(gate.api, args.audit_revision, args.executor, args.executor_tree,
                    args.reviewed_head, args.ci_run)
    audit = audited_apk(args.audit_run, args.audit_revision)
    release = client.api("releases/latest")
    verify_release(history["published"], release, draft=False)
    require(client.api("commits/android-v" + base.version_name)["sha"] == base.source_sha,
            "published_tag_mismatch")
    serial = device.serial()
    status = device.status(serial)
    require(status["usb"] == "authorized" and status["model"] == args.model, "wrong_usb_device")
    from gway_remote.android_canary_install import run_command
    live = inspect(base.package, call=bind_usb(run_command, serial))
    require(device.serial() == serial, "usb_device_changed")
    identity = verify_identity(base, target, history["published"], release, cert, audit, live)
    return dict(kind="observed", schema=2, executor=args.executor, executor_tree=args.executor_tree,
                reviewed_head=args.reviewed_head, ci_run=args.ci_run, sign_run=pending["signed"]["run_id"], node="gway-001", model=args.model,
                device_digest=hashlib.sha256((args.target + serial).encode()).hexdigest(),
                baseline=args.baseline, target=args.target, identity=identity,
                release_id=release["id"], audit_run=args.audit_run, audit_revision=args.audit_revision,
                target_apk=pending["signed"]["apk_sha256"], target_artifact=pending["signed"]["artifact_id"])


# The owner admits one reviewed merge, not an open-ended compatibility range.
DELIVERY_PATHS = {
    "docs/android-baseline-observation.md",
    "gway_remote/android_rc_external.py",
    "gway_remote/android_rc_observation.py",
    "gway_remote/android_release_candidate.py",
    "tests/infrastructure/test_android_rc_observation.py",
    "tests/infrastructure/test_android_rc_external.py",
}


def verify_executor(api, signer, revision, tree, head, ci):
    """Pin the signing parent, both merge parents, final tree and PR CI."""
    from gway_remote.android_release_candidate import SHA
    require(all(isinstance(s, str) and SHA.fullmatch(s) for s in (signer, revision, tree, head))
            and len({signer, revision, head}) == 3 and type(ci) is int and ci > 0,
            "invalid_executor_pins")
    merge = api(f"git/commits/{revision}")
    require([p["sha"] for p in merge["parents"]] == [signer, head]
            and merge["tree"]["sha"] == tree
            and api(f"git/commits/{head}")["tree"]["sha"] == tree,
            "executor_merge_mismatch")
    run = api(f"actions/runs/{ci}")
    gate.verify_run_identity(run, "ci.yml", ci, "pull_request", head)
    require(run["status"] == "completed" and run["conclusion"] == "success"
            and run["run_attempt"] == 1 and run["head_repository"]["id"] == SigningBackend.REPOSITORY_ID
            and run["repository"]["id"] == SigningBackend.REPOSITORY_ID,
            "executor_ci_unverified")

    def files(root):
        data = api(f"git/trees/{root}?recursive=1")
        require(data["sha"] == root and data["truncated"] is False
                and len({r["path"] for r in data["tree"]}) == len(data["tree"]),
                "incomplete_executor_tree")
        return {r["path"]: (r["mode"], r["type"], r["sha"]) for r in data["tree"]
                if r["type"] != "tree"}

    old = files(api(f"git/commits/{signer}")["tree"]["sha"])
    new = files(tree)
    changes = {p for p in old.keys() | new.keys() if old.get(p) != new.get(p)}
    require(changes == DELIVERY_PATHS and all(new.get(p, ())[:2] == ("100644", "blob")
                                             for p in changes), "executor_scope_mismatch")


def verified_observation(ledger, target, revision):
    """Reconstruct both signed identities. Never synthesize an installed stage."""
    require(ledger.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                              "AND name='android_baseline_observation'").fetchone(),
            "observation_missing")
    row = ledger.db.execute("SELECT audit_run,payload FROM android_baseline_observation "
                            "WHERE target=?", (target.candidate_id,)).fetchone()
    require(row, "observation_missing")
    event = json.loads(row[1])
    pending = ledger.read(target.candidate_id)
    signed = pending["signed"]
    intent = read_intent(ledger, target, "signed")
    require(intent and intent[0] == signed["run_id"], "target_signature_missing")
    validate_signed_evidence(target, pending["built"], signed, intent[1])
    base, history = signed_candidate(ledger, event["baseline"])
    published = history["published"]
    validate_stage(ledger, base, "published", published)
    target.require_newer_than(base.version_code, base.version_code)
    identity = dict(package=base.package, version_code=base.version_code,
                    certificate_sha256=signed["certificate_sha256"], apk_sha256=published["apk_sha256"],
                    scope="installed_apk_v2_certificate_evidence")
    require(event["kind"] == "observed" and event["schema"] == 2 and event["node"] == "gway-001"
            and event["audit_run"] == row[0] and event["target"] == target.candidate_id
            and event["audit_revision"] == signed["workflow_sha"] != revision
            and event["executor"] == revision and event["target_artifact"] == signed["artifact_id"]
            and event["target_apk"] == signed["apk_sha256"] and event["sign_run"] == signed["run_id"]
            and event["release_id"] == published["release_id"] and published["destination"] == base.repository
            and published["certificate_sha256"] == signed["certificate_sha256"]
            and event["identity"] == identity and HEX.fullmatch(event["device_digest"]),
            "observation_binding_mismatch")
    return event


def verify_current_release(ledger, event, client):
    published = ledger.read(event["baseline"])["published"]
    release = client.api("releases/latest")
    verify_release(published, release, draft=False)
    require(release["id"] == event["release_id"] and
            client.api("commits/" + release["tag_name"])["sha"] == published["source_sha"],
            "observed_release_changed")


def observation_id(event):
    return hashlib.sha256(json.dumps(event, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def bind_usb(call, serial):
    """Permit discovery, but never redirect a selected operation to a second device."""
    def bound(argv, timeout):
        require(argv == ["/usr/bin/adb", "devices", "-l"] or argv[:3] == ["/usr/bin/adb", "-s", serial],
                "usb_device_changed")
        return call(argv, timeout)
    return bound


def check_device(event, serial, model):
    require(hashlib.sha256((event["target"] + serial).encode()).hexdigest() == event["device_digest"]
            and model == event["model"], "observed_device_mismatch")


def main():
    from gway_remote.android_canary_certificate import installed_evidence
    from gway_remote.mcp_android import Device, _device_session
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("baseline", "target", "audit-revision", "model", "executor", "executor-tree", "reviewed-head"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--ci-run", type=int, required=True)
    parser.add_argument("--audit-run", type=int, required=True)
    parser.add_argument("--record", action="store_true")
    args = parser.parse_args()
    path = Path.home() / ".local/state/gway-android-rc/ledger.sqlite"
    canonical_ledger(path)
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    require(args.audit_run > 0 and args.model.strip(), "invalid_observation_request")
    branch = gate.api("branches/main")
    require(branch["protected"] is True and branch["commit"]["sha"] == head == args.executor and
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
