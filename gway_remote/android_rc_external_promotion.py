"""Origin-aware exact promotion on the existing owner/coordinator lane.

Protected Remote workflow grants exact approval, not cross-repo write access.
The canonical owner CLI alone may publish using its existing credential.
"""
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile

from gway_remote.android_release_candidate import (
    Candidate, RepositoryCandidate, EXTERNAL_REPOSITORY, SHA, require,
    _private_artifact_dir,
)
from gway_remote.android_rc_external import (
    ExternalGate, SigningBackend, canonical_ledger, canonical_lab_ledger,
    reviewed_source, require_delivery_inputs, validate_signed_evidence,
    validate_external_install, repository_matches, SIGN_WORKFLOW,
)

LEGACY = SigningBackend.REPO
EXTRACTED = EXTERNAL_REPOSITORY
WORKFLOW = "android-release-candidate-promote.yml"
APPROVE = "APPROVE_EXACT_EXTERNAL_APK"
PUBLISH = "PUBLISH_EXACT_EXTERNAL_APK"
SCOPE = "external_owner_review_v1"
TAG = re.compile(r"android-v0[.]2[.]([1-9][0-9]*)\Z")


def validate_recovery_ancestry(gate, approved_revision, revision, *, error="publication_repair_not_admitted"):
    """Allow a reviewed descendant to reconcile the exact existing release.

    The approval binds the artifact and destination. Preflight separately
    verifies current protected main, its review and the original approval.
    A missing release requires proof that draft creation did not start.
    """
    require(SHA.fullmatch(approved_revision or "") and SHA.fullmatch(revision or ""),
            "repair_revision_invalid")
    compare = gate.api(f"compare/{approved_revision}...{revision}?per_page=1")
    # The compare summary is independent of file/commit pagination. Do not
    # inspect a potentially truncated file list or constrain unrelated edits.
    require(compare.get("status") == "ahead"
            and compare.get("base_commit", {}).get("sha") == approved_revision
            and compare.get("merge_base_commit", {}).get("sha") == approved_revision
            and type(compare.get("ahead_by")) is int and compare["ahead_by"] > 0
            and type(compare.get("behind_by")) is int and compare["behind_by"] == 0,
            error)


def bridge_receipts(ledger):
    """Never infer channel activation from an unowned GitHub release."""
    rows = ledger.db.execute("SELECT candidate_id,payload FROM evidence WHERE stage='published'")
    return [(cid, p) for cid, raw in rows if
            (p := json.loads(raw)).get("scope") == SCOPE and p.get("destination") == LEGACY]


def legacy_publisher_open(ledger):
    for raw, in ledger.db.execute("SELECT payload FROM evidence WHERE stage IN ('accepted','approved')"):
        require(json.loads(raw).get("scope") != SCOPE,
                "legacy_publisher_retired_by_external_approval")

def binding(ledger, candidate, destination, revision):
    """Immutable, locally reconstructible acceptance identity; no authority."""
    require(type(candidate) is RepositoryCandidate and destination in (LEGACY, EXTRACTED)
            and SHA.fullmatch(revision or ""), "external_promotion_origin_invalid")
    from gway_remote.android_rc_coordinator import read_intent
    state = ledger.read(candidate.candidate_id)
    require(state.get("allocated") == asdict(candidate), "candidate_not_allocated")
    built, signed = state.get("built", {}), state.get("signed", {})
    intent = read_intent(ledger, candidate, "signed")
    require(intent and intent[0] == signed.get("run_id"), "external_signing_intent_mismatch")
    validate_signed_evidence(candidate, built, signed, intent[1])
    bridges = bridge_receipts(ledger)
    require(len(bridges) <= 1, "ambiguous_legacy_bridge")
    install_run = None
    bridge_id = None
    if destination == LEGACY:
        require(not bridges or bridges[0][0] == candidate.candidate_id,
                "legacy_bridge_already_published")
        installed = state.get("installed", {})
        inner = read_intent(ledger, candidate, "installed")
        install_run = installed.get("install_run_id")
        require(inner and inner[0] == install_run, "bridge_install_unverified")
        validate_external_install(ledger, candidate, installed, inner[1])
        health = ledger.read_upgrade_health(candidate.candidate_id)
        require(health and health == ledger._upgrade_health_evidence(
            candidate, run_id=install_run, post_authenticated=True),
            "bridge_upgrade_health_unverified")
        target = signed["workflow_sha"]
    else:
        require(len(bridges) == 1, "legacy_bridge_not_published")
        bridge_id, bridge = bridges[0]
        require(bridge["version_code"] < candidate.version_code, "bridge_version_floor")
        target = candidate.source_sha
    return {"scope": SCOPE, "candidate_id": candidate.candidate_id,
            "source_repository": candidate.repository, "source_repository_id": candidate.repository_id,
            "source_sha": candidate.source_sha, "source_tree": candidate.source_tree,
            "version_code": candidate.version_code, "destination": destination,
            "target_commit": target, "publication_revision": revision,
            "build_run": built["run_id"], "signing_run": signed["run_id"],
            "artifact_id": signed["artifact_id"], "apk_sha256": signed["apk_sha256"],
            "certificate_sha256": signed["certificate_sha256"],
            "lab_install_run": install_run, "bridge_candidate_id": bridge_id}


