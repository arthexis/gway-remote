"""Bounded, read-only release dashboard using the existing owner ledger.

No device access, locks, coordinator advancement, dispatch, credential changes,
or publication. GitHub GETs are fixed to the two fixed release repositories.
"""
from dataclasses import asdict
from pathlib import Path
import base64
from concurrent.futures import ThreadPoolExecutor
import json
import os
import re
import sqlite3
import stat
import subprocess
import time

from .android_release_candidate import LAB_REVIEW_SCOPE, Candidate, RepositoryCandidate, CandidateLedger, STAGES, SHA, HEX, PACKAGE, require
from .android_rc_coordinator import ACTIVE
from .android_rc_external import EXTERNAL_REPOSITORY, repository_matches
from . import android_release_gate as gate

SCHEMA = "gway-android/release-status/v1"
TAG = re.compile(r"android-v0[.]2[.]([1-9][0-9]{0,9})\Z")
STAGE = re.compile(r"(?:built|signed|installed|ci|compose|install|acceptance|acceptance-retry:[1-9][0-9]*|revision-ci:[a-f0-9]{40})\Z")
PATH = re.compile(r"[A-Za-z0-9_./@+ -]{1,240}\Z")
CONCLUSIONS = {"success", "failure", "cancelled", "skipped", "timed_out",
               "action_required", "neutral", "stale", "startup_failure"}
MAX_RUNS = 4


def _private(path, directory=False):
    st = path.lstat()
    require((stat.S_ISDIR(st.st_mode) if directory else stat.S_ISREG(st.st_mode))
            and st.st_uid == os.getuid() and st.st_mode & 0o077 == 0
            and (directory or st.st_nlink == 1), "unsafe_ledger")


def _stage_order(stages):
    if "review_ready" not in stages:
        return STAGES
    prefix = ("allocated", "built", "signed")
    if "installed" in stages:
        prefix += ("installed",)
    return prefix + ("review_ready", "approved", "published")


def _candidate(row, ledger):
    identifier, version, manifest = row
    payload = json.loads(manifest)
    c = (RepositoryCandidate if payload.get("schema") == 2 else Candidate)(**payload)
    require(c.candidate_id == identifier and c.version_code == version, "ledger_identity_invalid")
    data = ledger.read(identifier)
    order = _stage_order(data)
    if isinstance(c, RepositoryCandidate) and "accepted" in data and "installed" not in data:
        order = tuple(stage for stage in order if stage != "installed")
    stages = [s for s in order if s in data]
    require(set(stages)==set(data) and stages == list(order[:len(stages)]) and data.get("allocated") == asdict(c),
            "ledger_stage_invalid")
    if isinstance(c, RepositoryCandidate):
        require("review_ready" not in stages, "external_candidate_stage_not_admitted")
        if "built" in stages:
            from .android_rc_external import validate_built_evidence
            validate_built_evidence(payload, identifier, data["built"])
        if "signed" in stages:
            from .android_rc_external import validate_signed_evidence
            row = ledger.db.execute("SELECT run_id,inputs FROM dispatch_intent WHERE candidate_id=? AND stage='signed'", (identifier,)).fetchone()
            require(row is not None and row[0] == data["signed"]["run_id"], "external_signing_intent_mismatch")
            validate_signed_evidence(c, data["built"], data["signed"], json.loads(row[1]))
        if "installed" in stages:
            from .android_rc_external import validate_external_install
            row = ledger.db.execute("SELECT run_id,inputs FROM dispatch_intent WHERE candidate_id=? AND stage='installed'", (identifier,)).fetchone()
            require(row is not None and row[0] == data["installed"]["install_run_id"], "external_install_intent_mismatch")
            validate_external_install(ledger, c, data["installed"], json.loads(row[1]))
            health = ledger.read_upgrade_health(identifier)
            if health is not None:
                require(health == ledger._upgrade_health_evidence(c, run_id=health["run_id"],
                        post_authenticated=health["authenticated_after"]), "upgrade_health_evidence_mismatch")

        from .android_rc_external_promotion import validate_stage
        for stage in ("accepted", "approved", "published"):
            if stage in stages:
                validate_stage(ledger, c, stage, data[stage])

    if "review_ready" in stages:
        r=data["review_ready"]; signed=data["signed"]
        after_lab = r.get("scope") == LAB_REVIEW_SCOPE
        require(after_lab == ("installed" in stages)
                and r.get("scope") in ("owner_review_ready_v1", "owner_review_ready_v2", LAB_REVIEW_SCOPE)
                and (not after_lab or r.get("lab_install_run") == data["installed"].get("install_run_id"))
                and r.get("candidate_id")==identifier
                and r.get("apk_sha256")==signed.get("apk_sha256")
                and r.get("signing_run_id")==signed.get("run_id"),"review_ready_evidence_invalid")
        if "approved" in stages:
            require(data["approved"].get("review_mode")=="owner_review_v1"
                    and data["approved"].get("lab_install_run")==r.get("lab_install_run"),
                    "owner_approval_evidence_invalid")
        if "published" in stages:
            require(data["published"].get("review_mode")=="owner_review_v1"
                    and data["published"].get("lab_install_run")==r.get("lab_install_run"),
                    "owner_publication_evidence_invalid")
    return c, stages, data


