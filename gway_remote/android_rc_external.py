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


def require_external_build_enabled(gate):
    """Read the actual GitHub Actions repository variable; fail closed."""
    row = gate.api("actions/variables/ANDROID_RC_EXTERNAL_BUILD_ENABLED")
    require(row.get("name") == "ANDROID_RC_EXTERNAL_BUILD_ENABLED"
            and row.get("value") == "true", "external_build_disabled")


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
        require_external_build_enabled(gate)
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


# Last release that required a mirrored app directory in Remote. Historical
# sign/install/publish checks keep comparing the two trees at their original SHAs.
LAST_MIRRORED_VERSION = 823
# Production build inputs at Android 19007d4 (825+). App code and UI resources
# are independently reviewed on protected Android main, bound by the approved
# candidate's root tree, artifact ID and digest. Policy changes require review here.
DELIVERY_INPUTS = {
    ".github/workflows/android-release-candidate.yml": "14e85079885abe020e94fc09d631f8fd5ebfe182",
    "scripts/rc_manifest.py": "3a1eee4497bab2fbd7c75d72b18c5ddcb0556a4a",
    "app/build.gradle.kts": "cad8302dd69dc399c040ca1ccf4846758ada5601",
    "app/src/main/AndroidManifest.xml": "31cc2112d8b12c709fe1acb3aa117ad9dc004e7a",
    "build.gradle.kts": "1b4481acf060315324230e9286ded1ced3deaaf4",
    "settings.gradle.kts": "6d42cd75af01c64a1ddadaa44df37132e3a6fe09",
    "gradle.properties": "a972a66cb3735b539e473c5e93f835a55713c0e3",
}


# b9fe1a6 shipped the reader before the NFC launch alias was introduced.
DELIVERY_INPUTS_824 = {
    **DELIVERY_INPUTS,
    "app/src/main/AndroidManifest.xml": "63e734ea42667e64c7ca162d92c323dc71d6484d",
}


def require_delivery_inputs(external, candidate, backend, revision):
    """Only called after reviewed_source verifies the exact protected commit and tree."""
    if candidate.version_code <= LAST_MIRRORED_VERSION:
        require(_tree_path(external, candidate.source_sha, "app") ==
                _tree_path(backend, revision, "android", "app"),
                "external_application_compatibility_unverified")
        return
    pins = DELIVERY_INPUTS_824 if candidate.version_code == 824 else DELIVERY_INPUTS
    root = candidate.source_tree
    listing = external.api(f"git/trees/{root}?recursive=1")
    require(listing.get("truncated") is False and listing.get("sha") == root
            and isinstance(listing.get("tree"), list), "external_delivery_tree_unverified")
    seen = set()
    for entry in listing["tree"]:
        path = entry["path"]
        require(path not in seen, "external_duplicate_path")
        seen.add(path)
        if entry.get("type") == "tree" and entry.get("mode") == "040000":
            continue
        require(entry.get("type") == "blob" and entry.get("mode") in ("100644", "100755"),
                "external_delivery_entry_invalid")
        if path in pins:
            require(entry["mode"] == "100644" and entry.get("sha") == pins[path],
                    "external_delivery_input_changed")
        else:
            require(not (path.endswith((".gradle", ".gradle.kts", "/gradle.properties",
                                        "/AndroidManifest.xml", ".versions.toml"))
                         or path.startswith(("buildSrc/", "build-logic/", "app/src/release/"))),
                    "external_delivery_input_unreviewed")
    require(pins.keys() <= {e["path"] for e in listing["tree"] if e["type"] == "blob"},
            "external_delivery_input_missing")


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
    require_delivery_inputs(external, c, backend, env["WORKFLOW_SHA"])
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


SIGN_WORKFLOW = "android-release-candidate-sign.yml"


def signing_inputs(candidate, built, revision):
    from gway_remote.android_release_candidate import SHA
    validate_built_evidence(asdict(candidate), candidate.candidate_id, built)
    require(isinstance(revision, str) and SHA.fullmatch(revision), "invalid_signing_revision")
    return {"source_repository": candidate.repository, "expected_sha": candidate.source_sha,
            "build_workflow_sha": candidate.source_sha, "workflow_sha": revision,
            "build_run_id": str(built["run_id"]), "artifact_id": str(built["artifact_id"])}