def validate_stage(ledger, candidate, stage, evidence):
    expected = binding(ledger, candidate, evidence.get("destination"),
                       evidence.get("publication_revision"))
    state = ledger.read(candidate.candidate_id)
    run = evidence.get("approval_run")
    require(type(run) is int and run > 0, "external_approval_run_invalid")
    expected["approval_run"] = run
    if stage in ("approved", "published"):
        require(state.get("accepted") == expected, "external_acceptance_mismatch")
    if stage == "published":
        require(state.get("approved") == expected, "external_approval_mismatch")
        release = evidence.get("release_id")
        require(type(release) is int and release > 0, "external_release_identity_invalid")
        expected["release_id"] = release
    require(evidence == expected, "external_promotion_evidence_mismatch")
DRAFT_READY = "external_draft_ready"
DRAFT_SEND = "external_draft_send"

# Legacy CLI request 398e16410f00e598b4cd8019e144f8ba exited at fresh()
# in the no-draft branch (line 459 at f9bcaa9), before release create.
# Both repositories were checked for an exact tag, draft and release.
# This reviewed observation only supplies the missing pre-send checkpoint.
OBSERVED_NO_SEND_831 = {
    "candidate_id": "32603dc40d3736a65ce877aa9c65bf86a45046e12cba60a7b88212145b0f0eb9",
    "source_sha": "51a49c3c7cc8c94a34e9df3f788e7dbe30333f53",
    "source_tree": "1021647e1c8934378a7862275269b3a2155b2493",
    "version_code": 831,
    "destination": EXTRACTED,
    "publication_revision": "f9bcaa9f217079ccb0908ec1944ebd9319d65977",
    "build_run": 52349773266,
    "signing_run": 52350892728,
    "artifact_id": 18074225356,
    "apk_sha256": "37606a6bd9b64de0f0b406afc1dff3bd532c75715b86b8963d1ce0e9fe01dd21",
    "certificate_sha256": "ead21dc9471b403e1331a87d5a67f1e86a2a52a3ae2a5d40ffd8c468d3afc7ce",
    "approval_run": 52351621772,
}


def draft_intent(ledger, plan, stage):
    rows = ledger.db.execute(
        "SELECT inputs,run_id FROM dispatch_intent WHERE candidate_id=? AND stage=?",
        (plan["candidate_id"], stage),
    ).fetchall()
    if not rows:
        return False
    require(rows == [(ledger.encode(plan), None)], "external_draft_checkpoint_conflict")
    return True


def record_draft_intent(ledger, plan, stage):
    # Autocommit and the existing unique candidate/stage key fence a second send.
    ledger.db.execute(
        "INSERT INTO dispatch_intent (candidate_id,stage,inputs) VALUES (?,?,?)",
        (plan["candidate_id"], stage, ledger.encode(plan)),
    )


