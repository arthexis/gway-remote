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


def verified_archive(path, candidate, run_id, *, destination=None):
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
        if destination is not None:
            import shutil
            destination.mkdir(mode=0o700, parents=False, exist_ok=False)
            with archive.open(apk) as source, (destination / apk.filename).open("xb") as output:
                shutil.copyfileobj(source, output, 1024*1024)
            with (destination / manifest.filename).open("x") as output:
                json.dump(expected, output, sort_keys=True)

    return digest


def verified_unsigned_artifact(candidate, gate, run_id, artifact_id, *, destination=None):
    """Read exact successful artifact, without allocating or mutating the ledger."""
    from gway_remote.android_rc_contracts import successful_run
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
        digest = verified_archive(path, candidate, run_id, destination=destination)
    return digest


def reconcile_unsigned(ledger, candidate, gate, run_id, artifact_id):
    require(ledger.read(candidate.candidate_id).get("allocated") == asdict(candidate),
            "candidate_not_allocated")
    intent = ledger.db.execute("SELECT run_id,inputs FROM dispatch_intent WHERE candidate_id=? AND stage='built'",
                               (candidate.candidate_id,)).fetchone()
    require(intent is not None and intent[0] == run_id and json.loads(intent[1]) == build_inputs(candidate),
            "external_dispatch_intent_mismatch")
    digest = verified_unsigned_artifact(candidate, gate, run_id, artifact_id)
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


class SigningBackend:
    """Fixed trusted backend origin, with the existing hosted read credential."""
    REPO = "arthexis/gway-remote"
    REPOSITORY_ID = 1412159708

    @staticmethod
    def gh(*args):
        return subprocess.check_output(["gh", *args], text=True, timeout=90,
                                       stderr=subprocess.PIPE).strip()

    def api(self, path):
        return json.loads(self.gh("api", f"repos/{self.REPO}" + ("/" + path if path else "")))


def _tree_path(gate, revision, *parts):
    from gway_remote.android_release_candidate import SHA
    tree = gate.api(f"git/commits/{revision}")["tree"]["sha"]
    for part in parts:
        require(isinstance(tree, str) and SHA.fullmatch(tree), "invalid_compatibility_tree")
        row = gate.api(f"git/trees/{tree}")
        require(row.get("truncated") is False, "incomplete_compatibility_tree")
        matches = [r for r in row["tree"] if r.get("path") == part and r.get("type") == "tree"]
        require(len(matches) == 1, "compatibility_tree_missing")
        tree = matches[0]["sha"]
    require(isinstance(tree, str) and SHA.fullmatch(tree), "invalid_compatibility_tree")
    return tree


def require_unsigned_apk(path):
    """Reject APK signature markers independently of producer verification."""
    import re
    with zipfile.ZipFile(path) as archive:
        require("AndroidManifest.xml" in archive.namelist(), "invalid_apk_manifest")
        require(not any(re.fullmatch(r"META-INF/(?:[^/]+\.(?:SF|RSA|DSA|EC)|SIG-[^/]+)",
                                     name, re.IGNORECASE) for name in archive.namelist()),
                "unexpected_v1_signature")
        with path.open("rb") as stream:
            if archive.start_dir >= 16:
                stream.seek(archive.start_dir - 16)
                require(stream.read(16) != b"APK Sig Block 42", "unexpected_apk_signing_block")