def external_signing_pins(candidate, built, revision):
    from gway_remote.android_rc_coordinator import signing_pins
    signing_inputs(candidate, built, revision)
    return {**signing_pins(candidate, built, revision),
            "RC_APPROVED_SOURCE_REPOSITORY": candidate.repository,
            "RC_APPROVED_REPOSITORY_ID": str(candidate.repository_id),
            "RC_APPROVED_SOURCE_TREE": candidate.source_tree,
            "RC_APPROVED_CANDIDATE_ID": candidate.candidate_id}


def validate_signed_evidence(candidate, built, evidence, inputs):
    require(inputs == signing_inputs(candidate, built, inputs.get("workflow_sha")),
            "external_signing_intent_mismatch")
    require(set(evidence) == {"repository", "repository_id", "candidate_id", "run_id",
            "artifact_id", "apk_sha256", "certificate_sha256", "workflow_sha",
            "unsigned_artifact_id", "unsigned_sha256", "build_run_id", "signing_repository_id"}
            and evidence["repository"] == candidate.repository
            and evidence["repository_id"] == candidate.repository_id
            and evidence["candidate_id"] == candidate.candidate_id
            and evidence["signing_repository_id"] == SigningBackend.REPOSITORY_ID
            and evidence["workflow_sha"] == inputs["workflow_sha"]
            and evidence["unsigned_artifact_id"] == built["artifact_id"]
            and evidence["unsigned_sha256"] == built["unsigned_sha256"]
            and evidence["build_run_id"] == built["run_id"]
            and all(type(evidence[k]) is int and evidence[k] > 0 for k in ("run_id", "artifact_id"))
            and all(isinstance(evidence[k], str) and HEX.fullmatch(evidence[k])
                    for k in ("apk_sha256", "certificate_sha256")), "external_signed_evidence_invalid")


def verify_signed_archive(path, candidate, built, revision, run_id, artifact_id,
                          certificate, output, inspect_certificate):
    """Exact signed manifest and APK, retaining both repository identities."""
    require(path.is_file() and 0 < path.stat().st_size < 110*1024*1024, "signed_archive_invalid")
    with zipfile.ZipFile(path) as archive:
        require(sorted(archive.namelist()) == ["gway-remote.apk", "manifest.json"],
                "signed_archive_members_invalid")
        apk = archive.getinfo("gway-remote.apk")
        manifest = archive.getinfo("manifest.json")
        require(0 < apk.file_size < 104857600 and 0 < manifest.file_size < 65536,
                "signed_archive_size_invalid")
        def unique(pairs):
            result = {}
            for key, value in pairs:
                require(key not in result, "duplicate_manifest_field")
                result[key] = value
            return result
        payload = json.loads(archive.read(manifest), object_pairs_hook=unique)
        import shutil
        with archive.open(apk) as source, output.open("xb") as dest:
            shutil.copyfileobj(source, dest, 1024*1024)
    digest = hashlib.sha256(output.read_bytes()).hexdigest()
    expected = {**asdict(candidate), "candidate_id": candidate.candidate_id,
                "build_workflow_sha": candidate.source_sha, "build_run_id": built["run_id"],
                "unsigned_sha256": built["unsigned_sha256"], "apk_sha256": digest,
                "certificate_sha256": certificate, "signing_workflow_sha": revision,
                "unsigned_artifact_id": built["artifact_id"], "signing_run_id": run_id}
    require(json.dumps(payload, sort_keys=True) == json.dumps(expected, sort_keys=True),
            "external_signed_manifest_mismatch")
    require(inspect_certificate(output) == certificate, "certificate_mismatch")
    evidence = {"repository": candidate.repository, "repository_id": candidate.repository_id,
                "candidate_id": candidate.candidate_id, "run_id": run_id, "artifact_id": artifact_id,
                "apk_sha256": digest, "certificate_sha256": certificate, "workflow_sha": revision,
                "unsigned_artifact_id": built["artifact_id"], "unsigned_sha256": built["unsigned_sha256"],
                "build_run_id": built["run_id"], "signing_repository_id": SigningBackend.REPOSITORY_ID}
    validate_signed_evidence(candidate, built, evidence, signing_inputs(candidate, built, revision))
    return evidence