def may_resume_before_draft(ledger, state, plan):
    if (state.get("approved") != plan or state.get("accepted") != plan
            or "published" in state or draft_intent(ledger, plan, DRAFT_SEND)):
        return False
    return (draft_intent(ledger, plan, DRAFT_READY)
            or all(plan.get(key) == value for key, value in OBSERVED_NO_SEND_831.items()))


def verify_no_draft_tag(gate, plan):
    tag = tag_for(plan)
    for repo in (LEGACY, EXTRACTED):
        refs = json.loads(gate.gh("api", f"repos/{repo}/git/matching-refs/tags/{tag}"))
        require(type(refs) is list and all(isinstance(row, dict)
                and isinstance(row.get("ref"), str) for row in refs),
                "external_draft_tag_lookup_invalid")
        require(all(row["ref"] != "refs/tags/" + tag for row in refs),
                "external_draft_tag_already_present")


def preflight(ledger, candidate, destination, revision, artifact_dir, gate):
    from gway_remote.android_rc_contracts import protected_review_main, premerge_review, successful_run
    from gway_remote.android_rc_coordinator import local_artifact
    from gway_remote.android_rc_promotion import workflow_source
    state = ledger.read(candidate.candidate_id)
    prior = state.get("approved")
    original_revision = prior["publication_revision"] if prior else revision
    repair = original_revision != revision
    if repair:
        require(state.get("accepted") == prior,
                "publication_repair_requires_original_approval")
        validate_recovery_ancestry(gate, original_revision, revision)
    plan = binding(ledger, candidate, destination, original_revision)
    require(ledger.db.execute("SELECT MAX(version) FROM candidate").fetchone()[0] ==
            candidate.version_code, "external_candidate_superseded")
    backend = json.loads(gate.gh("api", f"repos/{LEGACY}"))
    require(backend.get("full_name") == LEGACY and backend.get("id") == SigningBackend.REPOSITORY_ID,
            "backend_repository_identity_mismatch")
    ext = ExternalGate(gate)
    require(repository_matches(ext.api("")), "external_repository_identity_mismatch")
    protected_review_main(gate, candidate, revision=revision)
    current = Candidate(revision, gate.api(f"git/commits/{revision}")["tree"]["sha"],
                        candidate.version_code, candidate.version_name)
    premerge_review(gate, current)
    reviewed_source(ext, candidate)
    policy = workflow_source(gate, revision)
    require("ANDROID_PUBLICATION_HOLD_718" not in policy and
            "LEGACY_ANDROID_PUBLISHER_RETIRED" in policy and "\n  publish:" not in policy,
            "publication_held_or_legacy_active")
    signed = state["signed"]
    signing_revision = signed["workflow_sha"]
    if revision != signing_revision:
        validate_recovery_ancestry(gate, signing_revision, revision,
                              error="signing_revision_not_ancestor")
    require_delivery_inputs(ext, candidate, gate, signing_revision)
    # The bridge is the exact independently signed APK. Backend policy changes
    # after its successful physical install do not invalidate its old receipt.
    successful_run(ext, "android-release-candidate.yml", plan["build_run"],
                   candidate.source_sha, "build")
    successful_run(gate, SIGN_WORKFLOW, plan["signing_run"], signing_revision, "sign")
    if plan["lab_install_run"] is not None:
        successful_run(gate, "android-release-candidate-install.yml",
                       plan["lab_install_run"], signing_revision, "physical")
    artifact = local_artifact(ledger, candidate, artifact_dir)
    require(artifact.apk_sha256 == plan["apk_sha256"], "local_candidate_mismatch")
    match = verify_channel(ledger, candidate, plan, gate)
    if repair:
        if match is None:
            require(may_resume_before_draft(ledger, state, prior),
                    "publication_repair_requires_existing_release")
            verify_no_draft_tag(gate, prior)
        else:
            verify_release(prior, match, draft=match.get("draft") is True)
            if "published" in state:
                require(state["published"] == {**prior, "release_id": match["id"]}
                        and match["draft"] is False, "publication_repair_receipt_mismatch")
    for stage in ("accepted", "approved"):
        if stage in state:
            prior = state[stage]
            require({k:v for k,v in prior.items() if k != "approval_run"} == plan,
                    "external_approval_conflict")
    require(gate.api("branches/main")["commit"]["sha"] == revision
            and ext.api("branches/main")["commit"]["sha"] == candidate.source_sha,
            "external_promotion_main_moved")
    return plan, match


