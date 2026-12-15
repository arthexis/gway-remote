import hashlib
import json
from dataclasses import asdict, replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
import zipfile

from gway_remote.android_release_candidate import Candidate, RepositoryCandidate, CandidateLedger
from gway_remote.android_rc_external import advance_unsigned, build_inputs, verified_archive


class ExternalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)
        self.ledger = CandidateLedger(self.path / "ledger.sqlite")
        self.addCleanup(self.ledger.close)
        self.legacy = Candidate("a"*40, "b"*40, 819, "0.2.819")
        self.c = RepositoryCandidate("a"*40, "b"*40, 820, "0.2.820")
        self.ledger.allocate(self.legacy, published_version=816, installed_version=818)

    def allocate(self):
        return self.ledger.allocate(self.c, published_version=816, installed_version=818)

    def test_identity_and_one_global_version_floor(self):
        before = self.ledger.read(self.legacy.candidate_id)
        old_digest = hashlib.sha256(json.dumps(asdict(self.legacy), sort_keys=True,
                                               separators=(",", ":")).encode()).hexdigest()
        self.assertEqual(old_digest, self.legacy.candidate_id)
        self.assertNotEqual(RepositoryCandidate(**asdict(self.legacy)).candidate_id, old_digest)
        with self.assertRaisesRegex(ValueError, "version_already_reserved"):
            self.ledger.allocate(RepositoryCandidate(**asdict(self.legacy)),
                                 published_version=816, installed_version=818)
        self.assertTrue(self.allocate())
        self.assertFalse(self.allocate())
        with self.assertRaisesRegex(ValueError, "version_already_reserved"):
            self.ledger.allocate(Candidate(self.c.source_sha,self.c.source_tree,820,"0.2.820"),
                                 published_version=816, installed_version=818)
        self.assertEqual(self.ledger.read(self.legacy.candidate_id), before)
        with self.assertRaises(ValueError):
            replace(self.c, repository_id=1234)

    def test_unbound_intent_never_replayed_and_legacy_stages_blocked(self):
        self.allocate()
        self.assertEqual(self.ledger.claim_dispatch(self.c.candidate_id,"built",build_inputs(self.c)), (True,None))
        gate = Mock()
        with patch("gway_remote.android_rc_external.reviewed_source"):
            with self.assertRaisesRegex(ValueError,"dispatch_uncertain_reconcile_before_retry"):
                advance_unsigned(self.ledger,self.c,gate)
        gate.create_run.assert_not_called()
        for stage in ("signed","installed"):
            with self.assertRaises(ValueError):
                self.ledger.claim_dispatch(self.c.candidate_id,stage,{})
            with self.assertRaises(ValueError):
                self.ledger.record(self.c.candidate_id,stage,{"fake":True})

    def fixture(self, path, **change):
        apk = b"synthetic unsigned bytes"
        payload = {**asdict(self.c),"candidate_id":self.c.candidate_id,
                   "build_workflow_sha":self.c.source_sha,"build_run_id":31,
                   "unsigned_sha256":hashlib.sha256(apk).hexdigest(),**change}
        with zipfile.ZipFile(path,"w") as archive:
            archive.writestr("manifest.json",json.dumps(payload))
            archive.writestr("gway-remote-unsigned.apk",apk)
        return payload["unsigned_sha256"]

    def test_manifest_exact_binding(self):
        path = self.path/"fixture.zip"
        digest = self.fixture(path)
        self.assertEqual(verified_archive(path,self.c,31),digest)
        for change in ({"repository_id":1},{"build_run_id":32},{"source_tree":"e"*40},
                       {"unsigned_sha256":"e"*64},{"version_code":821},{"candidate_id":"f"*64}):
            self.fixture(path,**change)
            with self.assertRaisesRegex(ValueError,"external_manifest_mismatch"):
                verified_archive(path,self.c,31)

    def test_artifact_metadata_and_immutable_receipt(self):
        from gway_remote.android_rc_external import artifact_matches, reconcile_unsigned
        self.allocate()
        self.ledger.claim_dispatch(self.c.candidate_id,"built",build_inputs(self.c))
        self.ledger.bind_dispatch(self.c.candidate_id,"built",31)
        row = {"id":34,"name":"unsigned-release-candidate-31","expired":False,
               "workflow_run":{"id":31,"repository_id":self.c.repository_id,
               "head_repository_id":self.c.repository_id,"head_sha":self.c.source_sha,"head_branch":"main"}}
        fixture_path = self.path/"metadata.zip"
        self.fixture(fixture_path)
        row["size_in_bytes"] = fixture_path.stat().st_size
        row["digest"] = "sha256:" + hashlib.sha256(fixture_path.read_bytes()).hexdigest()
        gate=Mock()
        gate.api.side_effect=lambda path: {"total_count":1,"artifacts":[row]} if "runs/" in path else row
        gate.download_artifact.side_effect=lambda aid,path: path.write_bytes(fixture_path.read_bytes())
        with patch("gway_remote.android_rc_contracts.successful_run"):
            result=reconcile_unsigned(self.ledger,self.c,gate,31,34)
            self.assertEqual(result,reconcile_unsigned(self.ledger,self.c,gate,31,34))
            self.assertEqual(self.ledger.read(self.c.candidate_id)["built"],result)
            row["workflow_run"]["head_repository_id"]=1
            with self.assertRaisesRegex(ValueError,"external_artifact_identity_mismatch"):
                reconcile_unsigned(self.ledger,self.c,gate,31,34)
        with self.assertRaises(ValueError):
            self.ledger.record(self.c.candidate_id,"signed",{"fake":True})

    def test_concurrent_origins_share_atomic_version_floor(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        barrier = Barrier(2)
        legacy = Candidate("c"*40, "d"*40, 820, "0.2.820")
        def reserve(c):
            ledger = CandidateLedger(self.path / "ledger.sqlite")
            try:
                barrier.wait(timeout=5)
                return ledger.allocate(c, published_version=816, installed_version=818)
            except ValueError as exc:
                self.assertEqual(str(exc), "version_already_reserved")
                return False
            finally:
                ledger.close()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(reserve, (legacy, self.c)))
        self.assertEqual(sorted(results), [False, True])
        self.assertEqual(self.ledger.db.execute("SELECT count(*) FROM candidate WHERE version=820").fetchone()[0], 1)

    def test_explicit_adoption_requires_unique_exact_run(self):
        from gway_remote.android_rc_external import WORKFLOW
        self.allocate()
        self.ledger.claim_dispatch(self.c.candidate_id, "built", build_inputs(self.c))
        gate = Mock()
        title = f"Android RC build {self.c.source_sha} version {self.c.version_code}"
        row = {"id":31,"status":"in_progress","display_title":title}
        with patch("gway_remote.android_rc_external.reviewed_source"), \
             patch("gway_remote.android_rc_coordinator.list_runs", return_value=[row, {**row,"id":32}]), \
             patch("gway_remote.android_rc_coordinator.verified_run", return_value=row):
            with self.assertRaisesRegex(ValueError, "external_adoption_ambiguous"):
                advance_unsigned(self.ledger,self.c,gate,adopt_run=31)
        with patch("gway_remote.android_rc_external.reviewed_source"), \
             patch("gway_remote.android_rc_coordinator.list_runs", return_value=[row]), \
             patch("gway_remote.android_rc_coordinator.verified_run", return_value=row):
            result = advance_unsigned(self.ledger,self.c,gate,adopt_run=31)
        self.assertEqual(result["run_id"],31)
        self.assertEqual(result["status"],"waiting")
        gate.create_run.assert_not_called()

    def test_exact_run_origin(self):
        from gway_remote.android_rc_external import ExternalGate, WORKFLOW
        origin = {"id":self.c.repository_id, "full_name":self.c.repository}
        run = {"id":31,"repository":origin,"head_repository":origin,
               "path":".github/workflows/"+WORKFLOW,"event":"workflow_dispatch",
               "head_sha":self.c.source_sha,"head_branch":"main"}
        gate = ExternalGate(Mock())
        gate.verify_run_identity(run,WORKFLOW,31,"workflow_dispatch",self.c.source_sha)
        for key, value in (("repository",{**origin,"id":1}),("head_repository",{**origin,"id":1}),
                           ("head_sha","f"*40),("event","push"),("id",32)):
            with self.assertRaisesRegex(ValueError,"external_run_identity_mismatch"):
                gate.verify_run_identity({**run,key:value},WORKFLOW,31,"workflow_dispatch",self.c.source_sha)

    def signing_environment(self):
        return dict(EXPECTED_SHA=self.c.source_sha, WORKFLOW_SHA="f"*40,
            APPROVED_SOURCE=self.c.source_sha, APPROVED_WORKFLOW="f"*40,
            APPROVED_VERSION="820", BUILD_RUN="31", APPROVED_RUN="31",
            ARTIFACT_ID="34", APPROVED_ARTIFACT="34", APPROVED_DIGEST="c"*64,
            APPROVED_SOURCE_TREE=self.c.source_tree, APPROVED_CANDIDATE_ID=self.c.candidate_id,
            SOURCE_REPOSITORY=self.c.repository, APPROVED_REPOSITORY=self.c.repository,
            APPROVED_REPOSITORY_ID=str(self.c.repository_id), BUILD_WORKFLOW_SHA=self.c.source_sha,
            GITHUB_SHA="f"*40, GITHUB_REPOSITORY="arthexis/gway-remote",
            GITHUB_REPOSITORY_ID="1412159708", GITHUB_REF="refs/heads/main", GITHUB_ACTOR="arthexis",
            GITHUB_TRIGGERING_ACTOR="arthexis", GITHUB_RUN_ATTEMPT="1", ENABLED="true",
            EXTERNAL_SIGNING_ENABLED="true")

    def test_external_signer_explicit_origin_pins(self):
        from gway_remote.android_rc_external import verify_signing_input, SigningBackend
        backend = Mock(spec=SigningBackend)
        backend.REPO=SigningBackend.REPO
        backend.REPOSITORY_ID=SigningBackend.REPOSITORY_ID
        gate=Mock()
        valid=self.signing_environment()
        for key,value in (("EXTERNAL_SIGNING_ENABLED",""),("APPROVED_REPOSITORY_ID","1"),
            ("GITHUB_RUN_ATTEMPT","2"),("APPROVED_CANDIDATE_ID","0"*64),
            ("APPROVED_ARTIFACT","35"),("APPROVED_SOURCE_TREE","d"*40),
            ("BUILD_WORKFLOW_SHA","c"*40),("GITHUB_SHA","c"*40),("SOURCE_REPOSITORY","other/repo")):
            with self.subTest(key=key), self.assertRaises(ValueError):
                verify_signing_input({**valid,key:value},backend,gate,self.path/"input")
        backend.api.assert_not_called()
        gate.api.assert_not_called()

    def test_signing_compatibility_and_reference_floor(self):
        from gway_remote.android_rc_external import verify_signing_input, SigningBackend
        backend = Mock(spec=SigningBackend)
        backend.REPO=SigningBackend.REPO
        backend.REPOSITORY_ID=SigningBackend.REPOSITORY_ID
        backend.api.side_effect=lambda path: {"full_name":backend.REPO,"id":backend.REPOSITORY_ID} if path=="" else {"tag_name":"android-v0.2.820","draft":False,"prerelease":False}
        gate=Mock()
        env=self.signing_environment()
        with patch("gway_remote.android_rc_contracts.protected_review_main"), \
             patch("gway_remote.android_rc_external.reviewed_source"), \
             patch("gway_remote.android_rc_external._tree_path",side_effect=["b"*40,"c"*40]):
            with self.assertRaisesRegex(ValueError,"external_application_compatibility_unverified"):
                verify_signing_input(env,backend,gate,self.path/"input")
        with patch("gway_remote.android_rc_contracts.protected_review_main"), \
             patch("gway_remote.android_rc_external.reviewed_source"), \
             patch("gway_remote.android_rc_external._tree_path",return_value="b"*40):
            with self.assertRaisesRegex(ValueError,"external_signing_version_floor_unverified"):
                verify_signing_input(env,backend,gate,self.path/"input")
        gate.download_artifact.assert_not_called()

    def test_signer_admission_and_fresh_pointer_check(self):
        from gway_remote.android_rc_external import verify_signing_input, SigningBackend
        backend=Mock(spec=SigningBackend)
        backend.REPO=SigningBackend.REPO
        backend.REPOSITORY_ID=SigningBackend.REPOSITORY_ID
        backend.api.side_effect=lambda path: {
            "":{"full_name":backend.REPO,"id":backend.REPOSITORY_ID},
            "releases/latest":{"tag_name":"android-v0.2.816","draft":False,"prerelease":False},
            "branches/main":{"commit":{"sha":"f"*40}}}[path]
        gate=Mock()
        gate.api.return_value={"commit":{"sha":self.c.source_sha}}
        env=self.signing_environment()
        with patch("gway_remote.android_rc_contracts.protected_review_main"), \
             patch("gway_remote.android_rc_external.reviewed_source"), \
             patch("gway_remote.android_rc_external._tree_path",return_value="b"*40), \
             patch("gway_remote.android_rc_external.verified_unsigned_artifact",return_value=env["APPROVED_DIGEST"]) as verify, \
             patch("gway_remote.android_rc_external.require_unsigned_apk"):
            self.assertEqual(verify_signing_input(env,backend,gate,self.path/"input"),self.c)
            verify.assert_called_once_with(self.c,gate,31,34,destination=self.path/"input")
            gate.api.return_value={"commit":{"sha":"0"*40}}
            with self.assertRaisesRegex(ValueError,"external_signing_main_moved"):
                verify_signing_input(env,backend,gate,self.path/"input")

    def test_unsigned_apk_signature_rejection(self):
        from gway_remote.android_rc_external import require_unsigned_apk
        apk=self.path/"unsigned.apk"
        with zipfile.ZipFile(apk,"w") as archive:
            archive.writestr("AndroidManifest.xml",b"fixture")
        require_unsigned_apk(apk)
        with zipfile.ZipFile(apk,"a") as archive:
            archive.writestr("META-INF/TEST.RSA",b"fixture")
        with self.assertRaisesRegex(ValueError,"unexpected_v1_signature"):
            require_unsigned_apk(apk)

    def signed_fixture(self):
        from gway_remote.android_rc_external import signing_inputs
        self.allocate()
        built={"repository":self.c.repository,"repository_id":self.c.repository_id,
               "candidate_id":self.c.candidate_id,"run_id":31,"artifact_id":34,
               "unsigned_sha256":"c"*64,"workflow_sha":self.c.source_sha}
        self.ledger.claim_dispatch(self.c.candidate_id,"built",build_inputs(self.c))
        self.ledger.bind_dispatch(self.c.candidate_id,"built",31)
        self.ledger.record(self.c.candidate_id,"built",built)
        revision="f"*40
        self.ledger.claim_dispatch(self.c.candidate_id,"signed",signing_inputs(self.c,built,revision))
        return built,revision

    def test_signed_archive_and_immutable_origin(self):
        from gway_remote.android_rc_external import verify_signed_archive, advance_signed
        built,revision=self.signed_fixture()
        self.ledger.bind_dispatch(self.c.candidate_id,"signed",41)
        apk=b"synthetic signed bytes"; cert="e"*64
        payload={**asdict(self.c),"candidate_id":self.c.candidate_id,"build_workflow_sha":self.c.source_sha,
                 "build_run_id":31,"unsigned_sha256":built["unsigned_sha256"],
                 "apk_sha256":hashlib.sha256(apk).hexdigest(),"certificate_sha256":cert,
                 "signing_workflow_sha":revision,"unsigned_artifact_id":34,"signing_run_id":41}
        path=self.path/"signed.zip"
        for index,change in enumerate(({},{"unsigned_artifact_id":35},{"repository_id":1},{"signing_run_id":42})):
            with zipfile.ZipFile(path,"w") as archive:
                archive.writestr("manifest.json",json.dumps({**payload,**change}))
                archive.writestr("gway-remote.apk",apk)
            output=self.path/f"apk-{index}"
            if change:
                with self.assertRaisesRegex(ValueError,"external_signed_manifest_mismatch"):
                    verify_signed_archive(path,self.c,built,revision,41,44,cert,output,lambda _:cert)
            else:
                evidence=verify_signed_archive(path,self.c,built,revision,41,44,cert,output,lambda _:cert)
                self.assertTrue(self.ledger.record(self.c.candidate_id,"signed",evidence))
                self.assertFalse(self.ledger.record(self.c.candidate_id,"signed",evidence))
                self.assertEqual(advance_signed(self.ledger,self.c,Mock(),self.path,revision=revision)["status"],
                                 "external_signed_install_not_admitted")
                with self.assertRaises(ValueError):
                    self.ledger.record(self.c.candidate_id,"signed",{**evidence,"artifact_id":45})
                with self.assertRaises(ValueError):
                    self.ledger.record(self.c.candidate_id,"installed",{"fake":True})

    def test_uncertain_sign_intent_no_replay(self):
        from gway_remote.android_rc_external import advance_signed
        _,revision=self.signed_fixture()
        gate=Mock()
        with self.assertRaisesRegex(ValueError,"dispatch_uncertain_reconcile_before_retry"):
            advance_signed(self.ledger,self.c,gate,self.path,revision=revision)
        gate.create_run.assert_not_called()


    def test_upgrade_bridge_read_only(self):
        from gway_remote.android_rc_external import upgrade_bridge_plan
        old_digest="d"*64; certificate="e"*64
        self.ledger.record(self.legacy.candidate_id,"built",{"run_id":10})
        self.ledger.record(self.legacy.candidate_id,"signed",{"apk_sha256":old_digest,"certificate_sha256":certificate})
        installed={"device":"gway-001","package":self.c.package,"version_code":819,
                   "apk_sha256":old_digest,"certificate_sha256":certificate}
        self.ledger.record(self.legacy.candidate_id,"installed",{"device":"gway-001","status":"installed",
            "apk_sha256":old_digest,"certificate_sha256":certificate,"installed_after":installed})
        built,revision=self.signed_fixture()
        self.ledger.bind_dispatch(self.c.candidate_id,"signed",41)
        self.ledger.record(self.c.candidate_id,"signed",{"repository":self.c.repository,
            "repository_id":self.c.repository_id,"candidate_id":self.c.candidate_id,"run_id":41,
            "artifact_id":44,"apk_sha256":"f"*64,"certificate_sha256":certificate,
            "workflow_sha":revision,"unsigned_artifact_id":34,"unsigned_sha256":built["unsigned_sha256"],
            "build_run_id":31,"signing_repository_id":1412159708})
        before=self.ledger.read(self.c.candidate_id)
        plan=upgrade_bridge_plan(self.ledger,self.c,installed=installed,published_version=816)
        self.assertEqual((plan["from_version"],plan["to_version"]),(819,820))
        self.assertFalse(plan["install_authorized"])
        self.assertFalse(plan["publication_admission"])
        self.assertEqual(plan["legacy_release_repository"],"arthexis/gway-remote")
        self.assertEqual(self.ledger.read(self.c.candidate_id),before)
        for change in ({"device":"other"},{"certificate_sha256":"c"*64},{"apk_sha256":"a"*64}):
            with self.assertRaises(ValueError):
                upgrade_bridge_plan(self.ledger,self.c,installed={**installed,**change},published_version=816)
        with self.assertRaises(ValueError):
            upgrade_bridge_plan(self.ledger,self.c,installed=installed,published_version=820)