def reconcile_signed(ledger, candidate, backend, artifact_dir, *, revision, run_id, certificate):
    """Accept only the bound, successful protected signer run and its exact bytes."""
    from gway_remote.android_rc_contracts import successful_run
    from gway_remote.android_rc_coordinator import read_intent
    from gway_remote.android_release_candidate import persist_private_apk
    from gway_remote.android_canary_certificate import certificate_sha256
    state = ledger.read(candidate.candidate_id)
    built = state.get("built", {})
    inputs = signing_inputs(candidate, built, revision)
    require(state.get("allocated") == asdict(candidate)
            and read_intent(ledger, candidate, "signed") == (run_id, inputs),
            "external_signing_intent_mismatch")
    require(isinstance(certificate, str) and HEX.fullmatch(certificate), "certificate_mismatch")
    run = backend.api(f"actions/runs/{run_id}")
    for origin in ("repository", "head_repository"):
        require(run.get(origin, {}).get("id") == SigningBackend.REPOSITORY_ID
                and run[origin].get("full_name") == SigningBackend.REPO, "signer_origin_mismatch")
    successful_run(backend, SIGN_WORKFLOW, run_id, revision, "sign", run=run)
    listing = backend.api(f"actions/runs/{run_id}/artifacts?per_page=100")
    require(listing.get("total_count") == len(listing["artifacts"]) == 1, "signed_artifact_listing_invalid")
    row = listing["artifacts"][0]
    artifact_id = row["id"]
    require(type(artifact_id) is int and artifact_id > 0, "signed_artifact_identity_invalid")
    def check(meta):
        ref = meta.get("workflow_run") or {}
        require(meta.get("id") == artifact_id and meta.get("name") == f"signed-release-candidate-{run_id}"
                and meta.get("expired") is False and ref.get("id") == run_id
                and ref.get("repository_id") == ref.get("head_repository_id") == SigningBackend.REPOSITORY_ID
                and ref.get("head_sha") == revision and ref.get("head_branch") == "main",
                "signed_artifact_identity_invalid")
    check(row)
    meta = backend.api(f"actions/artifacts/{artifact_id}")
    check(meta)
    size = meta.get("size_in_bytes")
    require(type(size) is int and 0 < size < 110*1024*1024, "signed_archive_size_invalid")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        path = root/"artifact.zip"
        with path.open("xb") as output:
            subprocess.run(["gh","api",f"repos/{SigningBackend.REPO}/actions/artifacts/{artifact_id}/zip"],
                           stdout=output, stderr=subprocess.PIPE, check=True, timeout=90)
        require(path.stat().st_size == size, "signed_archive_size_mismatch")
        if meta.get("digest") is not None:
            require(meta["digest"] == "sha256:"+hashlib.sha256(path.read_bytes()).hexdigest(),
                    "signed_archive_digest_mismatch")
        evidence = verify_signed_archive(path, candidate, built, revision, run_id, artifact_id,
                                         certificate, root/"gway-remote.apk", certificate_sha256)
        persist_private_apk(root/"gway-remote.apk", artifact_dir, candidate.candidate_id, evidence["apk_sha256"])
    ledger.record(candidate.candidate_id, "signed", evidence)
    return evidence


