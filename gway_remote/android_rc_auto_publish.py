"""Owner-dispatched continuation of the existing exact-artifact publisher.

The prepare worker has exited before dispatch; the promotion worker owns all
publication mutations and the existing coordinator lock. A hosted observer
only checks the exact run and public metadata.
"""
import argparse
import fcntl
import os
from pathlib import Path

from gway_remote import android_release_gate as gate
from gway_remote.android_release_candidate import Candidate, CandidateLedger, SHA, require
from gway_remote.android_rc_coordinator import (
    setup, tracked, reserve, bind, verified_run, list_runs, historical,
)
from gway_remote.android_rc_promotion import (
    PUBLISH_WORKFLOW, OWNER_CONFIRM, promotion_plan,
)
from gway_remote.android_rc_split import observe

MODE = "PREPARE_AND_PUBLISH_APK"
PARENTS = {
    "android-release-candidate-coordinate.yml": "Coordinate Android RC",
    "android-release-candidate-coordinate-split.yml": "Coordinate split Android RC",
}
STAGE = "owner-promotion"


def authorize_parent(adapter, candidate, revision, parent_run):
    row = adapter.api(f"actions/runs/{parent_run}")
    path = row.get("path", "")
    require(path.startswith(".github/workflows/"), "auto_publish_parent_unknown")
    workflow = path.removeprefix(".github/workflows/")
    require(workflow in PARENTS, "auto_publish_parent_unknown")
    row = verified_run(adapter, workflow, parent_run, revision, run=row)
    require(row["status"] == "in_progress"
            and row.get("display_title") == f"{PARENTS[workflow]} {candidate.version_code} {MODE}",
            "auto_publish_owner_mode_required")
    require(adapter.api("branches/main")["commit"]["sha"] == revision,
            "auto_publish_main_moved")


def dispatch(ledger, candidate, adapter, artifact_dir, *, revision, parent_run):
    """Reserve once, dispatch once; never manufacture approval or retry failure."""
    authorize_parent(adapter, candidate, revision, parent_run)
    state = ledger.read(candidate.candidate_id)
    require("review_ready" in state and "signed" in state,
            "auto_publish_review_not_ready")
    if "published" in state:
        result = historical(ledger, candidate, adapter, artifact_dir)
        require(result and result["status"] == "published_verified",
                "auto_publish_historical_unverified")
        return {"status": "published", "run_id": "", "digest": "", "sign_run": ""}
    sign_run = state["signed"]["run_id"]
    plan = promotion_plan(ledger, candidate, revision=revision, acceptance_run=None,
                          artifact_dir=artifact_dir, gate=adapter, review_sign_run=sign_run)
    digest = plan["apk_sha256"]
    require(digest == state["signed"]["apk_sha256"], "auto_publish_digest_mismatch")
    title = f"Promote RC {candidate.version_code} {digest} owner-review {sign_run}"
    inputs = {"source_sha": candidate.source_sha, "source_tree": candidate.source_tree,
              "version_code": str(candidate.version_code), "apk_sha256": digest,
              "review_sign_run": str(sign_run), "acceptance_run": "0",
              "confirmation": OWNER_CONFIRM}
    spec = {"workflow": PUBLISH_WORKFLOW, "revision": revision, "inputs": inputs}
    old = tracked(ledger, candidate, STAGE)
    if old:
        require(old[0] == spec, "auto_publish_intent_conflict")
        run_id = old[1]
        require(run_id is not None, "auto_publish_dispatch_uncertain")
    else:
        matches = [r for r in list_runs(adapter, PUBLISH_WORKFLOW, revision)
                   if r.get("display_title") == title]
        require(len(matches) <= 1, "auto_publish_ambiguous_runs")
        run_id = matches[0]["id"] if matches else None
        if "approved" in state:
            require(run_id == state["approved"].get("approval_run"),
                    "auto_publish_existing_approval_unreconciled")
        if run_id is not None:
            verified_run(adapter, PUBLISH_WORKFLOW, run_id, revision)
        created, run_id = reserve(ledger, candidate, STAGE, spec, run_id)
        if created and run_id is None:
            require(adapter.api("branches/main")["commit"]["sha"] == revision,
                    "auto_publish_main_moved")
            run_id = adapter.create_run(PUBLISH_WORKFLOW, **inputs)
            bind(ledger, candidate, STAGE, spec, run_id)
            adapter.await_dispatch_visibility(PUBLISH_WORKFLOW, run_id, revision)
    run = verified_run(adapter, PUBLISH_WORKFLOW, run_id, revision)
    # GitHub can expose a newly created run before its input-derived display
    # title has settled. The exact run ID is already durably bound to the
    # authorized inputs, and verified_run checks workflow/revision/owner.
    # Do not hold the local runner waiting for the title: the hosted observer
    # checks the exact final title after completion, and the promotion job
    # independently requires the exact title before mutating a release.
    if run["status"] == "completed":
        require(run.get("display_title") == title, "auto_publish_run_title_mismatch")
        require(run.get("conclusion") == "success",
                "auto_publish_failed_review_before_retry")
    return {"status": "publishing", "run_id": str(run_id), "digest": digest,
            "sign_run": str(sign_run)}


