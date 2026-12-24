import base64
from contextlib import closing
import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from gway_remote.android_release_candidate import Candidate, SignedArtifact
from gway_remote.android_rc_acceptance import SMOKE_CHECKS, FULL_CHECKS, smoke_receipt, full_receipt
from gway_remote.android_rc_contracts import GROUPS
from gway_remote.android_rc_promotion import (CONFIRM, OWNER_CONFIRM, LAB_CONFIRM, HOLD_LINE, HOLD_REPAIR_PATHS, validate_revision,
    validate_full_receipt, verify_release_asset, publish_exact)


class PromotionTests(unittest.TestCase):
    def setUp(self):
        self.c = Candidate("a"*40, "b"*40, 800, "0.2.800")
        self.data = b"mock signed artifact"*1000
        self.digest = hashlib.sha256(self.data).hexdigest()
        self.a = SignedArtifact(self.c,self.digest,"d"*64,10,20)
        self.hosted = {"ci_run":31,"compose_run":32,"build_run":33,"contract_artifact_id":34,
                       "hosted_groups":dict.fromkeys(GROUPS,"pass")}
        self.full = full_receipt(self.a,30,smoke_receipt(self.a,30,dict.fromkeys(SMOKE_CHECKS,"pass")),self.hosted)
        self.old = HOLD_LINE+"\n# LEGACY_ANDROID_PUBLISHER_RETIRED\nname: Android APK\n"
        self.new = self.old.replace(HOLD_LINE+"\n","")
        self.tag = "android-v0.2.800"

    def policy_gate(self, current, source, files=None):
        gate = Mock()
        def api(path):
            if path == "branches/main":
                return {"commit":{"sha":current}}
            if path.startswith("git/commits/"):
                return {"tree":{"sha":self.c.source_tree}}
            if path.startswith("contents/"):
                value = source if path.endswith(current) else self.old
                return {"encoding":"base64","content":base64.b64encode(value.encode()).decode()}
            if path.startswith("compare/"):
                return {"status":"ahead","total_commits":1,"merge_base_commit":{"sha":self.c.source_sha},
                        "files":files or [{"filename":".github/workflows/android.yml","status":"modified"}]}
            raise AssertionError(path)
        gate.api.side_effect = api
        return gate

    def test_hold_and_narrow_removal(self):
        gate = self.policy_gate(self.c.source_sha,self.old)
        with self.assertRaisesRegex(ValueError,"publication_held"):
            validate_revision(self.c,self.c.source_sha,gate)
        revision = "e"*40
        validate_revision(self.c,revision,self.policy_gate(revision,self.new))
        with self.assertRaisesRegex(ValueError,"candidate_superseded"):
            validate_revision(self.c,revision,self.policy_gate(revision,self.new,
                [{"filename":"gway_remote/other.py","status":"modified"}]))
        with self.assertRaisesRegex(ValueError,"publication_policy_transition_unverified"):
            validate_revision(self.c,revision,self.policy_gate(revision,self.new+"# extra\n"))

    def test_protected_hold_repair_transition(self):
        revision = "e"*40
        rows = [{"filename":p,"status":"modified"} for p in sorted(HOLD_REPAIR_PATHS)]
        validate_revision(self.c, revision, self.policy_gate(revision,self.new,rows))
        for bad in (rows[:-1], rows+[{"filename":"gway_remote/api.py","status":"modified"}],
                    [dict(r,status="added") if r["filename"]=="gway_remote/deploy_impact.py" else r for r in rows]):
            with self.assertRaisesRegex(ValueError,"candidate_superseded"):
                validate_revision(self.c,revision,self.policy_gate(revision,self.new,bad))
        with self.assertRaisesRegex(ValueError,"publication_policy_transition_unverified"):
            validate_revision(self.c,revision,self.policy_gate(revision,self.new+"# extra\n",rows))

    def test_partial_cannot_pass_full_acceptance(self):
        validate_full_receipt(self.full,self.a,30,self.hosted)
        smoke = smoke_receipt(self.a,30,dict.fromkeys(SMOKE_CHECKS,"pass"))
        for bad in (smoke,dict(self.full,checks={"health":"pass"}),
                    dict(self.full,run_id=31),dict(self.full,screen_restored=False),
                    dict(self.full,physical_checks={}),
                    dict(self.full,hosted_evidence=dict(self.hosted, compose_run=99))):
            with self.assertRaisesRegex(ValueError,"full_acceptance_missing"):
                validate_full_receipt(bad,self.a,30,self.hosted)

    def release(self,draft=True):
        return {"id":40,"tag_name":self.tag,"target_commitish":self.c.source_sha,
                "draft":draft,"prerelease":False,
                "body":f"Android-Version-Code: {self.c.version_code}\nSource-Commit: {self.c.source_sha}\nAPK-SHA256: {self.digest}\nAcceptance-Run: 30\n",
                "assets":[{"name":"gway-remote.apk","state":"uploaded","digest":"sha256:"+self.digest}]}

    def test_asset_identity(self):
        r = self.release()
        verify_release_asset(self.a,r,draft=True,acceptance_run=30)
        for bad in (dict(r,target_commitish="f"*40),dict(r,assets=[]),dict(r,body=""),
                    dict(r,draft=False),dict(r,body=r["body"].replace("Android-Version-Code: 800\n",""))):
            with self.assertRaises(ValueError):
                verify_release_asset(self.a,bad,draft=True,acceptance_run=30)

    def test_explicit_confirmation_before_preflight(self):
        gate = Mock()
        with self.assertRaisesRegex(ValueError,"explicit_publication_authorization_required"):
            publish_exact(Mock(), self.c, revision=self.c.source_sha, acceptance_run=30,
                          artifact_dir=Path("/unused"),gate=gate,publish_run=40,
                          confirm="PLAN_ONLY",expected_digest=self.digest)
        gate.api.assert_not_called()
        gate.gh.assert_not_called()

    def test_draft_verify_publish_and_reconcile_without_reupload(self):
        gate, ledger = Mock(), Mock()
        ledger.db.execute.return_value = []
        gate.OWNER = "arthexis"
        gate.REPO = "arthexis/gway-remote"
        state = {}
        ledger.read.side_effect = lambda _: dict(state)
        ledger.record.side_effect = lambda _, stage, value: state.update({stage:value})
        rows, writes = [], []
        def api(path):
            if path.startswith("actions/runs/"):
                return {"status":"in_progress","run_attempt":1,"actor":{"login":"arthexis"},
                        "triggering_actor":{"login":"arthexis"},
                        "display_title":f"Promote RC 800 {self.digest} acceptance 30"}
            if path.startswith("git/matching-refs/"):
                return [{"ref":"refs/tags/"+self.tag}] if rows and not rows[0]["draft"] else []
            if path.startswith("commits/"):
                return {"sha":self.c.source_sha}
            if path in ("releases/latest","releases/40"):
                return rows[0]
            raise AssertionError(path)
        gate.api.side_effect = api
        gate.pages.side_effect = lambda _: list(rows)
        def gh(*args):
            action = args[1]
            if action == "create":
                self.assertEqual(Path(args[3]).read_bytes(),self.data)
                self.assertIn("--draft",args)
                writes.append("draft")
                rows.append(self.release())
            elif action == "download":
                self.assertTrue(rows)
                (Path(args[args.index("--dir")+1])/"gway-remote.apk").write_bytes(self.data)
                writes.append("verify")
            elif action == "edit":
                self.assertEqual(writes[-1],"verify")
                self.assertIn("--latest",args)
                writes.append("publish")
                rows[0]["draft"] = False
            else:
                raise AssertionError(args)
        gate.gh.side_effect = gh
        with tempfile.TemporaryDirectory() as tmp:
            apk = Path(tmp)/"signed.apk"
            apk.write_bytes(self.data)
            with patch("gway_remote.android_rc_promotion.preflight",return_value=(self.a,self.full,apk)), \
                 patch("gway_remote.android_rc_promotion.validate_revision"):
                kw = dict(revision=self.c.source_sha,acceptance_run=30,artifact_dir=apk.parent,
                          gate=gate,confirm=CONFIRM,expected_digest=self.digest)
                first = publish_exact(ledger,self.c,publish_run=41,**kw)
                self.assertEqual(writes,["draft","verify","publish","verify"])
                second = publish_exact(ledger,self.c,publish_run=42,**kw)
                self.assertEqual(first,second)
                self.assertEqual(writes,["draft","verify","publish","verify","verify"])
                self.assertEqual(state["approved"]["approval_run"],41)
                self.assertEqual(gate.pages.call_count,3)
                self.assertEqual(sum(c.args[0]=="releases/40" for c in gate.api.call_args_list),4)
                rows.clear()
                with self.assertRaisesRegex(ValueError,"publication_intent_uncertain"):
                    publish_exact(ledger,self.c,publish_run=43,**kw)
                self.assertEqual(writes.count("draft"),1)

    def test_lab_owner_review_exact_publish_and_resume(self):
        self.check_owner_review_exact_publish_and_resume(lab_run=34)

    def test_owner_review_exact_publish_and_resume(self):
        self.check_owner_review_exact_publish_and_resume()

    def check_owner_review_exact_publish_and_resume(self, *, lab_run=None):
        gate,ledger=Mock(),Mock()
        ledger.db.execute.return_value = []
        gate.OWNER="arthexis"; gate.REPO="arthexis/gway-remote"
        state={}; rows=[]; writes=[]
        ledger.read.side_effect=lambda _:dict(state)
        ledger.record.side_effect=lambda _,stage,value:state.update({stage:value})
        def api(path):
            if path.startswith("actions/runs/"):
                return {"status":"in_progress","run_attempt":1,"actor":{"login":"arthexis"},
                        "triggering_actor":{"login":"arthexis"},
                        "display_title":f"Promote RC 800 {self.digest} " +
                        (f"owner-tested 20 install {lab_run}" if lab_run else "owner-review 20")}
            if path.startswith("git/matching-refs/"):
                return [{"ref":"refs/tags/"+self.tag}] if rows and not rows[0]["draft"] else []
            if path.startswith("commits/"): return {"sha":self.c.source_sha}
            if path in ("releases/latest","releases/40"): return rows[0]
            raise AssertionError(path)
        gate.api.side_effect=api
        gate.pages.side_effect=lambda _:list(rows)
        def gh(*args):
            if args[1]=="create":
                self.assertEqual(Path(args[3]).read_bytes(),self.data)
                r=self.release()
                r["body"]=args[args.index("--notes")+1]
                rows.append(r); writes.append("draft")
            elif args[1]=="download":
                (Path(args[args.index("--dir")+1])/"gway-remote.apk").write_bytes(self.data)
                writes.append("verify")
            elif args[1]=="edit":
                self.assertEqual(writes[-1],"verify")
                rows[0]["draft"]=False; writes.append("publish")
            else: raise AssertionError(args)
        gate.gh.side_effect=gh
        with tempfile.TemporaryDirectory() as tmp:
            apk=Path(tmp)/"signed.apk"; apk.write_bytes(self.data)
            with patch("gway_remote.android_rc_promotion.preflight",return_value=(self.a,{},apk)), \
                 patch("gway_remote.android_rc_promotion.validate_revision"):
                kw=dict(revision=self.c.source_sha,acceptance_run=None,review_sign_run=20,
                        artifact_dir=apk.parent,gate=gate,confirm=OWNER_CONFIRM,expected_digest=self.digest)
                if lab_run:
                    kw.update(lab_install_run=lab_run)
                    with self.assertRaisesRegex(ValueError, "explicit_publication_authorization_required"):
                        publish_exact(ledger,self.c,publish_run=41,**kw)
                    kw["confirm"] = LAB_CONFIRM
                first=publish_exact(ledger,self.c,publish_run=41,**kw)
                self.assertEqual(writes,["draft","verify","publish","verify"])
                second=publish_exact(ledger,self.c,publish_run=42,**kw)
                self.assertEqual(first,second)
                self.assertEqual(first["review_mode"],"owner_review_v1")
                self.assertEqual(first["approval_run"],41)
                self.assertNotIn("acceptance_run",first)
                self.assertEqual(set(state),{"approved","published"} | ({"review_ready"} if lab_run else set()))
                if lab_run:
                    self.assertEqual(first["lab_install_run"], lab_run)
                    self.assertIn(f"Lab-Installation-Run: {lab_run}", rows[0]["body"])
                    self.assertIn("Physical-Acceptance: owner-tested (not automated)",rows[0]["body"])
                else:
                    self.assertIn("Physical-Acceptance: not run",rows[0]["body"])
                self.assertNotIn("Acceptance-Run:",rows[0]["body"])
                self.assertEqual(writes.count("draft"),1)
                with self.assertRaisesRegex(ValueError,"approved_digest_mismatch"):
                    publish_exact(ledger,self.c,publish_run=43,**dict(kw,expected_digest="f"*64))

    def test_owner_review_ready_reconciles_hosted_and_signed_identity(self):
        from dataclasses import asdict
        from gway_remote.android_rc_promotion import verify_owner_ready
        ledger=Mock()
        ready={"scope":"owner_review_ready_v1","candidate_id":self.c.candidate_id,
               "artifact_id":10,"apk_sha256":self.digest,"certificate_sha256":"d"*64,
               "signing_run_id":20,"hosted_evidence":self.hosted,"source_sha":self.c.source_sha}
        state={"allocated":asdict(self.c),"built":{"run_id":33},
               "signed":{"workflow_sha":self.c.source_sha},"review_ready":ready}
        ledger.read.return_value=state
        with patch("gway_remote.android_rc_coordinator.local_artifact",return_value=self.a), \
             patch("gway_remote.android_rc_coordinator.read_intent",return_value=None), \
             patch("gway_remote.android_rc_coordinator.tracked",return_value=None), \
             patch("gway_remote.android_rc_contracts.successful_run") as signed, \
             patch("gway_remote.android_rc_contracts.reconcile",return_value=self.hosted) as hosted:
            gate=Mock()
            self.assertEqual(verify_owner_ready(ledger,self.c,gate,Path("/unused"),review_sign_run=20),ready)
            signed.assert_called_once_with(gate,"android-release-candidate-sign.yml",20,self.c.source_sha,"sign")
            hosted.assert_called_once_with(gate,self.c,ci_run=31,compose_run=32,build_run=33)
            with self.assertRaisesRegex(ValueError,"review_sign_run_mismatch"):
                verify_owner_ready(ledger,self.c,gate,Path("/unused"),review_sign_run=21)
            hosted.return_value=dict(self.hosted,compose_run=99)
            with self.assertRaisesRegex(ValueError,"owner_review_evidence_mismatch"):
                verify_owner_ready(ledger,self.c,gate,Path("/unused"),review_sign_run=20)

    def test_fast_owner_ready_reconciles_premerge_evidence_without_hosted_suite(self):
        from dataclasses import asdict
        from gway_remote.android_rc_promotion import verify_owner_ready
        ledger=Mock()
        evidence={"policy":"premerge_ci_v1","pr":7,"pr_head":"b"*40,
                  "ci_run":31,"build_run":33,"source_sha":self.c.source_sha,
                  "source_tree":self.c.source_tree,"emulator":"not_run","physical":"not_run"}
        ready={"scope":"owner_review_ready_v2","candidate_id":self.c.candidate_id,
               "artifact_id":10,"apk_sha256":self.digest,"certificate_sha256":"d"*64,
               "signing_run_id":20,"hosted_evidence":evidence,"source_sha":self.c.source_sha}
        ledger.read.return_value={"allocated":asdict(self.c),"built":{"run_id":33},
                                  "signed":{"workflow_sha":self.c.source_sha},"review_ready":ready}
        with patch("gway_remote.android_rc_coordinator.local_artifact",return_value=self.a), \
             patch("gway_remote.android_rc_coordinator.read_intent",return_value=None), \
             patch("gway_remote.android_rc_coordinator.tracked",return_value=None), \
             patch("gway_remote.android_rc_contracts.successful_run"), \
             patch("gway_remote.android_rc_contracts.reconcile") as legacy, \
             patch("gway_remote.android_rc_contracts.reconcile_fast_review",return_value=evidence) as fast:
            gate=Mock()
            self.assertEqual(verify_owner_ready(ledger,self.c,gate,Path("/unused"),review_sign_run=20),ready)
            fast.assert_called_once_with(gate,self.c,build_run=33)
            legacy.assert_not_called()
            fast.return_value=dict(evidence,ci_run=99)
            with self.assertRaisesRegex(ValueError,"owner_review_evidence_mismatch"):
                verify_owner_ready(ledger,self.c,gate,Path("/unused"),review_sign_run=20)

    def test_owner_review_requires_distinct_confirmation_and_evidence(self):
        gate=Mock()
        for confirm in (CONFIRM,"PLAN_ONLY"):
            with self.assertRaisesRegex(ValueError,"explicit_publication_authorization_required"):
                publish_exact(Mock(),self.c,revision=self.c.source_sha,acceptance_run=None,
                    review_sign_run=20,artifact_dir=Path("/unused"),gate=gate,
                    publish_run=40,confirm=confirm,expected_digest=self.digest)
        gate.api.assert_not_called()
        r=self.release()
        with self.assertRaisesRegex(ValueError,"release_metadata_mismatch"):
            verify_release_asset(self.a,r,draft=True,acceptance_run=None,review_sign_run=20)
        r["body"]=r["body"].replace("Acceptance-Run: 30","Owner-Review-Signing-Run: 20")
        verify_release_asset(self.a,r,draft=True,acceptance_run=None,review_sign_run=20)

    def test_owner_review_ledger_has_no_physical_receipts(self):
        from gway_remote.android_release_candidate import CandidateLedger
        with tempfile.TemporaryDirectory() as tmp:
            ledger=CandidateLedger(Path(tmp)/"ledger.sqlite")
            try:
                ident=self.c.candidate_id
                ledger.allocate(self.c,published_version=799,installed_version=799)
                ledger.record(ident,"built",{"run_id":33})
                ledger.record(ident,"signed",{"run_id":20,"artifact_id":10,"apk_sha256":self.digest})
                ready={"scope":"owner_review_ready_v1","candidate_id":ident,"artifact_id":10,
                       "apk_sha256":self.digest,"signing_run_id":20}
                ledger.record(ident,"review_ready",ready)
                with self.assertRaisesRegex(ValueError,"owner_review_lane_conflict"):
                    ledger.claim_dispatch(ident,"installed",{})
                with self.assertRaisesRegex(ValueError,"owner_approval_evidence_invalid"):
                    ledger.record(ident,"approved",{"approval_run":41})
                approval={"review_mode":"owner_review_v1","candidate_id":ident,"apk_sha256":self.digest,
                          "review_sign_run":20,"approval_run":41}
                ledger.record(ident,"approved",approval)
                ledger.record(ident,"published",approval)
                self.assertEqual(set(ledger.read(ident)),{"allocated","built","signed","review_ready","approved","published"})
            finally: ledger.close()

    def test_real_ledger_accepts_exact_authenticated_lab_install_only(self):
        from gway_remote.android_release_candidate import CandidateLedger, LAB_REVIEW_SCOPE, PACKAGE
        from gway_remote.android_rc_promotion import verify_lab_review
        from gway_remote.android_release_status import _snapshot
        gate = Mock()
        gate.api.return_value = {"display_title": "Android RC install version 800 artifact 10"}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ledger.sqlite"
            with closing(CandidateLedger(path)) as ledger:
                ident = self.c.candidate_id
                ledger.allocate(self.c, published_version=799, installed_version=799)
                ledger.record(ident, "built", {"run_id":33})
                ledger.record(ident, "signed", {"run_id":20,"artifact_id":10,"apk_sha256":self.digest,
                    "certificate_sha256":self.a.certificate_sha256,"workflow_sha":self.c.source_sha})
                intent = {"workflow_sha":self.c.source_sha,"artifact_id":10,"apk_sha256":self.digest}
                ledger.claim_dispatch(ident, "installed", intent)
                ledger.bind_dispatch(ident, "installed", 34)
                before = {"package":PACKAGE,"version_code":799,"apk_sha256":"e"*64,
                          "certificate_sha256":self.a.certificate_sha256}
                after = {**before,"version_code":800,"apk_sha256":self.digest}
                ledger.record(ident, "installed", {"candidate_id":ident,"device":"gway-001",
                    "artifact_id":10,"apk_sha256":self.digest,"certificate_sha256":self.a.certificate_sha256,
                    "installed_before":before,"installed_after":after,"credential_before":True,
                    "installation_without_verified_auth":False,"status":"installed","install_run_id":34,
                    "operation":"incremental_update","canary_path_unchanged":True})
                kw = dict(review_sign_run=20,lab_install_run=34)
                with patch("gway_remote.android_rc_coordinator.local_artifact",return_value=self.a), \
                     patch("gway_remote.android_rc_contracts.successful_run") as verified, \
                     patch("gway_remote.android_rc_contracts.reconcile_fast_review",return_value=self.hosted):
                    with self.assertRaisesRegex(ValueError,"lab_review_installation_unverified"):
                        verify_lab_review(ledger,self.c,gate,Path(tmp),**kw)
                    ledger.record_upgrade_health(self.c,run_id=34,post_authenticated=True)
                    with self.assertRaisesRegex(ValueError,"lab_review_installation_unverified"):
                        verify_lab_review(ledger,self.c,gate,Path(tmp),**dict(kw,lab_install_run=35))
                    with self.assertRaisesRegex(ValueError,"review_sign_run_mismatch"):
                        verify_lab_review(ledger,self.c,gate,Path(tmp),**dict(kw,review_sign_run=21))
                    ready,a = verify_lab_review(ledger,self.c,gate,Path(tmp),**kw)
                    self.assertEqual(a,self.a)
                    self.assertEqual(ready["scope"],LAB_REVIEW_SCOPE)
                    self.assertEqual(verified.call_count,2)
                    self.assertIsNone(ledger.consecutive_upgrade_health(self.c))
                    ledger.record(ident,"review_ready",ready)
                    approval = {"review_mode":"owner_review_v1","candidate_id":ident,"apk_sha256":self.digest,
                                "review_sign_run":20,"approval_run":41}
                    with self.assertRaisesRegex(ValueError,"owner_approval_evidence_invalid"):
                        ledger.record(ident,"approved",approval)
                    ledger.record(ident,"approved",dict(approval,lab_install_run=34))
                    ledger.record(ident,"published",dict(approval,lab_install_run=34))
                    self.assertNotIn("accepted",ledger.read(ident))
            path.chmod(0o600)
            self.assertEqual(_snapshot(path)["published"]["physical_acceptance"],"owner_tested")

    def test_workflows_hold_and_legacy_retirement(self):
        root = Path(__file__).resolve().parents[2]/".github/workflows"
        old = (root/"android.yml").read_text()
        new = (root/"android-release-candidate-promote.yml").read_text()
        # Both authorized states are valid; the mock transition tests enforce
        # held denial and exact removal. Never accept a malformed hold marker.
        self.assertIn(old.count("ANDROID_PUBLICATION_HOLD_718"), (0, 1))
        if "ANDROID_PUBLICATION_HOLD_718" in old:
            self.assertEqual(old.splitlines().count(HOLD_LINE), 1)
        self.assertIn("LEGACY_ANDROID_PUBLISHER_RETIRED",old)
        self.assertNotIn("\n  publish:",old)
        self.assertNotIn("GWAY_APK_KEYSTORE",old)
        self.assertIn("default: PLAN_ONLY",new)
        self.assertIn("github.triggering_actor == 'arthexis'",new)
        self.assertIn("inputs.confirmation == 'PUBLISH_EXACT_ACCEPTED_APK'",new)
        self.assertNotIn("gradle",new)
        self.assertNotIn("secrets.",new)
