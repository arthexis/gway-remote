"""Repository-bound unsigned evidence in the existing candidate coordinator."""
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import zipfile

from gway_remote.android_release_candidate import (
    RepositoryCandidate, EXTERNAL_REPOSITORY, EXTERNAL_REPOSITORY_ID, HEX, require,
)

WORKFLOW = "android-release-candidate.yml"


def repository_matches(row):
    return (isinstance(row, dict) and row.get("full_name") == EXTERNAL_REPOSITORY
            and row.get("id") == EXTERNAL_REPOSITORY_ID)


class ExternalGate:
    """Only the reviewed, fixed repository may supply unsigned artifacts."""
    REPO = EXTERNAL_REPOSITORY
    OWNER = "arthexis"

    def __init__(self, base):
        self.base = base

    def api(self, path):
        return json.loads(self.base.gh("api", f"repos/{self.REPO}" + ("/" + path if path else "")))

    def verify_run_identity(self, run, workflow, run_id, event, sha=None):
        require(run.get("id") == run_id and repository_matches(run.get("repository"))
                and repository_matches(run.get("head_repository"))
                and run.get("path") == ".github/workflows/" + workflow
                and run.get("event") == event and (sha is None or run.get("head_sha") == sha)
                and (event != "workflow_dispatch" or run.get("head_branch") == "main"),
                "external_run_identity_mismatch")

    def create_run(self, workflow, **inputs):
        require(workflow == WORKFLOW, "external_workflow_not_admitted")
        import re
        out = subprocess.check_output(
            ["gh", "workflow", "run", workflow, "-R", self.REPO, "--ref", "main", "--json"],
            input=json.dumps(inputs), text=True, timeout=90).strip()
        match = re.fullmatch(r"https://github\.com/arthexis/gway-android/actions/runs/([1-9][0-9]*)", out)
        require(match is not None, "external_dispatch_uncertain")
        return int(match.group(1))

    def download_artifact(self, artifact_id, destination):
        with destination.open("xb") as stream:
            subprocess.run(["gh", "api", f"repos/{self.REPO}/actions/artifacts/{artifact_id}/zip"],
                           stdout=stream, stderr=subprocess.PIPE, timeout=90, check=True)


def build_inputs(candidate):
    require(type(candidate) is RepositoryCandidate, "external_candidate_required")
    return {"expected_sha": candidate.source_sha, "expected_tree": candidate.source_tree,
            "version_code": str(candidate.version_code), "candidate_id": candidate.candidate_id}


def reviewed_source(gate, candidate):
    from gway_remote.android_rc_contracts import protected_review_main, premerge_review
    require(repository_matches(gate.api("")), "external_repository_identity_mismatch")
    require(gate.api(f"git/commits/{candidate.source_sha}")["tree"]["sha"] == candidate.source_tree,
            "external_source_tree_mismatch")
    protected_review_main(gate, candidate)
    return premerge_review(gate, candidate)


def validate_built_evidence(allocated, candidate_id, evidence):
    c = RepositoryCandidate(**allocated)
    require(c.candidate_id == candidate_id, "external_candidate_identity_mismatch")
    require(set(evidence) == {"repository", "repository_id", "candidate_id", "run_id",
            "artifact_id", "unsigned_sha256", "workflow_sha"}
            and evidence["repository"] == c.repository and evidence["repository_id"] == c.repository_id
            and evidence["candidate_id"] == candidate_id and evidence["workflow_sha"] == c.source_sha
            and all(type(evidence[k]) is int and evidence[k] > 0 for k in ("run_id", "artifact_id"))
            and isinstance(evidence["unsigned_sha256"], str) and HEX.fullmatch(evidence["unsigned_sha256"]),
            "external_built_evidence_invalid")


def artifact_matches(row, candidate, run_id, artifact_id):
    run = row.get("workflow_run") or {}
    require(row.get("id") == artifact_id and row.get("name") == f"unsigned-release-candidate-{run_id}"
            and row.get("expired") is False and run.get("id") == run_id
            and run.get("repository_id") == run.get("head_repository_id") == candidate.repository_id
            and run.get("head_sha") == candidate.source_sha
            and run.get("head_branch") == "main", "external_artifact_identity_mismatch")


def verified_archive(path, candidate, run_id):
    """Read exactly the two bounded files from the immutable artifact ID."""
    require(path.is_file() and 0 < path.stat().st_size < 110*1024*1024, "external_archive_invalid")
    with zipfile.ZipFile(path) as archive:
        require(sorted(archive.namelist()) == ["gway-remote-unsigned.apk", "manifest.json"],
                "external_archive_members_invalid")
        apk = archive.getinfo("gway-remote-unsigned.apk")
        manifest = archive.getinfo("manifest.json")
        require(0 < apk.file_size < 104857600 and 0 < manifest.file_size < 65536,
                "external_archive_size_invalid")
        digest = hashlib.sha256()
        with archive.open(apk) as stream:
            for block in iter(lambda: stream.read(1024*1024), b""):
                digest.update(block)
        digest = digest.hexdigest()
        def unique(pairs):
            result = {}
            for key, value in pairs:
                require(key not in result, "duplicate_manifest_field")
                result[key] = value
            return result
        payload = json.loads(archive.read(manifest), object_pairs_hook=unique)
        expected = {**asdict(candidate), "candidate_id": candidate.candidate_id,
                    "build_workflow_sha": candidate.source_sha, "build_run_id": run_id,
                    "unsigned_sha256": digest}
        require(json.dumps(payload, sort_keys=True) == json.dumps(expected, sort_keys=True),
                "external_manifest_mismatch")
    return digest