def verify_publication(candidate, revision, run_id, digest, sign_run, *, adapter=gate,
                       observer=observe):
    """The promotion job independently verifies downloaded APK bytes/certificate."""
    require(observer("published", run_id) == "success", "auto_publish_promotion_failed")
    row = verified_run(adapter, PUBLISH_WORKFLOW, run_id, revision)
    require(row["status"] == "completed" and row.get("conclusion") == "success"
            and row.get("display_title") ==
            f"Promote RC {candidate.version_code} {digest} owner-review {sign_run}",
            "auto_publish_run_unverified")
    release = adapter.api("releases/latest")
    from types import SimpleNamespace
    from gway_remote.android_rc_promotion import verify_release_asset
    verify_release_asset(SimpleNamespace(candidate=candidate, apk_sha256=digest),
                         release, draft=False, acceptance_run=None, review_sign_run=sign_run)
    require(adapter.api("commits/" + release["tag_name"])["sha"] == candidate.source_sha,
            "auto_publish_tag_mismatch")
    return release["tag_name"]


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=("dispatch", "verify"))
    for name in ("sha", "tree", "revision"):
        p.add_argument("--" + name, required=True)
    p.add_argument("--version", required=True, type=int)
    p.add_argument("--parent-run", type=int)
    p.add_argument("--run-id", type=int)
    p.add_argument("--digest")
    p.add_argument("--sign-run", type=int)
    p.add_argument("--output")
    a = p.parse_args()
    candidate = Candidate(a.sha, a.tree, a.version, f"0.2.{a.version}")
    require(SHA.fullmatch(a.revision), "invalid_publication_revision")
    if a.action == "verify":
        require(a.run_id and a.sign_run and a.digest
                and len(a.digest) == 64 and all(c in "0123456789abcdef" for c in a.digest),
                "invalid_publication_evidence")
        print(verify_publication(candidate, a.revision, a.run_id, a.digest, a.sign_run))
        return
    import socket
    require(a.parent_run and a.output and socket.gethostname().split(".")[0] == "gway-001"
            and gate.gh("api", "user", "--jq", ".login") == gate.OWNER,
            "auto_publish_owner_host_required")
    state = Path.home() / ".local/state/gway-android-rc"
    ledger_path = state / "ledger.sqlite"
    require(state.is_dir() and not state.is_symlink() and state.stat().st_uid == os.getuid()
            and state.stat().st_mode & 0o077 == 0 and ledger_path.is_file()
            and not ledger_path.is_symlink() and ledger_path.stat().st_uid == os.getuid()
            and ledger_path.stat().st_mode & 0o077 == 0, "insecure_ledger_path")
    os.umask(0o077)
    fd = os.open(state / "coordinator.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        st = os.fstat(fd)
        require(st.st_uid == os.getuid() and st.st_mode & 0o077 == 0, "insecure_coordinator_lock")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        ledger = CandidateLedger(ledger_path)
        try:
            setup(ledger)
            result = dispatch(ledger, candidate, gate, state / "artifacts",
                              revision=a.revision, parent_run=a.parent_run)
        finally:
            ledger.close()
    finally:
        os.close(fd)
    with open(a.output, "a", encoding="utf-8") as stream:
        for key, value in result.items():
            stream.write(f"{key}={value}\n")


if __name__ == "__main__":
    main()