def advance_signed(ledger, candidate, backend, artifact_dir, *, revision):
    """Explicit continuation; no automatic grant writes, install or publication."""
    from gway_remote.android_rc_coordinator import read_intent, verified_run, outcome, signing_snapshot, ACTIVE, list_runs
    from gway_remote.android_rc_contracts import protected_review_main
    state = ledger.read(candidate.candidate_id)
    require(state.get("allocated") == asdict(candidate), "candidate_not_allocated")
    built = state.get("built", {})
    inputs = signing_inputs(candidate, built, revision)
    prior = read_intent(ledger, candidate, "signed")
    cert_pin = "RC_PRODUCTION_CERT_SHA256"
    if "signed" in state:
        require(prior is not None and prior[0] == state["signed"]["run_id"] and prior[1] == inputs,
                "external_signing_intent_mismatch")
        validate_signed_evidence(candidate, built, state["signed"], inputs)
        return outcome("external_signed_install_pending", evidence=state["signed"])
    if prior is None:
        pins = external_signing_pins(candidate, built, revision)
        switches = {"ANDROID_RC_SIGNING_ENABLED": "true", "ANDROID_RC_EXTERNAL_SIGNING_ENABLED": "true"}
        values = signing_snapshot(backend, set(pins)|set(switches)|{cert_pin})
        require(all(values.get(k)==v for k,v in {**pins,**switches}.items())
                and HEX.fullmatch(values.get(cert_pin,"")), "external_signing_grant_unverified")
        require(ledger.db.execute("SELECT MAX(version) FROM candidate").fetchone()[0] == candidate.version_code,
                "external_candidate_superseded")
        protected_review_main(backend, candidate, revision=revision)
        external = ExternalGate(backend)
        reviewed_source(external, candidate)
        require_delivery_inputs(external, candidate, backend, revision)
        for status in sorted(ACTIVE):
            rows = backend.api(f"actions/workflows/{SIGN_WORKFLOW}/runs?status={status}&per_page=100")
            require(rows.get("total_count")==0 and rows.get("workflow_runs")==[],
                    "another_signing_run_active")
        require(not list_runs(backend, SIGN_WORKFLOW, revision), "existing_sign_run_requires_reconciliation")
        created, run_id = ledger.claim_dispatch(candidate.candidate_id, "signed", inputs)
        if created:
            run_id = backend.create_run(SIGN_WORKFLOW, **inputs)
            ledger.bind_dispatch(candidate.candidate_id, "signed", run_id)
    else:
        run_id, pinned = prior
        require(pinned == inputs, "external_signing_intent_mismatch")
    require(run_id is not None, "dispatch_uncertain_reconcile_before_retry")
    run = verified_run(backend, SIGN_WORKFLOW, run_id, revision)
    if run["status"] != "completed":
        return outcome("waiting", stage="signed", run_id=run_id)
    require(run.get("conclusion") == "success", "external_signing_failed_review_before_retry")
    certificate = signing_snapshot(backend, {cert_pin}).get(cert_pin)
    evidence = reconcile_signed(ledger, candidate, backend, artifact_dir, revision=revision,
                                run_id=run_id, certificate=certificate)
    return outcome("external_signed_install_pending", evidence=evidence)


def advance_install(ledger, candidate, gate, artifact_dir, *, revision, adopt=None):
    """Existing coordinator/hardware lane; terminal credential receipt, not publication."""
    from gway_remote.android_rc_coordinator import (setup, workflow_step, read_intent,
        tracked, outcome, local_artifact, INSTALL)
    state = ledger.read(candidate.candidate_id)
    signed = state.get("signed", {})
    expected = install_inputs(candidate, signed, revision, ledger=ledger)
    floor = validate_external_install_revision(ledger, candidate, gate, revision)
    candidate.require_newer_than(floor, 0)
    require(ledger.db.execute("SELECT MAX(version) FROM candidate").fetchone()[0] == candidate.version_code,
            "external_candidate_superseded")
    artifact = local_artifact(ledger, candidate, artifact_dir)
    setup(ledger)
    inner = read_intent(ledger, candidate, "installed")
    outer = tracked(ledger, candidate, "install")
    if inner is not None:
        require(inner[0] is not None and inner[1] == expected
                and (outer is None or outer[1] == inner[0])
                and adopt in (None, inner[0]), "installation_uncertain_reconcile_before_retry")
        adopt = inner[0]
    inputs = {"source_repository": candidate.repository, "source_sha": candidate.source_sha,
              "source_tree": candidate.source_tree, "version_code": str(candidate.version_code),
              "workflow_sha": revision, "mode": "install", "artifact_id": str(artifact.artifact_id),
              "apk_sha256": artifact.apk_sha256, "certificate_sha256": artifact.certificate_sha256}
    title = f"Android RC install version {candidate.version_code} artifact {artifact.artifact_id} from {candidate.repository}"
    run, wait = workflow_step(ledger, candidate, gate, "install", INSTALL, revision,
                              inputs, adopt=adopt, title=title)
    if wait:
        return wait
    state = ledger.read(candidate.candidate_id)
    receipt = state.get("installed", {})
    require(read_intent(ledger, candidate, "installed") == (run, expected)
            and receipt.get("install_run_id") == run, "install_receipt_missing")
    validate_external_install(ledger, candidate, receipt, expected)
    health = ledger.read_upgrade_health(candidate.candidate_id)
    require(health is not None and health == ledger._upgrade_health_evidence(candidate,
            run_id=run, post_authenticated=health.get("authenticated_after")), "upgrade_health_unverified_reconcile")
    return outcome("external_authenticated_upgrade_verified", install_run_id=run,
                   evidence=receipt, upgrade_health=health)