def _snapshot(path):
    _private(path.parent, True)
    _private(path)
    ledger = CandidateLedger(path, read_only=True)
    try:
        ledger.db.execute("PRAGMA busy_timeout=1000")
        ledger.db.execute("BEGIN")
        def latest(where="", args=()):
            return ledger.db.execute(
                "SELECT c.id,c.version,c.manifest FROM candidate c " + where
                + " ORDER BY c.version DESC LIMIT 1", args).fetchone()
        def recorded(stage):
            return latest("WHERE EXISTS (SELECT 1 FROM evidence e WHERE e.candidate_id=c.id AND e.stage=?)",
                          (stage,))
        newest = latest()
        installed = recorded("installed")
        published = recorded("published")
        result = {"latest": None, "installed": None, "published": None, "runs": [], "runs_truncated": False}
        for key, row in (("latest", newest), ("installed", installed), ("published", published)):
            if row is None:
                continue
            c, stages, data = _candidate(row, ledger)
            entry = {"version_code": c.version_code, "version": c.version_name,
                     "source_sha": c.source_sha, "recorded_stages": stages}
            if isinstance(c, RepositoryCandidate):
                entry.update(repository=c.repository, repository_id=c.repository_id)
            if "review_ready" in stages:
                entry["review_mode"]="owner_review_v1"
                after_lab = data["review_ready"].get("scope") == LAB_REVIEW_SCOPE
                entry["physical_acceptance"]="owner_tested" if after_lab else "not_run"
            if key == "published" and isinstance(c, RepositoryCandidate):
                entry["promotion"] = data["published"]
            if key == "installed":
                receipt = data["installed"]
                require(receipt.get("candidate_id") == c.candidate_id and receipt.get("device") == "gway-001",
                        "installation_receipt_invalid")
                after = receipt.get("installed_after") or {}
                signed = data["signed"]
                require(receipt.get("status") == "installed" and after.get("package") == PACKAGE
                        and after.get("version_code") == c.version_code
                        and all(isinstance(signed.get(k), str) and HEX.fullmatch(signed[k])
                                and receipt.get(k) == after.get(k) == signed[k]
                                for k in ("apk_sha256", "certificate_sha256")),
                        "installation_identity_invalid")
                run = receipt.get("install_run_id")
                require(type(run) is int and run > 0, "installation_receipt_invalid")
                entry.update({"install_run_id": run, "evidence": "ledger_receipt",
                              "live_device_verified": False})
            if key == "latest":
                from .android_rc_metrics import read_timings
                timings=read_timings(ledger,c.candidate_id)
                if timings:
                    entry["pipeline_timings"]=timings
            result[key] = entry
        if newest and "published" not in result["latest"]["recorded_stages"]:
            # Use only stage and run ID; never return the stored inputs/spec/payload.
            rows = ledger.db.execute("SELECT stage,run_id FROM dispatch_intent WHERE candidate_id=?",
                                     (newest[0],)).fetchall()
            if ledger.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='coordinator_run'").fetchone():
                rows += ledger.db.execute("SELECT stage,run_id FROM coordinator_run WHERE candidate_id=?",
                                          (newest[0],)).fetchall()
            safe = set()
            for stage, run in rows:
                require(isinstance(stage, str) and STAGE.fullmatch(stage)
                        and (run is None or (type(run) is int and run > 0)), "reservation_invalid")
                safe.add((stage, run))
            # Missing IDs are important and are never treated as safe to retry.
            safe = sorted(safe, key=lambda x: (x[1] is not None, -(x[1] or 0), x[0]))
            result["runs"] = safe[:MAX_RUNS]
            result["runs_truncated"] = len(safe) > MAX_RUNS
        return result
    finally:
        ledger.close()


