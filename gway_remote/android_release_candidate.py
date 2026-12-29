"""Pure release candidate evidence validation. No signing or publication side effects."""
from dataclasses import dataclass, asdict
import hashlib
import json
import re

PACKAGE = "com.arthexis.gwayremote"
LAB_REVIEW_SCOPE = "owner_review_after_lab_v1"
STAGES = ("allocated", "built", "signed", "installed", "accepted", "approved", "published")
HEX = re.compile(r"[0-9a-f]{64}\Z")
SHA = re.compile(r"[0-9a-f]{40}\Z")


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


@dataclass(frozen=True)
class Candidate:
    source_sha: str
    source_tree: str
    version_code: int
    version_name: str
    package: str = PACKAGE

    def __post_init__(self):
        require(all(isinstance(v, str) and SHA.fullmatch(v) for v in
                    (self.source_sha, self.source_tree)), "invalid_source")
        require(type(self.version_code) is int and 0 < self.version_code <= 2100000000,
                "invalid_version_code")
        require(isinstance(self.version_name, str) and
                self.version_name == f"0.2.{self.version_code}", "invalid_version_name")
        require(self.package == PACKAGE, "invalid_package")

    @property
    def candidate_id(self):
        return hashlib.sha256(json.dumps(asdict(self), sort_keys=True,
                                         separators=(",", ":")).encode()).hexdigest()

    def require_newer_than(self, published_version, installed_version):
        require(all(type(v) is int and v >= 0 for v in
                    (published_version, installed_version)), "unknown_version_floor")
        require(self.version_code > max(published_version, installed_version), "version_not_increasing")


EXTERNAL_REPOSITORY = "arthexis/gway-android"
EXTERNAL_REPOSITORY_ID = 1498223820


@dataclass(frozen=True)
class RepositoryCandidate(Candidate):
    """Version 2 identity; legacy Candidate bytes and ID stay unchanged."""
    schema: int = 2
    repository: str = EXTERNAL_REPOSITORY
    repository_id: int = EXTERNAL_REPOSITORY_ID

    def __post_init__(self):
        super().__post_init__()
        require(type(self.schema) is int and self.schema == 2
                and self.repository == EXTERNAL_REPOSITORY
                and type(self.repository_id) is int and self.repository_id == EXTERNAL_REPOSITORY_ID,
                "unsupported_candidate_origin")


def legacy_only(candidate):
    require(type(candidate) is Candidate, "external_candidate_requires_origin_adapter")


@dataclass(frozen=True)
class SignedArtifact:
    candidate: Candidate
    apk_sha256: str
    certificate_sha256: str
    artifact_id: int
    signing_run_id: int

    def __post_init__(self):
        require(all(isinstance(v, str) and HEX.fullmatch(v) for v in
                    (self.apk_sha256, self.certificate_sha256)), "invalid_digest")
        require(all(type(v) is int and v > 0 for v in
                    (self.artifact_id, self.signing_run_id)), "invalid_artifact_identity")

    def validate_install(self, *, installed_digest, installed_certificate, installed_version,
                         device, credential_before, credential_after, expected_certificate):
        require(device == "gway-001", "wrong_device")
        require(expected_certificate == self.certificate_sha256 == installed_certificate,
                "certificate_mismatch")
        require(installed_digest == self.apk_sha256, "installed_digest_mismatch")
        require(type(installed_version) is int and installed_version == self.candidate.version_code,
                "installed_version_mismatch")
        require(credential_before is True and credential_after is True, "credential_not_preserved")

    def validate_promotion(self, *, accepted_digest, accepted_candidate_id, accepted_device,
                           approved, publication_hold, current_main, downloaded_digest):
        require(publication_hold is False, "publication_held")
        require(approved is True, "approval_required")
        require(accepted_device == "gway-001", "wrong_device")
        require(accepted_candidate_id == self.candidate.candidate_id, "candidate_mismatch")
        require(accepted_digest == self.apk_sha256 == downloaded_digest, "artifact_digest_mismatch")
        require(current_main == self.candidate.source_sha, "candidate_superseded")