def approval_title(plan):
    return f"Approve external RC {plan['candidate_id']} {plan['destination']} {plan['apk_sha256']}"


def verify_approval(plan, gate, run_id):
    require(type(run_id) is int and run_id > 0, "external_approval_run_invalid")
    run = gate.api(f"actions/runs/{run_id}")
    require(run.get("display_title") == approval_title(plan), "external_approval_title_mismatch")
    for origin in ("repository", "head_repository"):
        require(run.get(origin, {}).get("id") == SigningBackend.REPOSITORY_ID,
                "external_approval_origin_mismatch")
    gate.verify_run_identity(run, WORKFLOW, run_id, "workflow_dispatch", plan["publication_revision"])
    require(run.get("run_attempt") == 1 and run.get("status") == "completed"
            and run.get("conclusion") == "success"
            and (run.get("actor") or {}).get("login") == gate.OWNER
            and (run.get("triggering_actor") or {}).get("login") == gate.OWNER,
            "external_approval_run_unverified")
    jobs = gate.api(f"actions/runs/{run_id}/attempts/1/jobs?per_page=100")
    require(jobs.get("total_count") == len(jobs["jobs"]) == 2
            and {(j.get("name"), j.get("conclusion"), j.get("run_attempt"))
                 for j in jobs["jobs"]} ==
            {("approve-external", "success", 1), ("promote", "skipped", 1)},
            "external_approval_jobs_unverified")


def preview(ledger, candidate, *, destination, revision, artifact_dir, gate):
    plan, _ = preflight(ledger, candidate, destination, revision, artifact_dir, gate)
    return {**plan, "approval_title": approval_title(plan), "publication_admission": False,
            "status": "ready_for_explicit_owner_approval"}
def releases(gate, repo):
    require(repo in (LEGACY, EXTRACTED), "unsupported_release_origin")
    pages = json.loads(gate.gh("api", "--paginate", "--slurp",
                               f"repos/{repo}/releases?per_page=100"))
    require(isinstance(pages, list) and all(isinstance(p, list) for p in pages),
            "incomplete_release_listing")
    return [r for p in pages for r in p if TAG.fullmatch(r.get("tag_name", ""))]


def tag_for(plan):
    return f"android-v0.2.{plan['version_code']}"


def release_notes(plan):
    fields = {"Android-Version-Code": plan["version_code"],
              "Source-Repository": plan["source_repository"],
              "Source-Repository-ID": plan["source_repository_id"],
              "Source-Commit": plan["source_sha"], "Source-Tree": plan["source_tree"],
              "Candidate-ID": plan["candidate_id"], "APK-SHA256": plan["apk_sha256"],
              "Certificate-SHA256": plan["certificate_sha256"],
              "Build-Run": plan["build_run"], "Signing-Run": plan["signing_run"],
              "Publication-Revision": plan["publication_revision"],
              "Owner-Approval-Run": plan["approval_run"],
              "Physical-Acceptance": "authenticated-upgrade-only" if plan["lab_install_run"] else "not run"}
    if plan["lab_install_run"]:
        fields["Lab-Installation-Run"] = plan["lab_install_run"]
    return "".join(f"{k}: {v}\n" for k, v in fields.items())


def verify_release(plan, release, *, draft):
    tag = tag_for(plan)
    require(release.get("tag_name") == tag and release.get("target_commitish") == plan["target_commit"]
            and release.get("draft") is draft and release.get("prerelease") is False
            and type(release.get("id")) is int and release["id"] > 0,
            "external_release_identity_mismatch")
    require((release.get("body") or "").splitlines() == release_notes(plan).splitlines(),
            "external_release_notes_mismatch")
    assets = release.get("assets", [])
    require(len(assets) == 1, "external_release_asset_mismatch")
    asset = assets[0]
    prefix = f"https://github.com/{plan['destination']}/releases/download/"
    url = asset.get("browser_download_url", "")
    temporary = re.fullmatch(re.escape(prefix) + r"untagged-[0-9a-f]{20}/gway-remote[.]apk", url)
    require(asset.get("name") == "gway-remote.apk"
            and asset.get("state") == "uploaded"
            and asset.get("digest") == "sha256:" + plan["apk_sha256"]
            and (url == prefix + tag + "/gway-remote.apk" or (draft and temporary)),
            "external_release_asset_mismatch")
    if draft:
        aid = asset.get("id")
        require(type(aid) is int and aid > 0
                and asset.get("url") == f"https://api.github.com/repos/{plan['destination']}/releases/assets/{aid}",
                "external_draft_asset_identity_mismatch")