def canonical_lab_ledger(path):
    """Hardware lane uses its existing hosted token, not an operator login."""
    import os
    import socket
    expected = Path.home() / ".local/state/gway-android-rc/ledger.sqlite"
    require(path == expected and path.is_file() and not path.is_symlink()
            and not path.parent.is_symlink()
            and all(p.stat().st_uid == os.getuid() and p.stat().st_mode & 0o077 == 0
                    for p in (path, path.parent)), "external_requires_canonical_ledger")
    require(socket.gethostname().split(".")[0] == "gway-001"
            and os.environ.get("GITHUB_REPOSITORY") == SigningBackend.REPO
            and os.environ.get("GITHUB_REPOSITORY_ID") == str(SigningBackend.REPOSITORY_ID)
            and os.environ.get("GITHUB_REF") == "refs/heads/main"
            and os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
            and os.environ.get("GITHUB_ACTOR") == os.environ.get("GITHUB_TRIGGERING_ACTOR") == "arthexis"
            and os.environ.get("GITHUB_RUN_ATTEMPT") == "1", "external_lab_origin_unverified")


def install_inputs(candidate, signed, revision, *, ledger=None):
    if ledger is not None and revision != signed.get("workflow_sha"):
        from gway_remote.android_rc_observation import verified_observation, observation_id
        event = verified_observation(ledger, candidate, revision)
        require(signed == ledger.read(candidate.candidate_id)["signed"], "signature_record_mismatch")
        original = install_inputs(candidate, signed, signed["workflow_sha"])
        return dict(original, workflow_sha=revision, signing_revision=signed["workflow_sha"],
                    observation_id=observation_id(event))
    from gway_remote.android_release_candidate import SHA
    require(isinstance(revision, str) and SHA.fullmatch(revision)
            and signed.get("candidate_id") == candidate.candidate_id
            and signed.get("workflow_sha") == revision
            and type(signed.get("artifact_id")) is int and signed["artifact_id"] > 0
            and isinstance(signed.get("apk_sha256"), str) and HEX.fullmatch(signed["apk_sha256"]),
            "external_install_identity_mismatch")
    return {"workflow_sha": revision, "artifact_id": signed["artifact_id"],
            "apk_sha256": signed["apk_sha256"], "source_repository": candidate.repository,
            "source_repository_id": candidate.repository_id, "candidate_id": candidate.candidate_id,
            "signing_run_id": signed["run_id"]}


def validate_external_install(ledger, candidate, receipt, inputs):
    state = ledger.read(candidate.candidate_id)
    signed = state.get("signed", {})
    require(inputs == install_inputs(candidate, signed, inputs.get("workflow_sha"), ledger=ledger),
            "external_install_intent_mismatch")
    before, after = receipt.get("installed_before", {}), receipt.get("installed_after", {})
    require(receipt.get("source_repository") == candidate.repository
            and receipt.get("source_repository_id") == candidate.repository_id
            and receipt.get("signing_run_id") == signed["run_id"]
            and receipt.get("candidate_id") == candidate.candidate_id
            and receipt.get("device") == "gway-001" and receipt.get("status") == "installed"
            and receipt.get("operation") == "incremental_update"
            and receipt.get("credential_before") is True
            and receipt.get("installation_without_verified_auth") is False
            and receipt.get("canary_path_unchanged") is True
            and receipt.get("artifact_id") == signed["artifact_id"]
            and receipt.get("apk_sha256") == after.get("apk_sha256") == signed["apk_sha256"]
            and receipt.get("certificate_sha256") == after.get("certificate_sha256") == signed["certificate_sha256"]
            and after.get("package") == candidate.package
            and after.get("version_code") == candidate.version_code,
            "external_install_receipt_invalid")
    baseline = upgrade_bridge_plan(ledger, candidate, installed={**before, "device": "gway-001"},
                                   published_version=0, executor=inputs["workflow_sha"])
    if "observation_id" in inputs:
        require(receipt.get("observation_id") == inputs["observation_id"]
                and receipt.get("executor") == inputs["workflow_sha"]
                and receipt.get("signing_revision") == inputs["signing_revision"],
                "observation_receipt_mismatch")
    require(receipt.get("baseline_candidate_id") == baseline["baseline_candidate_id"],
            "external_install_baseline_mismatch")