def release_status(*, ledger_path=None, api=gate.api, clock=time.monotonic):
    """Return sanitized independent observations; never publication admission."""
    started = clock()
    with ThreadPoolExecutor(max_workers=2) as reads:
        return _observe_release(ledger_path, api, clock, started, reads)


def _observe_release(ledger_path, api, clock, started, reads):
    result = {"schema": SCHEMA, "published": None, "last_verified_installation": None,
              "latest_reserved": None, "active_candidate": None, "candidate_state": "unknown",
              "main_sha": None, "publication_hold": None, "accumulated_android_changes": None,
              "operations": [], "operations_truncated": False, "blockers": [],
              "publication_admission": False}
    blockers = result["blockers"]

    def get(path):
        # No user-controlled repository, URL, API arguments, or command.
        remaining = 12 - (clock() - started)
        if remaining <= 0.5:
            raise TimeoutError("read_budget_exhausted")
        response = api(path, timeout=min(2.5, remaining))
        require(type(response) is dict, "invalid_github_response")
        return response

    def valid_sha(value):
        require(isinstance(value, str) and SHA.fullmatch(value), "invalid_sha")
        return value

    def extracted(path):
        remaining = 12 - (clock() - started)
        if remaining <= 0.5:
            raise TimeoutError("read_budget_exhausted")
        endpoint = f"repos/{EXTERNAL_REPOSITORY}" + ("/" + path if path else "")
        response = json.loads(gate.gh("api", endpoint, timeout=min(2.5, remaining)))
        require(type(response) is dict, "invalid_github_response")
        return response

    ledger = None
    try:
        ledger = _snapshot(ledger_path or Path.home()/".local/state/gway-android-rc/ledger.sqlite")
        result["latest_reserved"] = ledger["latest"]
        result["last_verified_installation"] = ledger["installed"]
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, AttributeError):
        blockers.append("ledger_unavailable_or_invalid")

    errors = (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError, AttributeError, RuntimeError)
    def read_published():
        local = ledger["published"] if ledger else None
        if local and local.get("promotion"):
            from .android_rc_external_promotion import verify_release, EXTRACTED
            plan = local["promotion"]
            get_release = extracted if plan["destination"] == EXTRACTED else get
            release = get_release("releases/latest")
            verify_release(plan, release, draft=False)
            require(release["id"] == plan["release_id"]
                    and get_release("commits/"+release["tag_name"])["sha"] == plan["target_commit"],
                    "external_publication_mismatch")
            return {"version": local["version"], "version_code": local["version_code"],
                    "tag": release["tag_name"], "source_sha": local["source_sha"],
                    "repository": plan["destination"], "target_commit": plan["target_commit"],
                    "evidence": "github_release_tag", "review_mode": plan["scope"],
                    "physical_acceptance": "authenticated_upgrade_only" if plan["lab_install_run"] else "not_run"}
        release = get("releases/latest")
        m = TAG.fullmatch(release["tag_name"])
        require(m is not None and release.get("draft") is False
                and release.get("prerelease") is False, "not_stable_android_release")
        version = int(m.group(1))
        require(version <= 2100000000, "invalid_version")
        sha = valid_sha(get("commits/" + m.group(0))["sha"])
        return {"version": f"0.2.{version}", "version_code": version,
                "tag": m.group(0), "source_sha": sha, "evidence": "github_release_tag"}

    # No task waits on another worker. Each request checks the original budget
    # when it starts, so queued work cannot reset or extend that deadline.
    release_read = reads.submit(read_published)
    main_read = reads.submit(get, "branches/main")
    try:
        result["published"] = release_read.result()
    except errors:
        blockers.append("published_release_unverified")
    try:
        result["main_sha"] = valid_sha(main_read.result()["commit"]["sha"])
    except errors:
        blockers.append("main_unverified")

    published = result["published"]
    main = result["main_sha"]
    policy_read = reads.submit(get, f"contents/.github/workflows/android.yml?ref={main}") if main else None
    # The bridge tag is on Remote, but its APK came from the extracted
    # source. Keep policy and workflow checks on Remote's own main.
    external = bool(published and ledger and ledger["published"]
                    and ledger["published"].get("promotion"))
    source_main = main
    base = None
    if published:
        try:
            base = valid_sha(published["source_sha"])
            if external:
                source_main = None
                require(repository_matches(extracted("")), "external_repository_identity_mismatch")
                source_main = valid_sha(extracted("branches/main")["commit"]["sha"])
        except errors:
            blockers.append("android_diff_unverified")
    diff_read = (reads.submit(extracted if external else get,
                              f"compare/{base}...{source_main}?per_page=1")
                 if base and source_main and base != source_main else None)
    if ledger is not None:
        newest = ledger["latest"]
        local_published = ledger["published"]
        if published and (local_published is None or
                any(published[k] != local_published[k] for k in ("version_code", "source_sha"))):
            blockers.append("published_ledger_mismatch")
        if published and local_published and all(published[k]==local_published[k] for k in ("version_code","source_sha")) and local_published.get("review_mode")=="owner_review_v1":
            published.update({"review_mode":"owner_review_v1","physical_acceptance":local_published["physical_acceptance"]})
        floor = max((x["version_code"] for x in (published, local_published) if x), default=0)
        if newest and newest.get("repository") and newest["version_code"] > floor:
            # Only the legacy bridge needs a physical install before review.
            result["candidate_state"] = "reserved" if published else "reserved_publication_unverified"
            stages = newest["recorded_stages"]
            order = STAGES if not external else tuple(s for s in STAGES if s != "installed" or s in stages)
            next_stage = next(stage for stage in order if stage not in stages)
            result["active_candidate"] = {**newest, "next_stage": next_stage}
            if next_stage in {"accepted", "approved", "published"}:
                blockers.append("external_publication_approval_pending")
            elif next_stage == "installed":
                blockers.append("external_upgrade_bridge_not_admitted")
            else:
                blockers.append("external_candidate_signer_not_admitted")
            if any(run is None for _, run in ledger["runs"]):
                blockers.append("dispatch_reconciliation_required")
        elif newest and newest["version_code"] > floor and "published" not in newest["recorded_stages"]:
            active = dict(newest)
            stages = active["recorded_stages"]
            order=_stage_order(stages)
            active["next_stage"] = order[len(stages)]
            result["active_candidate"] = active
            result["candidate_state"] = "reserved" if published else "reserved_publication_unverified"
            if main and main != active["source_sha"]:
                blockers.append("main_advanced_compatibility_review_required")
            if "accepted" not in stages and "review_ready" not in stages:
                blockers.append("authenticated_acceptance_pending")
            if "approved" not in stages:
                blockers.append("publication_approval_pending")
            # Preserve ledger order and share the exact same observation if
            # more than one stage refers to a given run in the snapshot.
            run_reads = {run: reads.submit(get, "actions/runs/" + str(run))
                         for run in dict.fromkeys(run for _, run in ledger["runs"] if run is not None)}
            for stage, run in ledger["runs"]:
                item = {"stage": stage, "run_id": run, "status": "unverified"}
                if run is None:
                    item["status"] = "dispatch_unresolved"
                    blockers.append("dispatch_reconciliation_required")
                else:
                    try:
                        row = run_reads[run].result()
                        require(row.get("id") == run and
                                (row.get("repository") or {}).get("full_name") == gate.REPO,
                                "run_identity_invalid")
                        status = row.get("status")
                        require(status in ACTIVE | {"completed"}, "run_status_invalid")
                        item["status"] = status
                        conclusion = row.get("conclusion")
                        if status == "completed":
                            require(conclusion in CONCLUSIONS, "run_conclusion_invalid")
                            item["conclusion"] = conclusion
                            if conclusion != "success":
                                blockers.append("workflow_result_requires_review")
                    except errors:
                        item["status"] = "unverified"
                        blockers.append("workflow_status_unverified")
                result["operations"].append(item)
            result["operations_truncated"] = ledger["runs_truncated"]
        elif published and "published_ledger_mismatch" not in blockers:
            result["candidate_state"] = "idle"

    if policy_read is not None:
        try:
            row = policy_read.result()
            require(row.get("encoding") == "base64" and isinstance(row.get("content"), str)
                    and len(row["content"]) <= 100_000, "invalid_publication_policy")
            source = base64.b64decode(row["content"]).decode("utf-8")
            result["publication_hold"] = "ANDROID_PUBLICATION_HOLD_718" in source
            if result["publication_hold"]:
                blockers.append("publication_held")
        except errors:
            blockers.append("publication_policy_unverified")

    if published and source_main and base:
        try:
            row = (diff_read.result() if diff_read is not None else
                   {"status": "identical", "ahead_by": 0, "behind_by": 0, "files": []})
            files = row["files"]
            require(isinstance(files, list) and len(files) <= 300, "invalid_compare_files")
            require(type(row["ahead_by"]) is int and row["ahead_by"] >= 0
                    and type(row["behind_by"]) is int and row["behind_by"] >= 0,
                    "invalid_compare_counts")
            relation = row["status"]
            require(relation in {"ahead", "behind", "diverged", "identical"}, "invalid_compare_relation")
            paths = set()
            omitted = False
            for f in files:
                require(type(f) is dict, "invalid_compare_entry")
                for name in ("filename", "previous_filename"):
                    if name not in f:
                        if name == "filename": omitted = True
                        continue
                    p = f[name]
                    if not isinstance(p, str) or not PATH.fullmatch(p):
                        omitted = True
                    elif external or p.startswith("android/"):
                        paths.add(p)
            complete = len(files) < 300 and not omitted and relation in {"ahead", "identical"}
            result["accumulated_android_changes"] = {
                "repository": EXTERNAL_REPOSITORY if external else gate.REPO,
                "base_sha": base, "head_sha": source_main, "relation": relation,
                "commits_ahead": row["ahead_by"], "android_paths": sorted(paths)[:60],
                "complete": complete and len(paths) <= 60,
                "has_android_changes": True if paths else (False if complete else None)}
            if not complete or len(paths) > 60:
                blockers.append("android_diff_incomplete")
            if paths and result["candidate_state"] == "idle":
                blockers.append("android_changes_not_reserved")
        except errors:
            blockers.append("android_diff_unverified")
    result["blockers"] = sorted(set(blockers))
    return result