# #1067: 827 was installed over USB. Publication request
# 4974dd9cb57a1b5751834e502ad8633a timed out after approval 51509522773.
# Retire the exact intent without asserting that creation never started.
# No replay, synthetic published receipt, deletion or change to the ledger.
RETIRED_827 = "285b9dce4be3a12cb6161d5108bd68c8f6770f661343478a64c9e51dd91b7989"
RETIRED_EVIDENCE = "b9305d3943104580493e42cbc787840a440dd6bc446f4e6ffb01f18132feadc9"


def require_retired_intent(ledger, cid, candidate, plan, listings, gate):
    require(cid == RETIRED_827 and candidate.version_code > 827
            and plan["destination"] == EXTRACTED, "unreconciled_prior_publication")
    state = ledger.read(cid)
    encoded = json.dumps(state, sort_keys=True, separators=(",", ":")).encode()
    require(hashlib.sha256(encoded).hexdigest() == RETIRED_EVIDENCE,
            "unreconciled_prior_publication")
    tag = "android-v0.2.827"
    for repo in (LEGACY, EXTRACTED):
        require(not any(row["tag_name"] == tag for row in listings[repo]),
                "retired_release_present")
        refs = json.loads(gate.gh("api", f"repos/{repo}/git/matching-refs/tags/{tag}"))
        require(refs == [], "retired_tag_unverified")


def verify_channel(ledger, candidate, plan, gate):
    require(candidate.candidate_id != RETIRED_827, "publication_intent_retired")
    all_rows = {repo: releases(gate, repo) for repo in (LEGACY, EXTRACTED)}
    state = ledger.read(candidate.candidate_id)
    matches = []
    for repo, rows in all_rows.items():
        for row in rows:
            code = int(TAG.fullmatch(row["tag_name"])[1])
            require(code <= candidate.version_code, "external_release_version_superseded")
            if code == candidate.version_code:
                require(repo == plan["destination"], "external_cross_channel_version_collision")
                matches.append(row)
            elif row.get("draft") is True:
                raise ValueError("unreconciled_android_release_draft")
            elif repo == EXTRACTED:
                receipt = ledger.db.execute(
                    "SELECT e.payload FROM evidence e JOIN candidate c ON c.id=e.candidate_id "
                    "WHERE e.stage='published' AND c.version=?", (code,)).fetchone()
                require(receipt is not None, "unowned_extracted_release")
                old = json.loads(receipt[0])
                require(old.get("scope") == SCOPE and old.get("destination") == EXTRACTED
                        and old.get("release_id") == row["id"], "unowned_extracted_release")
                verify_release(old, row, draft=False)
    require(len(matches) <= 1, "external_release_ambiguous")
    if plan["destination"] == LEGACY:
        require(not all_rows[EXTRACTED], "extracted_channel_already_active")
    else:
        bridge = bridge_receipts(ledger)[0][1]
        latest = gate.api("releases/latest")
        verify_release(bridge, latest, draft=False)
        require(latest["id"] == bridge["release_id"], "legacy_bridge_release_mismatch")
        require(gate.api(f"commits/{tag_for(bridge)}")["sha"] == bridge["target_commit"],
                "legacy_bridge_tag_mismatch")
    for cid, in ledger.db.execute(
        "SELECT candidate_id FROM evidence WHERE stage='approved' AND candidate_id != ? "
        "AND NOT EXISTS (SELECT 1 FROM evidence p WHERE p.candidate_id=evidence.candidate_id AND p.stage='published')",
        (candidate.candidate_id,),
    ):
        require_retired_intent(ledger, cid, candidate, plan, all_rows, gate)
    require(not matches or "approved" in state, "unowned_release_conflict")
    return matches[0] if matches else None