class CandidateLedger:
    """Durable local storage primitive; evidence admission belongs to the coordinator.

    Each stage has immutable evidence. A replay with identical evidence is a no-op.
    No stage record alone confers signing, installation or publication authority.
    """
    def __init__(self, path, *, read_only=False):
        import sqlite3
        if read_only:
            from pathlib import Path
            self.db = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro",
                                      uri=True, timeout=10, isolation_level=None)
            self.db.execute("PRAGMA query_only=ON")
            return
        self.db = sqlite3.connect(path, timeout=10, isolation_level=None)
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS candidate (
                id TEXT PRIMARY KEY, version INTEGER NOT NULL UNIQUE, manifest TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS evidence (
                candidate_id TEXT NOT NULL REFERENCES candidate(id),
                stage TEXT NOT NULL, payload TEXT NOT NULL,
                PRIMARY KEY(candidate_id,stage)
            );
            CREATE TABLE IF NOT EXISTS upgrade_health (
                candidate_id TEXT PRIMARY KEY REFERENCES candidate(id), payload TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS dispatch_intent (
                candidate_id TEXT NOT NULL REFERENCES candidate(id),
                stage TEXT NOT NULL, inputs TEXT NOT NULL,
                run_id INTEGER UNIQUE,
                PRIMARY KEY(candidate_id,stage)
            );
        """)

    @staticmethod
    def encode(value):
        return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)

    def close(self):
        self.db.close()

    def allocate(self, candidate, *, published_version, installed_version):
        require(type(candidate) in (Candidate, RepositoryCandidate), "unsupported_candidate_origin")
        identifier = candidate.candidate_id
        manifest = self.encode(asdict(candidate))
        self.db.execute("BEGIN IMMEDIATE")
        try:
            prior = self.db.execute("SELECT manifest FROM candidate WHERE id=?", (identifier,)).fetchone()
            if prior:
                require(prior[0] == manifest, "allocation_conflict")
                self.db.commit()
                return False
            candidate.require_newer_than(published_version, installed_version)
            floor = self.db.execute("SELECT MAX(version) FROM candidate").fetchone()[0]
            require(floor is None or candidate.version_code > floor, "version_already_reserved")
            self.db.execute("INSERT INTO candidate VALUES (?,?,?)",
                            (identifier, candidate.version_code, manifest))
            self.db.execute("INSERT INTO evidence VALUES (?,?,?)",
                            (identifier, "allocated", manifest))
            self.db.commit()
            return True
        except BaseException:
            self.db.rollback()
            raise

    def record(self, candidate_id, stage, evidence):
        require(stage in (*STAGES[1:], "review_ready") and isinstance(evidence, dict) and bool(evidence),
                "invalid_stage_evidence")
        payload = self.encode(evidence)
        self.db.execute("BEGIN IMMEDIATE")
        try:
            prior = self.db.execute("SELECT payload FROM evidence WHERE candidate_id=? AND stage=?",
                                    (candidate_id, stage)).fetchone()
            if prior:
                require(prior[0] == payload, "immutable_evidence_conflict")
                self.db.commit()
                return False
            state = self.read(candidate_id)
            if state.get("allocated", {}).get("schema") == 2:
                if stage in ("accepted", "approved", "published"):
                    from gway_remote.android_rc_external_promotion import validate_stage
                    validate_stage(self, RepositoryCandidate(**state["allocated"]), stage, evidence)
                else:
                    require(stage in ("built", "signed", "installed"), "external_candidate_stage_not_admitted")
                    from gway_remote.android_rc_external import validate_built_evidence, validate_signed_evidence, validate_external_install
                    bound = self.db.execute("SELECT run_id,inputs FROM dispatch_intent WHERE candidate_id=? AND stage=?",
                                            (candidate_id, stage)).fetchone()
                    require(bound is not None and bound[0] == evidence.get("install_run_id" if stage == "installed" else "run_id"), "external_dispatch_intent_mismatch")
                    if stage == "built":
                        validate_built_evidence(state["allocated"], candidate_id, evidence)
                    elif stage == "signed":
                        validate_signed_evidence(RepositoryCandidate(**state["allocated"]),
                                                 state.get("built", {}), evidence, json.loads(bound[1]))
                    else:
                        validate_external_install(self, RepositoryCandidate(**state["allocated"]), evidence, json.loads(bound[1]))
            if state.get("allocated", {}).get("schema") == 2 and stage == "accepted":
                predecessor = "installed" if evidence["lab_install_run"] is not None else "signed"
            elif stage == "review_ready":
                scope = evidence.get("scope")
                after_lab = scope == LAB_REVIEW_SCOPE
                expected = {"allocated", "built", "signed"} | ({"installed"} if after_lab else set())
                require(set(state) == expected
                        and scope in ("owner_review_ready_v1", "owner_review_ready_v2", LAB_REVIEW_SCOPE)
                        and evidence.get("candidate_id") == candidate_id
                        and evidence.get("artifact_id") == state["signed"].get("artifact_id")
                        and evidence.get("apk_sha256") == state["signed"].get("apk_sha256")
                        and evidence.get("signing_run_id") == state["signed"].get("run_id"),
                        "review_ready_evidence_invalid")
                if after_lab:
                    run_id = evidence.get("lab_install_run")
                    health = self.read_upgrade_health(candidate_id)
                    require(type(run_id) is int and run_id > 0 and health is not None
                            and run_id == state["installed"].get("install_run_id") == health.get("run_id")
                            and evidence.get("apk_sha256") == health.get("to_sha256"),
                            "lab_review_installation_unverified")
                else:
                    require(self.db.execute("SELECT 1 FROM dispatch_intent WHERE candidate_id=? AND stage='installed'",(candidate_id,)).fetchone() is None,
                            "physical_install_already_reserved")
                    if self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='coordinator_run'").fetchone():
                        require(self.db.execute("SELECT 1 FROM coordinator_run WHERE candidate_id=? AND stage='install'",(candidate_id,)).fetchone() is None,
                                "physical_install_already_reserved")
                predecessor = "installed" if after_lab else "signed"
            elif stage == "approved" and "review_ready" in state:
                require(evidence.get("review_mode") == "owner_review_v1"
                        and evidence.get("candidate_id") == candidate_id
                        and evidence.get("apk_sha256") == state["review_ready"].get("apk_sha256")
                        and evidence.get("review_sign_run") == state["review_ready"].get("signing_run_id")
                        and evidence.get("lab_install_run") == state["review_ready"].get("lab_install_run")
                        and type(evidence.get("approval_run")) is int and evidence["approval_run"] > 0,
                        "owner_approval_evidence_invalid")
                predecessor = "review_ready"
            else:
                require("review_ready" not in state or stage == "published",
                        "owner_review_lane_conflict")
                predecessor = STAGES[STAGES.index(stage)-1]
            if stage == "published" and "review_ready" in state:
                require(evidence.get("review_mode") == "owner_review_v1"
                        and evidence.get("review_sign_run") == state["review_ready"].get("signing_run_id")
                        and evidence.get("lab_install_run") == state["review_ready"].get("lab_install_run")
                        and evidence.get("apk_sha256") == state["review_ready"].get("apk_sha256")
                        and evidence.get("approval_run") == state.get("approved", {}).get("approval_run"),
                        "owner_publication_evidence_invalid")
            require(self.db.execute("SELECT 1 FROM evidence WHERE candidate_id=? AND stage=?",
                                    (candidate_id, predecessor)).fetchone() is not None,
                    "previous_stage_missing")
            self.db.execute("INSERT INTO evidence VALUES (?,?,?)", (candidate_id, stage, payload))
            self.db.commit()
            return True
        except BaseException:
            self.db.rollback()
            raise

    def read(self, candidate_id):
        return {stage: json.loads(payload) for stage, payload in self.db.execute(
            "SELECT stage,payload FROM evidence WHERE candidate_id=?", (candidate_id,))}


    def read_upgrade_health(self, candidate_id):
        if not self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='upgrade_health'").fetchone():
            return None
        row = self.db.execute("SELECT payload FROM upgrade_health WHERE candidate_id=?", (candidate_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def _upgrade_health_evidence(self, candidate, *, run_id, post_authenticated):
        """Validate and reconstruct the canonical credential-preservation receipt."""
        require(type(run_id) is int and run_id > 0 and post_authenticated is True,
                "post_install_authentication_failed")
        state = self.read(candidate.candidate_id)
        installed, signed = state.get("installed", {}), state.get("signed", {})
        require(state.get("allocated") == asdict(candidate)
                and installed.get("candidate_id") == candidate.candidate_id
                and installed.get("artifact_id") == signed.get("artifact_id")
                and installed.get("apk_sha256") == signed.get("apk_sha256")
                and installed.get("certificate_sha256") == signed.get("certificate_sha256")
                and installed.get("operation") == "incremental_update"
                and installed.get("credential_before") is True
                and installed.get("canary_path_unchanged") is True
                and installed.get("device") == "gway-001"
                and installed.get("install_run_id") == run_id, "upgrade_baseline_unverified")
        before, after = installed.get("installed_before", {}), installed.get("installed_after", {})
        artifact = SignedArtifact(candidate, signed["apk_sha256"], signed["certificate_sha256"],
                                  signed["artifact_id"], signed["run_id"])
        artifact.validate_install(installed_digest=after.get("apk_sha256"),
                                  installed_certificate=after.get("certificate_sha256"),
                                  installed_version=after.get("version_code"), device="gway-001",
                                  credential_before=True, credential_after=True,
                                  expected_certificate=before.get("certificate_sha256"))
        require(before.get("package") == after.get("package") == PACKAGE
                and type(before.get("version_code")) is int
                and before["version_code"] < candidate.version_code
                and isinstance(before.get("apk_sha256"), str)
                and HEX.fullmatch(before["apk_sha256"]), "upgrade_baseline_unverified")
        evidence = {"candidate_id": candidate.candidate_id, "run_id": run_id,
                    "from_version": before["version_code"], "to_version": candidate.version_code,
                    "from_sha256": before["apk_sha256"], "to_sha256": artifact.apk_sha256,
                    "certificate_sha256": artifact.certificate_sha256,
                    "device": "gway-001", "authenticated_before": True, "authenticated_after": True}
        return evidence

    def record_upgrade_health(self, candidate, *, run_id, post_authenticated):
        """Record credential preservation, NOT full module acceptance."""
        evidence = self._upgrade_health_evidence(candidate, run_id=run_id, post_authenticated=post_authenticated)
        payload = self.encode(evidence)
        self.db.execute("BEGIN IMMEDIATE")
        try:
            previous = self.read_upgrade_health(candidate.candidate_id)
            if previous is not None:
                require(previous == evidence, "immutable_upgrade_health_conflict")
            else:
                self.db.execute("INSERT INTO upgrade_health VALUES (?,?)", (candidate.candidate_id, payload))
            self.db.commit()
            return evidence
        except BaseException:
            self.db.rollback()
            raise

    def consecutive_upgrade_health(self, candidate):
        """Read-only proof of two linked authenticated incremental upgrades.

        Reconstruct both receipts from immutable signed/install evidence.
        Historical receipts are not acceptance or permission to publish.
        """
        current = self.read_upgrade_health(candidate.candidate_id)
        if current is None:
            return None
        require(current == self._upgrade_health_evidence(
            candidate, run_id=current.get("run_id"), post_authenticated=current.get("authenticated_after")),
            "upgrade_health_evidence_mismatch")
        row = self.db.execute("SELECT id,manifest FROM candidate WHERE version=?",
                              (current["from_version"],)).fetchone()
        if row is None:
            return None
        manifest = json.loads(row[1])
        previous = (RepositoryCandidate if manifest.get("schema") == 2 else Candidate)(**manifest)
        require(previous.candidate_id == row[0], "previous_candidate_mismatch")
        prior = self.read_upgrade_health(previous.candidate_id)
        if prior is None:
            return None
        require(prior == self._upgrade_health_evidence(
            previous, run_id=prior.get("run_id"), post_authenticated=prior.get("authenticated_after")),
            "upgrade_health_evidence_mismatch")
        require(prior["to_version"] == current["from_version"]
                and prior["to_sha256"] == current["from_sha256"]
                and prior["certificate_sha256"] == current["certificate_sha256"]
                and prior["run_id"] != current["run_id"],
                "upgrade_chain_mismatch")
        return {"device": "gway-001", "authenticated_upgrades": [prior, current],
                "module_acceptance": False, "publication_admission": False}

    def claim_dispatch(self, candidate_id, stage, inputs):
        """Reserve before network mutation; an uncertain intent is never replayed."""
        require(stage in ("built", "signed", "installed"), "unsupported_dispatch_stage")
        payload = self.encode(inputs)
        self.db.execute("BEGIN IMMEDIATE")
        try:
            allocated = self.read(candidate_id).get("allocated", {})
            if allocated.get("schema") == 2:
                from gway_remote.android_rc_external import build_inputs, signing_inputs, install_inputs
                c = RepositoryCandidate(**allocated)
                require((stage == "built" and inputs == build_inputs(c))
                        or (stage == "signed" and inputs == signing_inputs(c,
                            self.read(candidate_id).get("built", {}), inputs.get("workflow_sha")))
                        or (stage == "installed" and inputs == install_inputs(c,
                            self.read(candidate_id).get("signed", {}), inputs.get("workflow_sha"), ledger=self)),
                        "external_candidate_dispatch_not_admitted")
            require(stage != "installed" or "review_ready" not in self.read(candidate_id),
                    "owner_review_lane_conflict")
            prior = self.db.execute("SELECT inputs,run_id FROM dispatch_intent WHERE candidate_id=? AND stage=?",
                                    (candidate_id, stage)).fetchone()
            if prior:
                require(prior[0] == payload, "dispatch_input_conflict")
                self.db.commit()
                return False, prior[1]
            predecessor = STAGES[STAGES.index(stage)-1]
            require(self.db.execute("SELECT 1 FROM evidence WHERE candidate_id=? AND stage=?",
                                    (candidate_id, predecessor)).fetchone() is not None,
                    "previous_stage_missing")
            self.db.execute("INSERT INTO dispatch_intent VALUES (?,?,?,NULL)",
                            (candidate_id,stage,payload))
            self.db.commit()
            return True, None
        except BaseException:
            self.db.rollback()
            raise

    def bind_dispatch(self, candidate_id, stage, run_id):
        require(type(run_id) is int and run_id > 0, "invalid_run_id")
        self.db.execute("BEGIN IMMEDIATE")
        try:
            row = self.db.execute("SELECT run_id FROM dispatch_intent WHERE candidate_id=? AND stage=?",
                                  (candidate_id,stage)).fetchone()
            require(row is not None, "dispatch_intent_missing")
            require(row[0] is None or row[0] == run_id, "dispatch_run_conflict")
            self.db.execute("UPDATE dispatch_intent SET run_id=? WHERE candidate_id=? AND stage=?",
                            (run_id,candidate_id,stage))
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise


DELIVERY_FIX_PATHS = frozenset({
    ".github/workflows/android-release-candidate-sign.yml",
    "gway_remote/android_release_candidate.py",
    "gway_remote/android_release_gate.py",
    "tests/infrastructure/test_android_release_candidate.py",
    "tests/mobile/test_android_release_gate.py",
    "docs/android-single-release-candidate.md",
})


def validate_signing_revision(candidate, workflow_sha, gate):
    """Keep immutable build identity; permit only explicitly reviewed delivery fixes."""
    require(isinstance(workflow_sha, str) and SHA.fullmatch(workflow_sha), "invalid_workflow_revision")
    if workflow_sha == candidate.source_sha:
        return
    comparison = gate.api(f"compare/{candidate.source_sha}...{workflow_sha}")
    files = comparison.get("files", [])
    require(comparison.get("status") == "ahead"
            and (comparison.get("merge_base_commit") or {}).get("sha") == candidate.source_sha
            and type(comparison.get("total_commits")) is int
            and 0 < comparison["total_commits"] <= 30 and 0 < len(files) < 300
            and all(f.get("status") in ("added", "modified")
                    and f.get("filename") in DELIVERY_FIX_PATHS for f in files),
            "candidate_superseded")
    def android_tree(sha):
        rows = gate.api(f"git/trees/{sha}").get("tree", [])
        matches = [r["sha"] for r in rows if r.get("path") == "android" and r.get("type") == "tree"]
        require(len(matches) == 1 and SHA.fullmatch(matches[0]), "android_tree_unverified")
        return matches[0]
    require(android_tree(candidate.source_sha) == android_tree(workflow_sha), "android_tree_changed")


def dispatch_candidate(ledger, candidate, stage, *, artifact_id=None, build_run_id=None,
                       workflow_sha=None, gate=None, compatible_review=False):
    """Owner-side coordinator adapter. Resume only the exact recorded run.

    This is not a publication or device operation. Signing remains subject to
    the independently configured protected environment and artifact approvals.
    """
    if gate is None:
        from gway_remote import android_release_gate as gate
    legacy_only(candidate)
    state = ledger.read(candidate.candidate_id)
    require(state.get("allocated") == asdict(candidate), "candidate_not_allocated")
    workflow_sha = candidate.source_sha if workflow_sha is None else workflow_sha
    require(gate.api("branches/main")["commit"]["sha"] == workflow_sha, "candidate_superseded")
    if stage == "built":
        if compatible_review:
            from gway_remote.android_rc_compatibility import source_compatible
            source_compatible(gate, candidate, workflow_sha)
        else:
            require(workflow_sha == candidate.source_sha, "build_revision_mismatch")
        workflow = "android-release-candidate.yml"
        inputs = {"expected_sha": candidate.source_sha, "version_code": str(candidate.version_code)}
        if compatible_review:
            inputs["workflow_sha"] = workflow_sha
    elif stage == "signed":
        require(all(type(v) is int and v > 0 for v in (artifact_id, build_run_id)),
                "invalid_build_artifact")
        built = state.get("built", {})
        require(built.get("artifact_id") == artifact_id and built.get("run_id") == build_run_id,
                "build_evidence_mismatch")
        if compatible_review:
            from gway_remote.android_rc_compatibility import source_compatible, delivery_compatible
            source_compatible(gate, candidate, workflow_sha)
            build_workflow_sha = built.get("workflow_sha", candidate.source_sha)
            delivery_compatible(gate, build_workflow_sha, workflow_sha)
        else:
            validate_signing_revision(candidate, workflow_sha, gate)
        workflow = "android-release-candidate-sign.yml"
        inputs = {"expected_sha": candidate.source_sha, "build_run_id": str(build_run_id),
                  "artifact_id": str(artifact_id), "workflow_sha": workflow_sha}
        if compatible_review:
            inputs["build_workflow_sha"] = build_workflow_sha
    else:
        raise ValueError("unsupported_dispatch_stage")
    new, run_id = ledger.claim_dispatch(candidate.candidate_id, stage, inputs)
    if new:
        run_id = gate.create_run(workflow, **inputs)
        ledger.bind_dispatch(candidate.candidate_id, stage, run_id)
    require(run_id is not None, "dispatch_uncertain_reconcile_before_retry")
    gate.await_dispatch_visibility(workflow, run_id, None if compatible_review else workflow_sha)
    return run_id


def plan_lab_install(artifact, *, installed, pinned_certificate, device, lab_authorized,
                     credential_present, screen_unlocked, allow_unverified_auth=False):
    """Pure fail-closed decision. Never authorizes reset, first install or downgrade."""
    require(device == "gway-001" and lab_authorized is True, "lab_not_authorized")
    require(screen_unlocked is True, "device_locked_or_unknown")
    require(credential_present is True or allow_unverified_auth is True, "credential_missing_or_unverified")
    require(isinstance(installed, dict) and installed.get("package") == PACKAGE,
            "stable_package_missing")
    require(isinstance(pinned_certificate, str) and HEX.fullmatch(pinned_certificate)
            and installed.get("certificate_sha256") == pinned_certificate == artifact.certificate_sha256,
            "certificate_mismatch")
    digest = installed.get("apk_sha256")
    version = installed.get("version_code")
    require(isinstance(digest, str) and HEX.fullmatch(digest) and type(version) is int and version > 0,
            "installed_identity_unknown")
    if digest == artifact.apk_sha256:
        require(version == artifact.candidate.version_code, "installed_version_mismatch")
        return "verify_noop"
    require(version < artifact.candidate.version_code, "version_not_increasing")
    return "incremental_update"


def plan_promotion(artifact, *, existing_release, **acceptance):
    """No network side effects. Existing exact release is a verification-only replay."""
    artifact.validate_promotion(**acceptance)
    if existing_release is None:
        return "create_exact_release"
    require(isinstance(existing_release, dict)
            and existing_release.get("source_sha") == artifact.candidate.source_sha
            and existing_release.get("tag") == f"android-v{artifact.candidate.version_name}"
            and existing_release.get("apk_sha256") == artifact.apk_sha256
            and existing_release.get("certificate_sha256") == artifact.certificate_sha256,
            "existing_release_conflict")
    return "verify_noop"


def reconcile_artifact(ledger, candidate, stage, *, pinned_certificate=None, artifact_dir=None, gate=None, observed_run=None):
    """Accept only the exact successful, owner-dispatched workflow and its artifact."""
    import tempfile
    from pathlib import Path
    if gate is None:
        from gway_remote import android_release_gate as gate
    legacy_only(candidate)
    require(stage in ("built", "signed"), "unsupported_reconciliation_stage")
    state = ledger.read(candidate.candidate_id)
    require(state.get("allocated") == asdict(candidate), "candidate_not_allocated")
    row = ledger.db.execute("SELECT run_id, inputs FROM dispatch_intent WHERE candidate_id=? AND stage=?",
                            (candidate.candidate_id, stage)).fetchone()
    require(row is not None and type(row[0]) is int and row[0] > 0,
            "dispatch_uncertain_reconcile_before_retry")
    run_id = row[0]
    workflow = ("android-release-candidate.yml" if stage == "built"
                else "android-release-candidate-sign.yml")
    intent = json.loads(row[1])
    workflow_sha = intent.get("workflow_sha", candidate.source_sha if stage == "built" else None)
    require(isinstance(workflow_sha,str) and SHA.fullmatch(workflow_sha), "missing_signing_workflow_revision")
    compatible = ("workflow_sha" in intent if stage == "built" else "build_workflow_sha" in intent)
    if compatible:
        from gway_remote.android_rc_compatibility import actual_delivery_revision
        workflow_sha = actual_delivery_revision(gate, workflow, run_id, workflow_sha, **({"run":observed_run} if observed_run is not None else {}))
    if stage == "signed":
        if "build_workflow_sha" in intent:
            from gway_remote.android_rc_compatibility import source_compatible, delivery_compatible
            source_compatible(gate, candidate, workflow_sha)
            delivery_compatible(gate, intent["build_workflow_sha"], workflow_sha)
        else:
            validate_signing_revision(candidate, workflow_sha, gate)
    elif "workflow_sha" in intent:
        from gway_remote.android_rc_compatibility import source_compatible
        source_compatible(gate, candidate, workflow_sha)
    if observed_run is None:
        run = gate.wait_run(workflow, run_id, "workflow_dispatch", workflow_sha)
    else:
        run=observed_run
        gate.verify_run_identity(run,workflow,run_id,"workflow_dispatch",workflow_sha)
        require(run.get("run_attempt")==1 and run.get("status")=="completed" and run.get("conclusion")=="success","hosted_run_unverified")
    require((run.get("actor") or {}).get("login") == gate.OWNER
            and (run.get("triggering_actor") or {}).get("login") == gate.OWNER,
            "unexpected_run_actor")
    name = ("unsigned" if stage == "built" else "signed") + f"-release-candidate-{run_id}"
    listing = gate.api(f"actions/runs/{run_id}/artifacts?per_page=100")
    matches = [a for a in listing["artifacts"] if a.get("name") == name]
    require(len(matches) == 1 and matches[0].get("expired") is False
            and type(matches[0].get("id")) is int and matches[0]["id"] > 0,
            "artifact_missing_or_expired")
    require(listing.get("total_count") == len(listing["artifacts"]), "incomplete_artifact_listing")
    artifact_id = matches[0]["id"]
    with tempfile.TemporaryDirectory() as directory:
        gate.download(run_id, name, directory)
        root = Path(directory)
        file = root / ("gway-remote-unsigned.apk" if stage == "built" else "gway-remote.apk")
        manifest_path = root / "manifest.json"
        require(file.is_file() and not file.is_symlink() and 0 < file.stat().st_size < 104857600
                and manifest_path.is_file() and not manifest_path.is_symlink()
                and manifest_path.stat().st_size < 65536, "invalid_artifact_files")
        manifest = json.loads(manifest_path.read_text())
        require(all(manifest.get(k) == v for k,v in asdict(candidate).items())
                and manifest.get("repository") == gate.REPO, "candidate_manifest_mismatch")
        digest = hashlib.sha256(file.read_bytes()).hexdigest()
        if stage == "signed":
            require(manifest.get("signing_workflow_sha") == workflow_sha, "signing_workflow_mismatch")
            require(not (root / "gway-remote.apk.cms").exists(), "unexpected_encrypted_artifact")
        if stage == "built":
            require(manifest.get("build_run_id") == run_id
                    and manifest.get("unsigned_sha256") == digest, "unsigned_evidence_mismatch")
            evidence = {"run_id":run_id, "artifact_id":artifact_id, "unsigned_sha256":digest}
            if "workflow_sha" in intent:
                require(manifest.get("build_workflow_sha") == workflow_sha, "build_workflow_mismatch")
                evidence["workflow_sha"] = workflow_sha
        else:
            from gway_remote.android_canary_certificate import certificate_sha256
            built = state.get("built", {})
            require(manifest.get("build_run_id") == built.get("run_id")
                    and manifest.get("unsigned_artifact_id") == built.get("artifact_id")
                    and manifest.get("unsigned_sha256") == built.get("unsigned_sha256")
                    and manifest.get("signing_run_id") == run_id
                    and manifest.get("apk_sha256") == digest, "signed_evidence_mismatch")
            require(isinstance(pinned_certificate,str) and HEX.fullmatch(pinned_certificate)
                    and manifest.get("certificate_sha256") == pinned_certificate
                    and certificate_sha256(file) == pinned_certificate, "certificate_mismatch")
            if "build_workflow_sha" in intent:
                require(intent["build_workflow_sha"] == built.get("workflow_sha", candidate.source_sha)
                        and manifest.get("build_workflow_sha") == intent["build_workflow_sha"],
                        "build_workflow_mismatch")
            persist_private_apk(file, artifact_dir, candidate.candidate_id, digest)
            evidence = {"run_id":run_id, "artifact_id":artifact_id, "apk_sha256":digest,
                        "certificate_sha256":pinned_certificate, "workflow_sha":workflow_sha}
    ledger.record(candidate.candidate_id, stage, evidence)
    return evidence


def _private_artifact_dir(path):
    import os
    from pathlib import Path
    require(path is not None, "artifact_directory_required")
    path = Path(path)
    require(path.is_absolute() and path.is_dir() and not path.is_symlink()
            and path.stat().st_uid == os.getuid() and path.stat().st_mode & 0o077 == 0,
            "insecure_artifact_directory")
    return path


def persist_private_apk(file, artifact_dir, candidate_id, digest):
    import os
    import tempfile
    directory = _private_artifact_dir(artifact_dir)
    require(isinstance(candidate_id,str) and HEX.fullmatch(candidate_id), "invalid_candidate_id")
    path = directory / f"{candidate_id}.apk"
    require(hashlib.sha256(file.read_bytes()).hexdigest() == digest, "private_artifact_digest_mismatch")
    fd, name = tempfile.mkstemp(prefix=".rc-", dir=directory)
    try:
        with os.fdopen(fd,"wb") as output:
            output.write(file.read_bytes())
            output.flush()
            os.fsync(output.fileno())
        try:
            os.link(name,path,follow_symlinks=False)
        except FileExistsError:
            require(path.is_file() and not path.is_symlink() and path.stat().st_uid == os.getuid()
                    and path.stat().st_mode & 0o077 == 0 and hashlib.sha256(path.read_bytes()).hexdigest() == digest,
                    "private_artifact_conflict")
        dirfd = os.open(directory,os.O_RDONLY|os.O_DIRECTORY)
        try:
            os.fsync(dirfd)
        finally:
            os.close(dirfd)
    finally:
        os.unlink(name)


INSTALL_WORKFLOW = "android-release-candidate-install.yml"
INSTALL_FIX_PATHS = DELIVERY_FIX_PATHS | frozenset({
    ".github/workflows/" + INSTALL_WORKFLOW,
    "gway_remote/deploy_impact.py",
    "tests/deployment/test_deploy_impact.py",
})


def compatible_revision(candidate, revision, gate, *, revision_ci_run, backend_run, current=True):
    """Reuse an immutable APK only across reviewed, independently tested backend changes."""
    from gway_remote.android_rc_contracts import successful_run
    from gway_remote.deploy_impact import SAFE_PATHS, POLICY_PATHS
    require(isinstance(revision, str) and SHA.fullmatch(revision), "invalid_workflow_revision")
    if current:
        require(gate.api("branches/main")["commit"]["sha"] == revision, "candidate_superseded")
    require(gate.api(f"git/commits/{candidate.source_sha}")["tree"]["sha"] == candidate.source_tree,
            "source_tree_mismatch")
    require(type(revision_ci_run) is int and revision_ci_run > 0
            and type(backend_run) is int and backend_run > 0 and revision_ci_run != backend_run,
            "compatible_evidence_missing")

    def diff(before, after):
        if before == after:
            return []
        comparison = gate.api(f"compare/{before}...{after}")
        rows = comparison.get("files", [])
        require(comparison.get("status") == "ahead"
                and (comparison.get("merge_base_commit") or {}).get("sha") == before
                and type(comparison.get("total_commits")) is int
                and 0 < comparison["total_commits"] <= 60 and 0 < len(rows) < 300
                and all(r.get("status") in ("added", "modified", "removed")
                        and isinstance(r.get("filename"), str) for r in rows),
                "candidate_superseded")
        return [r["filename"] for r in rows]

    def android_tree(sha):
        rows = gate.api(f"git/trees/{sha}").get("tree", [])
        matches = [r.get("sha") for r in rows if r.get("path") == "android" and r.get("type") == "tree"]
        require(len(matches) == 1 and isinstance(matches[0], str) and SHA.fullmatch(matches[0]),
                "android_tree_unverified")
        return matches[0]

    tree = android_tree(candidate.source_sha)
    require(android_tree(revision) == tree, "android_tree_changed")
    allowed = SAFE_PATHS | POLICY_PATHS | {".github/workflows/deploy-backend.yml", "deploy.sh"}
    require(all(p != ".github/workflows/android-release-candidate.yml"
                and (p in allowed or p.startswith(("gway_remote/", "tests/", "ansible/", "deploy/", "scripts/", "docs/")))
                for p in diff(candidate.source_sha, revision)), "candidate_superseded")
    successful_run(gate, "ci.yml", revision_ci_run, revision, "CI")
    run = gate.api(f"actions/runs/{backend_run}")
    backend = run.get("head_sha")
    require(isinstance(backend, str) and SHA.fullmatch(backend), "backend_revision_unverified")
    gate.verify_run_identity(run, "deploy-backend.yml", backend_run, "push", backend)
    require(run.get("head_branch") == "main" and run.get("run_attempt") == 1
            and run.get("status") == "completed" and run.get("conclusion") == "success"
            and (run.get("head_repository") or {}).get("full_name") == gate.REPO,
            "backend_deployment_unverified")
    # The deployed runtime must match the acceptance revision. Only existing
    # reviewed non-runtime delivery/evidence paths may follow that deployment.
    require(android_tree(backend) == tree, "android_tree_changed")
    diff(candidate.source_sha, backend)
    require(set(diff(backend, revision)) <= (SAFE_PATHS | POLICY_PATHS),
            "backend_revision_unverified")
    jobs = gate.api(f"actions/runs/{backend_run}/jobs?per_page=100")
    rows = jobs["jobs"]
    require(jobs.get("total_count") == len(rows) and all(j.get("conclusion") == "success" for j in rows),
            "backend_deployment_unverified")
    for name, steps in (
        ("deploy", ("Transactional install, restart and authenticated health",
                    "Converge isolated gway-001 MCP runtime through Ansible")),
        ("Deploy Watchtower MCP", ("Converge reviewed Watchtower MCP release over existing operator SSH",
                                  "Verify live gway-001 MCP upstream excludes retired AgentOps tools",
                                  "Verify authenticated mobile Feed delivery")),
    ):
        matches = [j for j in rows if j.get("name") == name]
        require(len(matches) == 1 and all(
            len([s for s in matches[0].get("steps", []) if s.get("name") == step
                 and s.get("conclusion") == "success"]) == 1 for step in steps),
            "backend_deployment_unverified")
    if current:
        require(gate.api("branches/main")["commit"]["sha"] == revision, "candidate_superseded")
    return {"revision": revision, "android_tree": tree, "revision_ci_run": revision_ci_run,
            "backend_revision": backend, "backend_run": backend_run}


def validate_install_revision(candidate, revision, gate):
    """Verify the reviewed delivery-only revision, not arbitrary new app code."""
    require(isinstance(revision,str) and SHA.fullmatch(revision), "invalid_workflow_revision")
    require(gate.api("branches/main")["commit"]["sha"] == revision, "candidate_superseded")
    if revision == candidate.source_sha:
        require(gate.api(f"git/commits/{revision}")["tree"]["sha"] == candidate.source_tree,
                "source_tree_mismatch")
        return
    comparison = gate.api(f"compare/{candidate.source_sha}...{revision}")
    files = comparison.get("files", [])
    require(comparison.get("status") == "ahead"
            and (comparison.get("merge_base_commit") or {}).get("sha") == candidate.source_sha
            and type(comparison.get("total_commits")) is int
            and 0 < comparison["total_commits"] <= 60 and 0 < len(files) < 300
            and all(f.get("status") in ("added","modified") and f.get("filename") in INSTALL_FIX_PATHS for f in files),
            "candidate_superseded")
    for pair in (("android","tree"),):
        def subtree(sha):
            matches = [r.get("sha") for r in gate.api(f"git/trees/{sha}")["tree"]
                       if (r.get("path"),r.get("type")) == pair]
            require(len(matches) == 1 and isinstance(matches[0],str) and SHA.fullmatch(matches[0]),
                    "android_tree_unverified")
            return matches[0]
        require(subtree(candidate.source_sha) == subtree(revision), "android_tree_changed")


def health_is_authenticated(tree):
    """Only a visible exact health response counts, never a stored token or UI label."""
    if not isinstance(tree,dict) or tree.get("truncated") is not False:
        return False
    elements = tree.get("elements", [])
    settings = [e for e in elements if e.get("resource_id") == "rc-api-health"]
    if settings:
        return (len(settings) == 1
                and settings[0].get("text") == "✓ API disponible"
                and sum(e.get("text") == "Configuración" for e in elements) == 1)
    if not any(e.get("text") == "API health" for e in elements):
        return False
    texts = [e.get("text","") for e in elements if isinstance(e.get("text"),str)]
    if any(t in ("Token is required","Unauthorized: check your token","Access denied","Connection failed")
           for t in texts):
        return False
    # The stable Compose GenericResultRenderer displays separate key/value
    # rows, not the JSON string used by older fixtures. Reject conflicting
    # result rows; do not mistake the API Health tab label for a response.
    statuses = [t for t in texts if t.startswith("status:")]
    apis = [t for t in texts if t.startswith("api:")]
    if statuses or apis:
        return statuses == ["status: ok"] and apis == ["api: gway-remote/v1"]
    for text in texts:
        try:
            value = json.loads(text)
        except (ValueError,TypeError):
            continue
        if value == {"status":"ok","api":"gway-remote/v1"}:
            return True
    return False


def install_stable_candidate(ledger, candidate, *, artifact_dir, workflow_sha, install_run_id,
                             expected_digest, expected_certificate, expected_artifact_id,
                             preflight_only=False, allow_unverified_auth=False, gate=None, call=None, device=None,
                             inspect=None, hostname=None, fresh_check=None, revision_ci_run=None, backend_run=None):
    """Reviewed hardware workflow only. No credential reads, reset or publication."""
    import socket
    from gway_remote import android_canary_install as usb
    from gway_remote.android_canary_certificate import installed_evidence, certificate_sha256
    from gway_remote.mcp_android import Device
    if gate is None:
        from gway_remote import android_release_gate as gate
    call = call or usb.run_command
    inspect = inspect or installed_evidence
    device = device or Device()
    require((hostname or socket.gethostname()).split(".")[0] == "gway-001", "wrong_device")
    external = type(candidate) is RepositoryCandidate
    if external:
        from gway_remote.android_rc_external import (validate_external_install_revision,
            upgrade_bridge_plan, install_inputs, ExternalGate, SigningBackend)
        require(not allow_unverified_auth and fresh_check is not None
                and revision_ci_run is None and backend_run is None, "external_install_requires_fresh_auth")
        published_floor = validate_external_install_revision(ledger, candidate, gate, workflow_sha)
    elif revision_ci_run is not None or backend_run is not None:
        require(not allow_unverified_auth, "compatible_install_requires_auth")
        compatible_revision(candidate, workflow_sha, gate, revision_ci_run=revision_ci_run, backend_run=backend_run)
    else:
        validate_install_revision(candidate, workflow_sha, gate)
    run = gate.api(f"actions/runs/{install_run_id}")
    require(run.get("id") == install_run_id and run.get("path") == ".github/workflows/"+INSTALL_WORKFLOW
            and run.get("event") == "workflow_dispatch" and run.get("head_sha") == workflow_sha
            and run.get("head_branch") == "main" and run.get("status") == "in_progress"
            and run.get("run_attempt") == 1 and (run.get("actor") or {}).get("login") == gate.OWNER
            and (run.get("triggering_actor") or {}).get("login") == gate.OWNER,
            "install_run_identity_mismatch")
    if allow_unverified_auth is True:
        require(not preflight_only and run.get("display_title") ==
                f"Android RC install-lab-only version {candidate.version_code} artifact {expected_artifact_id}",
                "lab_only_authorization_mismatch")
    state = ledger.read(candidate.candidate_id)
    require(state.get("allocated") == asdict(candidate), "candidate_not_allocated")
    signed = state.get("signed", {})
    require(signed.get("artifact_id") == expected_artifact_id
            and signed.get("apk_sha256") == expected_digest
            and signed.get("certificate_sha256") == expected_certificate, "signed_evidence_mismatch")
    artifact = SignedArtifact(candidate,expected_digest,expected_certificate,
                              expected_artifact_id,signed.get("run_id"))
    if not external:
        validate_signing_revision(candidate,signed.get("workflow_sha"),gate)
    sign_run = gate.api(f"actions/runs/{artifact.signing_run_id}")
    require(sign_run.get("conclusion") == "success" and sign_run.get("run_attempt") == 1
            and sign_run.get("path") == ".github/workflows/android-release-candidate-sign.yml"
            and sign_run.get("head_sha") == signed["workflow_sha"]
            and sign_run.get("event") == "workflow_dispatch" and sign_run.get("head_branch") == "main"
            and (sign_run.get("actor") or {}).get("login") == gate.OWNER
            and (sign_run.get("triggering_actor") or {}).get("login") == gate.OWNER,
            "signing_run_mismatch")
    meta = gate.api(f"actions/artifacts/{artifact.artifact_id}")
    require(meta.get("expired") is False and meta.get("name") == f"signed-release-candidate-{artifact.signing_run_id}"
            and (meta.get("workflow_run") or {}).get("id") == artifact.signing_run_id
            and (meta.get("workflow_run") or {}).get("head_sha") == signed["workflow_sha"],
            "signed_artifact_unavailable")
    if external:
        require(all(r.get("repository", {}).get("id") == SigningBackend.REPOSITORY_ID
                    and r.get("head_repository", {}).get("id") == SigningBackend.REPOSITORY_ID
                    for r in (run, sign_run)) and meta.get("id") == artifact.artifact_id
                and (meta.get("workflow_run") or {}).get("repository_id") == SigningBackend.REPOSITORY_ID
                and (meta.get("workflow_run") or {}).get("head_repository_id") == SigningBackend.REPOSITORY_ID
                and sign_run.get("status") == "completed"
                and run.get("display_title") == f"Android RC {('preflight' if preflight_only else 'install')} version {candidate.version_code} artifact {expected_artifact_id} from {candidate.repository}",
                "external_physical_origin_unverified")
    apk = _private_artifact_dir(artifact_dir) / f"{candidate.candidate_id}.apk"
    import os
    require(apk.is_file() and not apk.is_symlink() and apk.stat().st_uid == os.getuid()
            and apk.stat().st_mode & 0o077 == 0 and 10000 < apk.stat().st_size < 104857600,
            "invalid_local_candidate")
    require(hashlib.sha256(apk.read_bytes()).hexdigest() == artifact.apk_sha256
            and certificate_sha256(apk) == artifact.certificate_sha256, "local_candidate_mismatch")
    serial = usb.authorized_usb(call)
    observation = None
    if external and workflow_sha != signed["workflow_sha"]:
        from gway_remote.android_rc_observation import verified_observation, check_device, observation_id, bind_usb
        observation = verified_observation(ledger, candidate, workflow_sha)
        check_device(observation, serial, device.status(serial)["model"])
        call = bind_usb(call, serial)
        original_file = apk.stat()
    if fresh_check is not None:
        device.wake_if_needed(serial=serial)
    screen = device.screen_state(serial)
    require(screen.get("screen_on") is True and screen.get("locked") is False, "device_locked_or_unknown")
    before = inspect(usb.PRODUCTION,call=call)
    require(before.get("package") == PACKAGE and before.get("certificate_sha256") == expected_certificate,
            "installed_signer_mismatch")
    require(type(before.get("version_code")) is int and before["version_code"] <= candidate.version_code,
            "version_not_increasing")
    # Authentication is observed independently; never infer success from authorization to install.
    authenticated = fresh_check(device, serial) if fresh_check else health_is_authenticated(device.ui_tree(serial))
    require(isinstance(before.get("apk_sha256"),str) and HEX.fullmatch(before["apk_sha256"]),
            "installed_identity_unknown")
    require(before["version_code"] < candidate.version_code or before["apk_sha256"] == artifact.apk_sha256,
            "version_not_increasing")
    receipt = {"candidate_id":candidate.candidate_id,"device":"gway-001",
               "artifact_id":artifact.artifact_id,"apk_sha256":artifact.apk_sha256,
               "certificate_sha256":artifact.certificate_sha256,"installed_before":before,
               "credential_before":authenticated,
               "authenticated_acceptance":"pending",
               "installation_without_verified_auth":not authenticated and allow_unverified_auth is True}
    if external:
        require(ledger.db.execute("SELECT MAX(version) FROM candidate").fetchone()[0] == candidate.version_code,
                "external_candidate_superseded")
        prior = state.get("installed")
        baseline = upgrade_bridge_plan(ledger, candidate,
            installed={**(prior["installed_before"] if prior else before), "device": "gway-001"},
            published_version=published_floor, executor=workflow_sha)
        if observation:
            receipt.update(observation_id=observation_id(observation), executor=workflow_sha,
                           signing_revision=signed["workflow_sha"])
        receipt.update(source_repository=candidate.repository, source_repository_id=candidate.repository_id,
                       signing_run_id=artifact.signing_run_id, baseline_candidate_id=baseline["baseline_candidate_id"])
    if preflight_only:
        return {**receipt,"status":"ready" if authenticated or allow_unverified_auth is True else "blocked",
                "reason":None if authenticated or allow_unverified_auth is True else "credential_missing_or_unverified"}
    action = plan_lab_install(artifact,installed=before,pinned_certificate=expected_certificate,
                              device="gway-001",lab_authorized=True,
                              credential_present=authenticated,screen_unlocked=True,
                              allow_unverified_auth=allow_unverified_auth)
    prior = state.get("installed")
    if prior is not None:
        require(action == "verify_noop" and prior.get("installed_after") == before,
                "installed_evidence_conflict")
        if fresh_check is not None and not allow_unverified_auth:
            health = ledger.read_upgrade_health(candidate.candidate_id)
            require(health is not None and authenticated, "upgrade_health_unverified_reconcile")
            return {**prior, "upgrade_health": health}
        return prior
    require(action == "incremental_update", "install_uncertain_reconcile_before_retry")
    canary_before = usb.require_success(call(["/usr/bin/adb","-s",serial,"shell","pm","path",usb.CANARY],30),
                                         "canary_path_unverified")
    require(canary_before.startswith("package:"), "canary_path_unverified")
    # Persist the install intent BEFORE ADB. Unknown outcomes are never replayed.
    inputs = {"workflow_sha":workflow_sha,"artifact_id":artifact.artifact_id,
              "apk_sha256":artifact.apk_sha256}
    if external:
        inputs = install_inputs(candidate, signed, workflow_sha, ledger=ledger)
        require(inspect(usb.PRODUCTION, call=call) == before, "upgrade_baseline_changed")
    new, recorded_run = ledger.claim_dispatch(candidate.candidate_id,"installed",inputs)
    require(new and recorded_run is None, "install_uncertain_reconcile_before_retry")
    ledger.bind_dispatch(candidate.candidate_id,"installed",install_run_id)
    require(gate.api("branches/main")["commit"]["sha"] == workflow_sha, "candidate_superseded")
    if external:
        require(ExternalGate(gate).api("branches/main")["commit"]["sha"] == candidate.source_sha,
                "external_candidate_superseded")
        require(ledger.db.execute("SELECT MAX(version) FROM candidate").fetchone()[0] == candidate.version_code,
                "external_candidate_superseded")
    require(usb.authorized_usb(call) == serial, "usb_identity_changed")
    if observation:
        require(not apk.is_symlink() and os.path.samestat(original_file, apk.stat())
                and apk.stat().st_size == original_file.st_size and apk.stat().st_mode & 0o077 == 0
                and apk.stat().st_uid == os.getuid() and apk.stat().st_nlink == 1
                and hashlib.sha256(apk.read_bytes()).hexdigest() == artifact.apk_sha256,
                "observed_artifact_changed")
        require(device.screen_state(serial).get("locked") is False, "device_locked_or_unknown")
    result = call(["/usr/bin/adb","-s",serial,"install","-r",str(apk)],100)
    require(usb.adb_install_succeeded(result), "stable_install_unconfirmed_no_reset")
    require(usb.authorized_usb(call) == serial, "usb_identity_changed")
    after = inspect(usb.PRODUCTION,call=call)
    require(after.get("package") == PACKAGE and after.get("apk_sha256") == artifact.apk_sha256
            and after.get("certificate_sha256") == artifact.certificate_sha256
            and after.get("version_code") == candidate.version_code, "post_install_identity_mismatch")
    canary_after = usb.require_success(call(["/usr/bin/adb","-s",serial,"shell","pm","path",usb.CANARY],30),
                                        "canary_path_unverified")
    require(canary_before == canary_after, "canary_path_changed")
    # This is physical installation evidence, not authenticated module acceptance.
    receipt = {**receipt,"status":"installed","installed_after":after,
               "install_run_id":recorded_run or install_run_id,"operation":action,"canary_path_unchanged":True}
    ledger.record(candidate.candidate_id,"installed",receipt)
    if fresh_check is not None and authenticated:
        try:
            require(usb.authorized_usb(call) == serial, "usb_identity_changed")
            post = fresh_check(device, serial)
            require(usb.authorized_usb(call) == serial, "usb_identity_changed")
            health = ledger.record_upgrade_health(candidate, run_id=install_run_id, post_authenticated=post)
        except (ValueError, RuntimeError, OSError):
            return {**receipt, "status": "blocked", "reason": "post_install_authentication_unverified"}
        return {**receipt, "upgrade_health": health}
    return receipt


def reconciliation_status(ledger, candidate, *, artifact_dir, gate):
    """Read-only checkpoint, not admission for installation or publication."""
    import base64
    import os
    state = ledger.read(candidate.candidate_id)
    require(state.get("allocated") == asdict(candidate), "candidate_not_allocated")
    main_sha = gate.api("branches/main")["commit"]["sha"]
    require(isinstance(main_sha, str) and SHA.fullmatch(main_sha), "invalid_main_revision")
    workflow = gate.api(f"contents/.github/workflows/android.yml?ref={main_sha}")
    require(workflow.get("encoding") == "base64", "publication_policy_unknown")
    source = base64.b64decode(workflow["content"], validate=False).decode("utf-8")
    held = "ANDROID_PUBLICATION_HOLD_718" in source
    signed = state.get("signed")
    verified = False
    blockers = []
    if signed:
        artifact = SignedArtifact(candidate, signed["apk_sha256"], signed["certificate_sha256"],
                                  signed["artifact_id"], signed["run_id"])
        apk = _private_artifact_dir(artifact_dir) / f"{candidate.candidate_id}.apk"
        if (apk.is_file() and not apk.is_symlink() and apk.stat().st_uid == os.getuid()
                and apk.stat().st_mode & 0o077 == 0 and 10000 < apk.stat().st_size < 104857600):
            from gway_remote.android_canary_certificate import certificate_sha256
            verified = (hashlib.sha256(apk.read_bytes()).hexdigest() == artifact.apk_sha256
                        and certificate_sha256(apk) == artifact.certificate_sha256)
    if not verified:
        blockers.append("signed_artifact_unverified")
    if main_sha != candidate.source_sha:
        blockers.append("candidate_superseded")
    if "installed" not in state:
        blockers.append("installation_missing")
    elif state["installed"].get("credential_before") is not True:
        blockers.append("authenticated_upgrade_baseline_missing")
    upgrade_health = ledger.read_upgrade_health(candidate.candidate_id)
    chain = ledger.consecutive_upgrade_health(candidate)
    if state.get("installed", {}).get("credential_before") is True:
        if upgrade_health is None:
            blockers.append("post_install_authentication_missing")
        elif chain is None:
            blockers.append("consecutive_upgrade_health_missing")
    if "accepted" not in state:
        blockers.append("authenticated_acceptance_missing")
    if "approved" not in state:
        blockers.append("publication_approval_missing")
    if held:
        blockers.append("publication_held")
    return {"candidate_id": candidate.candidate_id, "version_code": candidate.version_code,
            "source_sha": candidate.source_sha, "current_main": main_sha,
            "recorded_stages": [stage for stage in (*STAGES[:5], "review_ready", *STAGES[5:]) if stage in state],
            "upgrade_health": upgrade_health,
            "consecutive_upgrade_health": chain,
            "local_signed_artifact_verified": verified, "publication_hold": held,
            "blockers": blockers, "admission": False}


def main(argv=None):
    """Owner-side entrypoint for the pre-install candidate stages only."""
    import argparse
    from pathlib import Path
    import os
    from gway_remote import android_release_gate as gate
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ledger", type=Path, required=True)
    parser.add_argument("--sha", required=True)
    parser.add_argument("--tree", required=True)
    parser.add_argument("--version", type=int, required=True)
    parser.add_argument("--repository", choices=("arthexis/gway-remote", EXTERNAL_REPOSITORY), default="arthexis/gway-remote")
    sub = parser.add_subparsers(dest="action", required=True)
    allocate = sub.add_parser("allocate")
    allocate.add_argument("--published-version", type=int, required=True)
    allocate.add_argument("--installed-version", type=int, required=True)
    for action in ("dispatch", "reconcile"):
        command = sub.add_parser(action)
        command.add_argument("stage", choices=("built", "signed"))
        if action == "reconcile":
            command.add_argument("--certificate")
            command.add_argument("--artifact-dir", type=Path)
        else:
            command.add_argument("--workflow-sha")
    sub.add_parser("status")
    checkpoint = sub.add_parser("reconciliation-status")
    checkpoint.add_argument("--artifact-dir", type=Path, required=True)
    lab = sub.add_parser("lab-install")
    lab.add_argument("--artifact-dir", type=Path, required=True)
    lab.add_argument("--workflow-sha", required=True)
    lab.add_argument("--run-id", type=int, required=True)
    lab.add_argument("--artifact-id", type=int, required=True)
    lab.add_argument("--digest", required=True)
    lab.add_argument("--certificate", required=True)
    lab.add_argument("--revision-ci-run", type=int)
    lab.add_argument("--backend-run", type=int)
    lab.add_argument("--preflight-only", action="store_true")
    lab.add_argument("--allow-unverified-auth", action="store_true")
    args = parser.parse_args(argv)
    external = args.repository == EXTERNAL_REPOSITORY
    candidate = (RepositoryCandidate if external else Candidate)(args.sha, args.tree, args.version, f"0.2.{args.version}")
    if external:
        from gway_remote.android_rc_external import (ExternalGate, canonical_ledger, reviewed_source,
                                                         require_external_build_enabled)
        require(args.action in ("allocate", "status", "lab-install"), "external_candidate_requires_origin_adapter")
        if args.action != "lab-install":
            canonical_ledger(args.ledger)
            gate = ExternalGate(gate)
        else:
            from gway_remote.android_rc_external import canonical_lab_ledger
            canonical_lab_ledger(args.ledger)
            require(not args.allow_unverified_auth, "external_install_requires_fresh_auth")
        if args.action == "allocate":
            require_external_build_enabled(gate)
            reviewed_source(gate, candidate)
    os.umask(0o077)
    path = args.ledger
    require(path.is_absolute() and path.parent.is_dir() and not path.is_symlink(),
            "invalid_ledger_path")
    require(not path.exists() or (path.is_file() and path.stat().st_mode & 0o077 == 0
                                  and path.stat().st_uid == os.getuid()), "insecure_ledger_path")
    if args.action == "reconciliation-status":
        require(path.is_file(), "candidate_ledger_missing")
    ledger = CandidateLedger(path, read_only=args.action == "reconciliation-status" or (external and args.action == "status"))
    try:
        if args.action == "allocate":
            require(gate.api("branches/main")["commit"]["sha"] == candidate.source_sha,
                    "candidate_superseded")
            require(gate.api(f"git/commits/{candidate.source_sha}")["tree"]["sha"] == candidate.source_tree,
                    "source_tree_mismatch")
            result = {"candidate_id":candidate.candidate_id,
                      "allocated":ledger.allocate(candidate,published_version=args.published_version,
                                                   installed_version=args.installed_version)}
        elif args.action == "dispatch":
            # Only an existing local reservation can request a run.
            built = ledger.read(candidate.candidate_id).get("built", {})
            result = {"run_id":dispatch_candidate(ledger,candidate,args.stage,
                       artifact_id=built.get("artifact_id"),build_run_id=built.get("run_id"),workflow_sha=args.workflow_sha)}
        elif args.action == "reconcile":
            result = reconcile_artifact(ledger,candidate,args.stage,pinned_certificate=args.certificate,artifact_dir=args.artifact_dir)
        elif args.action == "lab-install":
            from gway_remote.mcp_android import Device, _device_session
            from gway_remote.android_rc_health import fresh_health, restore_sleep
            from gway_remote.android_execution_contract import budget
            with _device_session():
                device = Device()
                serial = device.serial()
                initial = device.screen_state(serial)
                automatic = external or (not args.preflight_only and not args.allow_unverified_auth)
                try:
                    with budget(seconds=390):
                        result = install_stable_candidate(ledger,candidate,artifact_dir=args.artifact_dir,
                                   workflow_sha=args.workflow_sha,install_run_id=args.run_id,
                                   expected_artifact_id=args.artifact_id,expected_digest=args.digest,
                                   expected_certificate=args.certificate,preflight_only=args.preflight_only,
                                   allow_unverified_auth=args.allow_unverified_auth,device=device,
                                   fresh_check=fresh_health if automatic else None,
                                   revision_ci_run=args.revision_ci_run, backend_run=args.backend_run)
                finally:
                    if automatic and initial.get("screen_on") is False:
                        try:
                            restored = restore_sleep(device, serial)
                        except (ValueError, RuntimeError, OSError):
                            restored = False
                if automatic and initial.get("screen_on") is False:
                    result = {**result, "sleep_restored": restored}
                    if not restored:
                        result = {**result, "status": "blocked", "reason": "sleep_restore_unverified"}
        elif args.action == "reconciliation-status":
            result = reconciliation_status(ledger, candidate, artifact_dir=args.artifact_dir, gate=gate)
        else:
            result = {"candidate_id":candidate.candidate_id,"evidence":ledger.read(candidate.candidate_id)}
        print(json.dumps(result,sort_keys=True))
    finally:
        ledger.close()


if __name__ == "__main__":
    main()