def reconcile_unsigned(ledger, candidate, gate, run_id, artifact_id):
    from gway_remote.android_rc_contracts import successful_run
    require(ledger.read(candidate.candidate_id).get("allocated") == asdict(candidate),
            "candidate_not_allocated")
    intent = ledger.db.execute("SELECT run_id,inputs FROM dispatch_intent WHERE candidate_id=? AND stage='built'",
                               (candidate.candidate_id,)).fetchone()
    require(intent is not None and intent[0] == run_id and json.loads(intent[1]) == build_inputs(candidate),
            "external_dispatch_intent_mismatch")
    successful_run(gate, WORKFLOW, run_id, candidate.source_sha, "build")
    listing = gate.api(f"actions/runs/{run_id}/artifacts?per_page=100")
    rows = listing["artifacts"]
    require(listing.get("total_count") == len(rows) and len(rows) == 1, "external_artifact_listing_invalid")
    artifact_matches(rows[0], candidate, run_id, artifact_id)
    meta = gate.api(f"actions/artifacts/{artifact_id}")
    artifact_matches(meta, candidate, run_id, artifact_id)
    size = meta.get("size_in_bytes")
    require(type(size) is int and 0 < size < 110*1024*1024, "external_archive_size_invalid")
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "artifact.zip"
        gate.download_artifact(artifact_id, path)
        require(path.stat().st_size == size, "external_archive_size_mismatch")
        remote_digest = meta.get("digest")
        if remote_digest is not None:
            require(remote_digest == "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest(),
                    "external_archive_digest_mismatch")
        digest = verified_archive(path, candidate, run_id)
    evidence = {"repository": candidate.repository, "repository_id": candidate.repository_id,
                "candidate_id": candidate.candidate_id, "run_id": run_id, "artifact_id": artifact_id,
                "unsigned_sha256": digest, "workflow_sha": candidate.source_sha}
    ledger.record(candidate.candidate_id, "built", evidence)
    return evidence


def advance_unsigned(ledger, candidate, gate, *, adopt_run=None):
    """One bounded coordinator tick; never signs or publishes."""
    from gway_remote.android_rc_coordinator import read_intent, verified_run, list_runs, outcome
    require(ledger.read(candidate.candidate_id).get("allocated") == asdict(candidate),
            "candidate_not_allocated")
    reviewed_source(gate, candidate)
    inputs = build_inputs(candidate)
    prior = read_intent(ledger, candidate, "built")
    if adopt_run is not None:
        require(prior is not None and prior[0] in (None, adopt_run) and prior[1] == inputs,
                "external_adoption_requires_existing_intent")
        require(type(adopt_run) is int and adopt_run > 0, "invalid_run_id")
        expected_title = f"Android RC build {candidate.source_sha} version {candidate.version_code}"
        rows = [r for r in list_runs(gate, WORKFLOW, candidate.source_sha)
                if r.get("display_title") == expected_title]
        require(len(rows) == 1 and rows[0].get("id") == adopt_run,
                "external_adoption_ambiguous")
        verified_run(gate, WORKFLOW, adopt_run, candidate.source_sha)
        ledger.bind_dispatch(candidate.candidate_id, "built", adopt_run)
        prior = (adopt_run, inputs)
    if prior is None:
        require(not list_runs(gate, WORKFLOW, candidate.source_sha),
                "existing_external_run_requires_reconciliation")
        require(gate.api("variables/ANDROID_RC_EXTERNAL_BUILD_ENABLED").get("value") == "true",
                "external_build_disabled")
        created, run_id = ledger.claim_dispatch(candidate.candidate_id, "built", inputs)
        if created:
            run_id = gate.create_run(WORKFLOW, **inputs)
            ledger.bind_dispatch(candidate.candidate_id, "built", run_id)
    else:
        run_id, pinned = prior
        require(pinned == inputs, "external_dispatch_intent_mismatch")
    require(run_id is not None, "dispatch_uncertain_reconcile_before_retry")
    run = verified_run(gate, WORKFLOW, run_id, candidate.source_sha)
    require(run.get("display_title") == f"Android RC build {candidate.source_sha} version {candidate.version_code}",
            "external_run_title_mismatch")
    if run["status"] != "completed":
        return outcome("waiting", stage="built", run_id=run_id)
    require(run.get("conclusion") == "success", "external_build_failed_review_before_retry")
    rows = gate.api(f"actions/runs/{run_id}/artifacts?per_page=100")
    require(rows.get("total_count") == len(rows["artifacts"]) == 1, "external_artifact_listing_invalid")
    evidence = reconcile_unsigned(ledger, candidate, gate, run_id, rows["artifacts"][0]["id"])
    return outcome("unsigned_verified_signer_not_admitted", evidence=evidence)


def canonical_ledger(path):
    """Use the existing private state directory, never another allocation DB."""
    import os
    import socket
    from gway_remote import android_release_gate as gate
    expected = Path.home() / ".local/state/gway-android-rc/ledger.sqlite"
    require(path == expected and path.is_file() and not path.is_symlink()
            and not path.parent.is_symlink()
            and all(p.stat().st_uid == os.getuid() and p.stat().st_mode & 0o077 == 0
                    for p in (path, path.parent)), "external_requires_canonical_ledger")
    require(socket.gethostname().split(".")[0] == "gway-001"
            and gate.gh("api", "user", "--jq", ".login") == gate.OWNER,
            "coordinator_owner_unverified")