def main():
    import argparse
    import fcntl
    import subprocess
    from gway_remote.android_release_candidate import CandidateLedger
    from gway_remote import android_release_gate as gate
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--ledger", type=Path, required=True)
    p.add_argument("--artifact-dir", type=Path, required=True)
    p.add_argument("--sha", required=True)
    p.add_argument("--tree", required=True)
    p.add_argument("--version", type=int, required=True)
    p.add_argument("--revision", required=True)
    p.add_argument("--destination", choices=(LEGACY, EXTRACTED), required=True)
    p.add_argument("--candidate-id", required=True)
    p.add_argument("--digest", required=True)
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--approval-preview", action="store_true")
    mode.add_argument("--approval-run", type=int)
    p.add_argument("--confirm")
    args = p.parse_args()
    candidate = RepositoryCandidate(args.sha, args.tree, args.version, f"0.2.{args.version}")
    require(candidate.candidate_id == args.candidate_id, "external_promotion_candidate_mismatch")
    require(args.artifact_dir == args.ledger.parent/"artifacts", "external_requires_canonical_artifacts")
    if args.approval_preview:
        canonical_lab_ledger(args.ledger)
        require(os.environ.get("GITHUB_SHA") == args.revision and args.confirm == APPROVE,
                "external_approval_workflow_unverified")
    else:
        canonical_ledger(args.ledger)
        require((args.approval_run is None and args.confirm is None) or
                (args.approval_run is not None and args.confirm == PUBLISH),
                "explicit_publication_authorization_required")
    # Execute only reviewed code, never a working tree with local alterations.
    require(subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip() == args.revision
            and not subprocess.check_output(["git", "status", "--porcelain"], text=True).strip(),
            "external_promotion_checkout_unverified")
    lock = None
    ledger = None
    try:
        if args.approval_run is not None:
            lock = os.open(args.ledger.parent/"coordinator.lock",
                           os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW, 0o600)
            st = os.fstat(lock)
            require(st.st_uid == os.getuid() and st.st_mode & 0o077 == 0,
                    "insecure_coordinator_lock")
            fcntl.flock(lock, fcntl.LOCK_EX|fcntl.LOCK_NB)
        ledger = CandidateLedger(args.ledger, read_only=args.approval_run is None)
        kw = dict(destination=args.destination, revision=args.revision,
                  artifact_dir=args.artifact_dir, gate=gate)
        if args.approval_run is None:
            result = preview(ledger, candidate, **kw)
            require(result["apk_sha256"] == args.digest, "approved_digest_mismatch")
        else:
            result = publish_exact(ledger, candidate, **kw, approval_run=args.approval_run,
                                   expected_digest=args.digest, confirm=args.confirm)
        print(json.dumps(result, sort_keys=True))
    finally:
        if ledger is not None: ledger.close()
        if lock is not None: os.close(lock)


def verify_tag(gate, plan, *, required):
    repo, tag = plan["destination"], tag_for(plan)
    rows = json.loads(gate.gh("api", f"repos/{repo}/git/matching-refs/tags/{tag}"))
    refs = [r for r in rows if r.get("ref") == "refs/tags/" + tag]
    require(len(refs) <= 1 and (refs or not required), "external_release_tag_missing")
    if refs:
        row = json.loads(gate.gh("api", f"repos/{repo}/commits/{tag}"))
        require(row["sha"] == plan["target_commit"], "external_release_tag_conflict")


def verify_download(gate, plan, release, *, draft):
    verify_release(plan, release, draft=draft)
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp)/"gway-remote.apk"
        if draft:
            import subprocess
            asset = release["assets"][0]
            with path.open("xb") as stream:
                subprocess.run(["gh", "api", f"repos/{plan['destination']}/releases/assets/{asset['id']}",
                                "-H", "Accept: application/octet-stream"],
                               stdout=stream, stderr=subprocess.PIPE, timeout=90, check=True)
        else:
            gate.gh("release", "download", tag_for(plan), "-R", plan["destination"],
                    "--pattern", "gway-remote.apk", "--dir", tmp)
        require(path.is_file() and not path.is_symlink()
                and hashlib.sha256(path.read_bytes()).hexdigest() == plan["apk_sha256"],
                "external_published_bytes_mismatch")