def verify_signing_input(env, backend, external, destination):
    """Independent sign-only admission. Does not read signing secrets or a ledger."""
    from gway_remote.android_release_candidate import SHA
    from gway_remote.android_rc_contracts import protected_review_main
    required = ("EXPECTED_SHA", "WORKFLOW_SHA", "APPROVED_SOURCE", "APPROVED_WORKFLOW",
                "APPROVED_VERSION", "BUILD_RUN", "APPROVED_RUN", "ARTIFACT_ID", "APPROVED_ARTIFACT",
                "APPROVED_DIGEST", "APPROVED_SOURCE_TREE", "APPROVED_CANDIDATE_ID",
                "SOURCE_REPOSITORY", "APPROVED_REPOSITORY", "APPROVED_REPOSITORY_ID",
                "GITHUB_SHA", "GITHUB_REPOSITORY", "GITHUB_REPOSITORY_ID", "GITHUB_REF",
                "GITHUB_ACTOR", "GITHUB_TRIGGERING_ACTOR", "GITHUB_RUN_ATTEMPT", "ENABLED")
    require(all(isinstance(env.get(k), str) and env[k] for k in required), "external_signing_pins_missing")
    require(env["ENABLED"] == "true" and env.get("EXTERNAL_SIGNING_ENABLED") == "true"
            and env["SOURCE_REPOSITORY"] == env["APPROVED_REPOSITORY"] == EXTERNAL_REPOSITORY
            and env["APPROVED_REPOSITORY_ID"] == str(EXTERNAL_REPOSITORY_ID)
            and env["GITHUB_REPOSITORY"] == backend.REPO
            and env["GITHUB_REPOSITORY_ID"] == str(backend.REPOSITORY_ID)
            and env["GITHUB_REF"] == "refs/heads/main"
            and env["GITHUB_ACTOR"] == env["GITHUB_TRIGGERING_ACTOR"] == "arthexis"
            and env["GITHUB_RUN_ATTEMPT"] == "1", "external_signing_origin_not_admitted")
    require(env["EXPECTED_SHA"] == env["APPROVED_SOURCE"]
            and env["WORKFLOW_SHA"] == env["APPROVED_WORKFLOW"] == env["GITHUB_SHA"]
            and env.get("BUILD_WORKFLOW_SHA", "") == env["EXPECTED_SHA"]
            and SHA.fullmatch(env["WORKFLOW_SHA"])
            and HEX.fullmatch(env["APPROVED_DIGEST"]), "external_signing_revision_mismatch")
    for name in ("APPROVED_VERSION", "BUILD_RUN", "ARTIFACT_ID"):
        require(env[name].isascii() and env[name].isdigit() and env[name][0] != "0",
                "external_signing_numeric_pin_invalid")
    require(env["BUILD_RUN"] == env["APPROVED_RUN"] and env["ARTIFACT_ID"] == env["APPROVED_ARTIFACT"],
            "external_signing_artifact_pin_mismatch")
    c = RepositoryCandidate(env["EXPECTED_SHA"], env["APPROVED_SOURCE_TREE"],
                            int(env["APPROVED_VERSION"]), "0.2."+env["APPROVED_VERSION"])
    require(c.candidate_id == env["APPROVED_CANDIDATE_ID"], "external_signing_candidate_pin_mismatch")
    row = backend.api("")
    require(row.get("full_name") == backend.REPO and row.get("id") == backend.REPOSITORY_ID,
            "backend_repository_identity_mismatch")
    protected_review_main(backend, c, revision=env["WORKFLOW_SHA"])
    reviewed_source(external, c)
    # Initial extraction bridge only: exact audited application subtree.
    require(_tree_path(external, c.source_sha, "app") ==
            _tree_path(backend, env["WORKFLOW_SHA"], "android", "app"),
            "external_application_compatibility_unverified")
    release = backend.api("releases/latest")
    import re
    tag = re.fullmatch(r"android-v0[.]2[.]([1-9][0-9]*)", release.get("tag_name", ""))
    require(tag and release.get("draft") is False and release.get("prerelease") is False
            and c.version_code > int(tag.group(1)), "external_signing_version_floor_unverified")
    digest = verified_unsigned_artifact(c, external, int(env["BUILD_RUN"]), int(env["ARTIFACT_ID"]),
                                        destination=destination)
    require(digest == env["APPROVED_DIGEST"], "external_signing_unsigned_digest_mismatch")
    require_unsigned_apk(destination / "gway-remote-unsigned.apk")
    # Re-read mutable pointers after fetching the exact artifact, before any key access.
    require(backend.api("branches/main")["commit"]["sha"] == env["WORKFLOW_SHA"]
            and external.api("branches/main")["commit"]["sha"] == c.source_sha,
            "external_signing_main_moved")
    return c


if __name__ == "__main__":
    import os
    backend = SigningBackend()
    verify_signing_input(os.environ, backend, ExternalGate(backend),
                         Path(os.environ["RUNNER_TEMP"]) / "rc-input")
    print("External exact unsigned candidate verified")