def validate_external_install_revision(ledger, candidate, gate, revision):
    from gway_remote.android_rc_contracts import protected_review_main
    from gway_remote.android_rc_coordinator import read_intent
    state = ledger.read(candidate.candidate_id)
    signed = state.get("signed", {})
    install_inputs(candidate, signed, revision, ledger=ledger)
    prior = read_intent(ledger, candidate, "signed")
    require(prior is not None and prior[0] == signed.get("run_id"), "external_signing_intent_mismatch")
    validate_signed_evidence(candidate, state["built"], signed, prior[1])
    protected_review_main(gate, candidate, revision=revision)
    external = ExternalGate(gate)
    reviewed_source(external, candidate)
    require_delivery_inputs(external, candidate, gate, revision)
    if revision != signed["workflow_sha"]:
        from gway_remote.android_rc_observation import (
            verified_observation, verify_executor, verify_current_release,
        )
        event = verified_observation(ledger, candidate, revision)
        verify_executor(gate.api, signed["workflow_sha"], revision, event["executor_tree"],
                        event["reviewed_head"], event["ci_run"])
        verify_current_release(ledger, event, external)
    release = gate.api("releases/latest")
    import re
    tag = re.fullmatch(r"android-v0[.]2[.]([1-9][0-9]*)", release.get("tag_name", ""))
    require(tag and release.get("draft") is False and release.get("prerelease") is False,
            "external_publication_floor_unverified")
    return int(tag.group(1))


def upgrade_bridge_plan(ledger, candidate, *, installed, published_version, executor=None):
    """Read-only preflight from a verified lab observation; never installs an APK."""
    state = ledger.read(candidate.candidate_id)
    require(state.get("allocated") == asdict(candidate), "candidate_not_allocated")
    from gway_remote.android_rc_coordinator import read_intent
    prior = read_intent(ledger, candidate, "signed")
    signed = state.get("signed", {})
    require(prior is not None and prior[0] == signed.get("run_id"),
            "external_signing_intent_mismatch")
    validate_signed_evidence(candidate, state.get("built", {}), signed, prior[1])
    require(installed.get("device") == "gway-001" and installed.get("package") == candidate.package
            and installed.get("certificate_sha256") == signed["certificate_sha256"]
            and isinstance(installed.get("apk_sha256"), str) and HEX.fullmatch(installed["apk_sha256"]),
            "upgrade_baseline_identity_unverified")
    previous = ledger.db.execute("SELECT id FROM candidate WHERE version=?",
                                 (installed.get("version_code"),)).fetchone()
    require(previous is not None, "upgrade_baseline_receipt_missing")
    previous_state = ledger.read(previous[0])
    receipt = previous_state.get("installed", {})
    if executor is not None and executor != signed["workflow_sha"]:
        from gway_remote.android_rc_observation import verified_observation
        event = verified_observation(ledger, candidate, executor)
        require(previous[0] == event["baseline"] and all(installed.get(k) == event["identity"][k]
                for k in ("package", "version_code", "apk_sha256", "certificate_sha256")),
                "observed_baseline_mismatch")
    else:
        require(receipt.get("device") == "gway-001" and receipt.get("status") == "installed"
                and receipt.get("apk_sha256") == installed["apk_sha256"]
                and receipt.get("certificate_sha256") == installed["certificate_sha256"]
                and receipt.get("installed_after", {}).get("version_code") == installed["version_code"]
                and receipt.get("installed_after", {}).get("package") == candidate.package
                and previous_state.get("signed", {}).get("apk_sha256") == installed["apk_sha256"],
                "upgrade_baseline_receipt_mismatch")
    candidate.require_newer_than(published_version, installed["version_code"])
    return {"candidate_id": candidate.candidate_id, "source_repository": candidate.repository,
            "baseline_candidate_id": previous[0], "from_version": installed["version_code"],
            "to_version": candidate.version_code, "package": candidate.package,
            "certificate_sha256": signed["certificate_sha256"], "apk_sha256": signed["apk_sha256"],
            "signing_run_id": signed["run_id"], "artifact_id": signed["artifact_id"],
            "legacy_release_repository": SigningBackend.REPO,
            "install_authorized": False, "publication_admission": False,
            "requires": ["fresh_authenticated_lab_preflight", "incremental_install_no_reset",
                         "post_upgrade_authenticated_receipt", "legacy_channel_compatibility"]}


if __name__ == "__main__":
    import os
    backend = SigningBackend()
    verify_signing_input(os.environ, backend, ExternalGate(backend),
                         Path(os.environ["RUNNER_TEMP"]) / "rc-input")
    print("External exact unsigned candidate verified")