def publish_exact(ledger, candidate, *, destination, revision, artifact_dir, gate,
                  approval_run, expected_digest, confirm):
    require(confirm == PUBLISH, "explicit_publication_authorization_required")
    plan, match = preflight(ledger, candidate, destination, revision, artifact_dir, gate)
    require(expected_digest == plan["apk_sha256"], "approved_digest_mismatch")
    verify_approval(plan, gate, approval_run)
    plan = {**plan, "approval_run": approval_run}
    state = ledger.read(candidate.candidate_id)
    prior = state.get("approved")
    require(prior is None or prior == plan, "external_approval_conflict")
    require(state.get("accepted") in (None, plan), "external_acceptance_conflict")
    require(match is not None or prior is None or may_resume_before_draft(ledger, state, plan),
            "publication_intent_uncertain")
    # Validate the tag before recording intent; never replay uncertain creation.
    verify_tag(gate, plan, required=False)
    if match is not None:
        verify_release(plan, match, draft=match.get("draft") is True)
    ledger.record(candidate.candidate_id, "accepted", plan)
    ledger.record(candidate.candidate_id, "approved", plan)
    repo, tag = destination, tag_for(plan)
    def fresh(*, before_create=False):
        current, existing = preflight(ledger, candidate, destination, revision, artifact_dir, gate)
        if before_create:
            require(existing is None, "external_draft_appeared_before_create")
        require(current == {k:v for k,v in plan.items() if k != "approval_run"},
                "external_promotion_plan_changed")
        verify_approval(plan, gate, approval_run)
    def release_row():
        rows = [r for r in releases(gate, repo) if r["tag_name"] == tag]
        require(len(rows) == 1, "external_release_identity_unverified")
        rid = rows[0]["id"]
        row = json.loads(gate.gh("api", f"repos/{repo}/releases/{rid}"))
        require(row["id"] == rid, "external_release_identity_mismatch")
        return row
    if match is None:
        if prior is None:
            record_draft_intent(ledger, plan, DRAFT_READY)
        fresh(before_create=True)
        verify_no_draft_tag(gate, plan)
        apk = _private_artifact_dir(artifact_dir)/f"{candidate.candidate_id}.apk"
        with tempfile.TemporaryDirectory() as tmp:
            local = Path(tmp)/"gway-remote.apk"
            local.write_bytes(apk.read_bytes())
            require(hashlib.sha256(local.read_bytes()).hexdigest() == expected_digest,
                    "local_candidate_mismatch")
            record_draft_intent(ledger, plan, DRAFT_SEND)
            gate.gh("release", "create", tag, str(local), "-R", repo, "--draft",
                    "--target", plan["target_commit"], "--title", "GWay Android " + tag,
                    "--notes", release_notes(plan))
    row = release_row()
    rid = row["id"]
    require(match is None or match["id"] == rid, "external_release_identity_mismatch")
    if row.get("draft") is True:
        verify_download(gate, plan, row, draft=True)
        fresh()
        verify_tag(gate, plan, required=False)
        current = release_row()
        verify_release(plan, current, draft=True)
        require(current["id"] == rid and current["assets"][0]["id"] == row["assets"][0]["id"],
                "external_draft_changed_before_publication")
        gate.gh("api", f"repos/{repo}/releases/{rid}", "-X", "PATCH",
                "-F", "draft=false", "-f", "make_latest=true")
    row = release_row()
    require(row["id"] == rid, "external_release_identity_mismatch")
    verify_tag(gate, plan, required=True)
    verify_download(gate, plan, row, draft=False)
    latest = json.loads(gate.gh("api", f"repos/{repo}/releases/latest"))
    verify_release(plan, latest, draft=False)
    require(latest["id"] == row["id"], "latest_release_identity_mismatch")
    result = {**plan, "release_id": row["id"]}
    ledger.record(candidate.candidate_id, "published", result)
    return result


if __name__ == "__main__":
    main()
