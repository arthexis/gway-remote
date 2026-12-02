import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock,patch
from gway_remote.android_release_candidate import Candidate,CandidateLedger
from gway_remote.android_rc_coordinator import (
    setup as setup_ledger,reserve,bind,tracked,workflow_step,advance,historical,artifact_step,pick_run,
    CI,COMPOSE,INSTALL,ACCEPT,wait_current,acceptance_attempt,recover_install,automatic_publication,PROMOTE,
)

class CoordinatorTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.path=Path(self.tmp.name)/"ledger.sqlite"
        self.c=Candidate("a"*40,"b"*40,800,"0.2.800")
        self.l=CandidateLedger(self.path);self.l.allocate(self.c,published_version=799,installed_version=799)
        setup_ledger(self.l);self.g=Mock();self.g.OWNER="arthexis";self.g.REPO="arthexis/gway-remote"
        self.g.api.side_effect=self.api
        self.rows=[];self.runs={}
    def tearDown(self):
        self.l.close();self.tmp.cleanup()
    def api(self,path):
        if path=="branches/main":return {"commit":{"sha":self.c.source_sha}}
        if path.startswith("actions/workflows/"):return {"total_count":len(self.rows),"workflow_runs":self.rows}
        if path.endswith("/jobs?per_page=100"):return {"total_count":1,"jobs":[{"name":"CI","conclusion":"success","run_attempt":1}]}
        if path.startswith("actions/runs/"):return self.runs[int(path.split("/")[2])]
        if path.startswith("git/commits/"):return {"tree":{"sha":self.c.source_tree}}
        raise AssertionError(path)
    def run_data(self,run_id=11,status="in_progress",conclusion=None):
        return {"id":run_id,"status":status,"conclusion":conclusion,"run_attempt":1,
                "head_sha":self.c.source_sha,"actor":{"login":"arthexis"},"triggering_actor":{"login":"arthexis"}}
    def step(self,adopt=None):
        return workflow_step(self.l,self.c,self.g,"ci",CI,self.c.source_sha,{},adopt=adopt)
    def install_recovery_fixture(self):
        self.l.record(self.c.candidate_id,"built",{"run_id":10})
        self.l.record(self.c.candidate_id,"signed",{"run_id":13})
        inputs={"source_sha":self.c.source_sha,"source_tree":self.c.source_tree,
                "version_code":"800","mode":"install","artifact_id":"12",
                "apk_sha256":"c"*64,"certificate_sha256":"d"*64,
                "workflow_sha":self.c.source_sha}
        old={"workflow":INSTALL,"revision":self.c.source_sha,"inputs":inputs}
        reserve(self.l,self.c,"install",old,14)
        revision="e"*40
        title="Android RC install version 800 artifact 12"
        run=dict(self.run_data(14,status="completed",conclusion="failure"),display_title=title)
        steps=[{"name":name,"conclusion":result} for name,result in (
            ("Verify exact signed candidate and physical prerequisites","failure"),
            ("Preserve sanitized physical receipt","skipped"),
            ("Reject blocked preflight","skipped"))]
        jobs={"total_count":1,"jobs":[{"name":"physical","conclusion":"failure","steps":steps}]}
        artifacts={"total_count":0,"artifacts":[]}
        def api(path):
            if path=="branches/main":return {"commit":{"sha":revision}}
            if path=="actions/runs/14":return run
            if path=="actions/runs/14/jobs?per_page=100":return jobs
            if path=="actions/runs/14/artifacts?per_page=100":return artifacts
            if path.startswith("actions/workflows/"):return {"total_count":0,"workflow_runs":[]}
            raise AssertionError(path)
        self.g.api.side_effect=api
        self.g.create_run.return_value=15
        kwargs=dict(revision=revision,inputs={**inputs,"workflow_sha":revision,
                       "revision_ci_run":"30","backend_run":"31"},retry_run=14,title=title)
        return old,kwargs,run,jobs,artifacts

    def automatic_fixture(self):
        digest="c"*64
        self.l.record(self.c.candidate_id,"built",{"run_id":10})
        self.l.record(self.c.candidate_id,"signed",{"run_id":13,"apk_sha256":digest})
        self.l.record(self.c.candidate_id,"review_ready",{"scope":"owner_review_ready_v2",
                      "candidate_id":self.c.candidate_id,"signing_run_id":13,"apk_sha256":digest})
        result={"status":"signed_ready_for_owner_review","sign_run":13,"apk_sha256":digest}
        title=f"Promote RC 800 {digest} owner-review 13"
        self.runs[15]=dict(self.run_data(15,status="queued"),display_title=title)
        self.g.create_run.return_value=15
        return result

    def test_auto_publication_dispatches_exact_artifact_once_without_waiting(self):
        result=self.automatic_fixture()
        for _ in range(2):
            value=automatic_publication(self.l,self.c,self.g,self.tmp.name,self.c.source_sha,result)
            self.assertEqual((value["status"],value["run_id"]),("publication_dispatched",15))
        self.g.create_run.assert_called_once_with(PROMOTE,source_sha=self.c.source_sha,
            source_tree=self.c.source_tree,version_code="800",apk_sha256="c"*64,
            acceptance_run="0",review_sign_run="13",confirmation="PUBLISH_EXACT_OWNER_REVIEWED_APK")
        self.assertNotIn("published",self.l.read(self.c.candidate_id))

    def test_auto_publication_fails_closed_on_wrong_evidence_and_lost_dispatch(self):
        result=self.automatic_fixture()
        with self.assertRaisesRegex(ValueError,"evidence_mismatch"):
            automatic_publication(self.l,self.c,self.g,self.tmp.name,self.c.source_sha,dict(result,sign_run=14))
        self.g.create_run.assert_not_called()
        self.g.create_run.side_effect=RuntimeError("lost response")
        with self.assertRaises(RuntimeError):
            automatic_publication(self.l,self.c,self.g,self.tmp.name,self.c.source_sha,result)
        with self.assertRaisesRegex(ValueError,"dispatch_uncertain"):
            automatic_publication(self.l,self.c,self.g,self.tmp.name,self.c.source_sha,result)
        self.assertEqual(self.g.create_run.call_count,1)

    def test_preinstall_recovery_archives_and_resumes_once(self):
        old,kw,*_=self.install_recovery_fixture()
        recover_install(self.l,self.c,self.g,**kw)
        self.assertEqual(tracked(self.l,self.c,"install")[1],15)
        record=self.l.db.execute("SELECT run_id,spec FROM coordinator_install_history").fetchone()
        self.assertEqual(record,(14,self.l.encode(old)))
        recover_install(self.l,self.c,self.g,**kw)
        self.g.create_run.assert_called_once_with(INSTALL,**kw["inputs"])

    def test_preinstall_recovery_blocks_physical_intent_even_unbound(self):
        old,kw,*_=self.install_recovery_fixture()
        self.l.claim_dispatch(self.c.candidate_id,"installed",{"workflow_sha":self.c.source_sha})
        with self.assertRaisesRegex(ValueError,"installation_uncertain"):
            recover_install(self.l,self.c,self.g,**kw)
        self.assertEqual(tracked(self.l,self.c,"install"),(old,14))
        self.g.create_run.assert_not_called()

    def test_preinstall_recovery_blocks_receipt_or_unproven_failure(self):
        old,kw,run,jobs,artifacts=self.install_recovery_fixture()
        artifacts.update(total_count=1,artifacts=[{"name":"receipt"}])
        with self.assertRaisesRegex(ValueError,"receipt_exists"):
            recover_install(self.l,self.c,self.g,**kw)
        artifacts.update(total_count=0,artifacts=[])
        run["conclusion"]="success"
        with self.assertRaisesRegex(ValueError,"terminal_failure"):
            recover_install(self.l,self.c,self.g,**kw)
        run["conclusion"]="failure"
        jobs["jobs"][0]["steps"][0]["conclusion"]="success"
        with self.assertRaisesRegex(ValueError,"step_unverified"):
            recover_install(self.l,self.c,self.g,**kw)
        self.assertEqual(tracked(self.l,self.c,"install"),(old,14))
        self.g.create_run.assert_not_called()

    def test_preinstall_recovery_lost_dispatch_stays_unknown(self):
        _,kw,*_=self.install_recovery_fixture()
        self.g.create_run.side_effect=RuntimeError("lost response")
        with self.assertRaisesRegex(RuntimeError,"lost response"):
            recover_install(self.l,self.c,self.g,**kw)
        self.assertIsNone(tracked(self.l,self.c,"install")[1])
        recover_install(self.l,self.c,self.g,**kw)
        with self.assertRaisesRegex(ValueError,"dispatch_uncertain"):
            workflow_step(self.l,self.c,self.g,"install",INSTALL,kw["revision"],kw["inputs"],title=kw["title"])
        self.g.create_run.assert_called_once()

    def test_resume_exact_dispatch_and_terminal(self):
        self.g.create_run.return_value=11;self.runs[11]=self.run_data()
        self.assertEqual(self.step()[1]["status"],"waiting")
        self.l.close();self.l=CandidateLedger(self.path);setup_ledger(self.l)
        self.assertEqual(self.step()[0],11)
        self.runs[11]=self.run_data(status="completed",conclusion="success")
        self.assertEqual(self.step(),(11,None));self.g.create_run.assert_called_once_with(CI)
    def test_unknown_dispatch_never_replayed(self):
        self.g.create_run.side_effect=RuntimeError("lost response")
        with self.assertRaisesRegex(RuntimeError,"lost response"):self.step()
        self.assertIsNone(tracked(self.l,self.c,"ci")[1])
        with self.assertRaisesRegex(ValueError,"dispatch_uncertain"):self.step()
        self.g.create_run.assert_called_once()
    def test_reuse_existing_and_no_retry_failed(self):
        self.runs[11]=self.run_data(status="completed",conclusion="failure");self.rows=[self.runs[11]]
        for _ in range(2):
            with self.assertRaisesRegex(ValueError,"failed_review"):self.step()
        self.g.create_run.assert_not_called()
    def test_existing_acceptance_requires_explicit_adoption(self):
        self.runs[11]=self.run_data();self.rows=[self.runs[11]]
        with self.assertRaisesRegex(ValueError,"explicit_adoption"):
            pick_run(self.g,ACCEPT,self.c.source_sha)
        self.assertEqual(pick_run(self.g,ACCEPT,self.c.source_sha,adopt=11),11)
        self.g.create_run.assert_not_called()
    def test_conflict_and_retried_run(self):
        self.runs[11]=self.run_data();self.runs[11]["run_attempt"]=2
        with self.assertRaisesRegex(ValueError,"attempt_unverified"):self.step(adopt=11)
        self.assertIsNone(tracked(self.l,self.c,"ci"))
    def test_historical_is_first_and_no_dispatch(self):
        with patch("gway_remote.android_rc_coordinator.historical",return_value={"status":"published_verified"}) as verify:
            self.assertEqual(advance(self.l,self.c,self.g,Path(self.tmp.name),revision="f"*40)["status"],"published_verified")
        verify.assert_called_once();self.g.create_run.assert_not_called();self.g.api.assert_not_called()
    def test_moved_main_rejects_before_dispatch(self):
        with self.assertRaisesRegex(ValueError,"candidate_superseded"):
            advance(self.l,self.c,self.g,Path(self.tmp.name),revision="f"*40)
        self.g.create_run.assert_not_called()
    def test_signed_evidence_is_not_replayed(self):
        self.l.record(self.c.candidate_id,"built",{"run_id":10})
        self.l.record(self.c.candidate_id,"signed",{"run_id":11})
        self.assertIsNone(artifact_step(self.l,self.c,self.g,"built",self.c.source_sha,Path(self.tmp.name)))
        self.assertIsNone(artifact_step(self.l,self.c,self.g,"signed",self.c.source_sha,Path(self.tmp.name)))
        self.g.create_run.assert_not_called();self.g.api.assert_not_called()
    def test_historical_run_missing_does_not_dispatch_at_current_main(self):
        with self.assertRaisesRegex(ValueError,"historical_evidence_missing"):
            workflow_step(self.l,self.c,self.g,"old-ci",CI,"f"*40,{})
        self.g.create_run.assert_not_called()

    def test_successful_active_path_records_exact_receipt_without_publication(self):
        from gway_remote.android_release_candidate import SignedArtifact
        a=SignedArtifact(self.c,"c"*64,"d"*64,12,13)
        self.l.record(self.c.candidate_id,"built",{"run_id":10})
        self.l.record(self.c.candidate_id,"signed",{"run_id":13})
        self.l.record(self.c.candidate_id,"installed",{"install_run_id":14})
        self.l.db.execute("INSERT INTO dispatch_intent VALUES (?,?,?,?)",(self.c.candidate_id,"installed",self.l.encode({"workflow_sha":self.c.source_sha}),14))
        receipt={"run_id":15,"hosted_evidence":{"ci_run":11,"compose_run":12}}
        with patch("gway_remote.android_rc_coordinator.local_artifact",return_value=a), \
             patch("gway_remote.android_rc_coordinator.identity",return_value=a), \
             patch("gway_remote.android_rc_coordinator.reconcile") as rec, \
             patch("gway_remote.android_rc_coordinator.successful_run"), \
             patch("gway_remote.android_rc_coordinator.workflow_step",side_effect=[(11,None),(12,None),(15,None)]) as step, \
             patch("gway_remote.android_rc_coordinator.read_full_receipt",return_value=receipt):
            result=advance(self.l,self.c,self.g,Path(self.tmp.name),revision=self.c.source_sha)
            self.assertEqual(result["status"],"accepted")
            self.assertFalse(result["publication_admission"])
            self.assertEqual(self.l.read(self.c.candidate_id)["accepted"],receipt)
            self.assertEqual([call.args[3] for call in step.call_args_list],["ci","compose","acceptance"])
            rec.assert_called_once()
        self.g.create_run.assert_not_called()
        self.assertNotIn("published",self.l.read(self.c.candidate_id))

    def test_signed_review_only_never_dispatches_tests_or_physical(self):
        from gway_remote.android_release_candidate import SignedArtifact
        self.l.record(self.c.candidate_id,"built",{"run_id":10})
        self.l.record(self.c.candidate_id,"signed",{"run_id":13,"artifact_id":12,"apk_sha256":"c"*64})
        a=SignedArtifact(self.c,"c"*64,"d"*64,12,13)
        evidence={"ci_run":11,"build_run":10,"emulator":"not_run","physical":"not_run"}
        with patch("gway_remote.android_rc_coordinator.local_artifact",return_value=a), \
             patch("gway_remote.android_rc_coordinator.protected_review_main"), \
             patch("gway_remote.android_rc_coordinator.premerge_review"), \
             patch("gway_remote.android_rc_coordinator.reconcile_fast_review",return_value=evidence) as rec, \
             patch("gway_remote.android_rc_coordinator.workflow_step") as step:
            result=advance(self.l,self.c,self.g,Path(self.tmp.name),revision=self.c.source_sha,review_only=True)
        self.assertEqual(result["status"],"signed_ready_for_owner_review")
        self.assertEqual(result["artifact_id"],12)
        self.assertEqual(result["premerge_ci_run"],11)
        self.assertEqual(result["emulator_acceptance"],"not_run")
        self.assertEqual(result["physical_acceptance"],"not_run")
        self.assertFalse(result["publication_admission"])
        step.assert_not_called()
        rec.assert_called_once_with(self.g,self.c,build_run=10)
        state=self.l.read(self.c.candidate_id)
        self.assertEqual(set(state),{"allocated","built","signed","review_ready"})
        self.assertEqual(state["review_ready"]["scope"],"owner_review_ready_v2")
        self.g.create_run.assert_not_called()

    def test_review_only_rejects_physical_options(self):
        with self.assertRaisesRegex(ValueError,"review_mode_disallows_physical"):
            advance(self.l,self.c,self.g,Path(self.tmp.name),revision=self.c.source_sha,review_only=True,install_run=42)
        self.g.create_run.assert_not_called()

    def automatic_signing_fixture(self):
        from gway_remote.android_rc_coordinator import signing_pins, ENV
        built={"run_id":10,"artifact_id":12,"unsigned_sha256":"f"*64}
        self.l.record(self.c.candidate_id,"built",built)
        pins=signing_pins(self.c,built,self.c.source_sha)
        values={"ANDROID_RC_AUTOMATIC_REVIEW_SIGNING":"true","ANDROID_RC_SIGNING_ENABLED":"false"}
        branch={"protected":True,"commit":{"sha":self.c.source_sha}}
        policies={"total_count":1,"branch_policies":[{"name":"main","type":"branch"}]}
        active={"total_count":0,"workflow_runs":[]}
        def api(path):
            if path=="branches/main":return branch
            if path==f"environments/{ENV}":return {"deployment_branch_policy":{"protected_branches":False,"custom_branch_policies":True}}
            if path.endswith("/deployment-branch-policies"):return policies
            if path.endswith("/variables?per_page=100"):
                return {"total_count":len(values),"variables":[{"name":k,"value":v} for k,v in values.items()]}
            if "/variables/" in path:
                name=path.rsplit("/",1)[1]
                return {"name":name,"value":values[name]}
            if "runs?status=" in path:return active
            return self.api(path)
        self.g.api.side_effect=api
        self.g.gh.side_effect=lambda *a:values.update({a[2]:a[-1]})
        return built,pins,values,branch,policies,active

    def test_automatic_review_pins_sets_exact_grant_once(self):
        from gway_remote.android_rc_coordinator import auto_review_pins
        built,pins,values,*_=self.automatic_signing_fixture()
        auto_review_pins(self.g,self.c,built,self.c.source_sha)
        self.assertEqual(values,{**pins,"ANDROID_RC_AUTOMATIC_REVIEW_SIGNING":"true","ANDROID_RC_SIGNING_ENABLED":"true"})
        self.assertEqual(self.g.gh.call_count,7)
        auto_review_pins(self.g,self.c,built,self.c.source_sha)
        self.assertEqual(self.g.gh.call_count,7)

    def test_automatic_review_pins_rejects_unsafe_policy_and_active_run(self):
        from gway_remote.android_rc_coordinator import auto_review_pins
        built,pins,values,branch,policies,active=self.automatic_signing_fixture()
        branch["protected"]=False
        with self.assertRaisesRegex(ValueError,"protected_main"):
            auto_review_pins(self.g,self.c,built,self.c.source_sha)
        branch["protected"]=True
        policies["branch_policies"][0]["name"]="*"
        with self.assertRaisesRegex(ValueError,"branch_policy"):
            auto_review_pins(self.g,self.c,built,self.c.source_sha)
        policies["branch_policies"][0]["name"]="main"
        active.update(total_count=1,workflow_runs=[{"id":99}])
        with self.assertRaisesRegex(ValueError,"another_signing_run_active"):
            auto_review_pins(self.g,self.c,built,self.c.source_sha)
        self.g.gh.assert_not_called()

    def test_auto_signing_refuses_foreign_grant(self):
        from gway_remote.android_rc_coordinator import auto_review_pins
        built,pins,values,*_=self.automatic_signing_fixture()
        values.update(pins,ANDROID_RC_SIGNING_ENABLED="true")
        values["RC_APPROVED_VERSION_CODE"]="999"
        with self.assertRaisesRegex(ValueError,"signing_authorization_changed"):
            auto_review_pins(self.g,self.c,built,self.c.source_sha)
        self.g.gh.assert_not_called()

    def test_review_evidence_failure_precedes_signing(self):
        self.l.record(self.c.candidate_id,"built",{"run_id":10})
        with patch("gway_remote.android_rc_coordinator.protected_review_main"), \
             patch("gway_remote.android_rc_coordinator.premerge_review"), \
             patch("gway_remote.android_rc_coordinator.workflow_step") as step, \
             patch("gway_remote.android_rc_coordinator.reconcile_fast_review",side_effect=ValueError("premerge_tree_mismatch")), \
             patch("gway_remote.android_rc_coordinator.auto_review_pins") as authorize:
            with self.assertRaisesRegex(ValueError,"premerge_tree_mismatch"):
                advance(self.l,self.c,self.g,Path(self.tmp.name),revision=self.c.source_sha,review_only=True)
            authorize.assert_not_called()
            step.assert_not_called()
        self.g.create_run.assert_not_called()
        self.g.gh.assert_not_called()

    def test_signing_requires_exact_existing_authorization(self):
        self.l.record(self.c.candidate_id,"built",{"run_id":10,"artifact_id":12,"unsigned_sha256":"f"*64})
        with patch("gway_remote.android_rc_coordinator.pin",return_value="false"):
            r=artifact_step(self.l,self.c,self.g,"signed",self.c.source_sha,Path(self.tmp.name))
        self.assertEqual(r["status"],"operator_signing_authorization_required")
        self.assertEqual(r["required_pins"]["RC_APPROVED_UNSIGNED_SHA256"],"f"*64)
        self.g.create_run.assert_not_called();self.g.gh.assert_not_called()

    def test_approval_wait_and_restore_only_matching_signing_switch(self):
        from gway_remote.android_rc_coordinator import signing_pins
        built={"run_id":10,"artifact_id":12,"unsigned_sha256":"f"*64}
        self.l.record(self.c.candidate_id,"built",built)
        self.l.db.execute("INSERT INTO dispatch_intent VALUES (?,?,?,?)",(self.c.candidate_id,"signed",self.l.encode({"workflow_sha":self.c.source_sha}),13))
        self.runs[13]=self.run_data(13,status="waiting")
        self.assertEqual(artifact_step(self.l,self.c,self.g,"signed",self.c.source_sha,Path(self.tmp.name))["status"],"operator_signing_approval_required")
        self.g.gh.assert_not_called()
        self.runs[13]=self.run_data(13,status="completed",conclusion="success")
        pins=signing_pins(self.c,built,self.c.source_sha)
        pins["ANDROID_RC_SIGNING_ENABLED"]="true"
        pins["RC_PRODUCTION_CERT_SHA256"]="d"*64
        self.g.gh.side_effect=lambda *a,**k:pins.update(ANDROID_RC_SIGNING_ENABLED="false")
        with patch("gway_remote.android_rc_coordinator.pin",side_effect=lambda _,name:pins[name]), \
             patch("gway_remote.android_rc_coordinator.successful_run"), \
             patch("gway_remote.android_rc_coordinator.reconcile_artifact") as rec:
            self.assertIsNone(artifact_step(self.l,self.c,self.g,"signed",self.c.source_sha,Path(self.tmp.name)))
            rec.assert_called_once()
        self.assertEqual(pins["ANDROID_RC_SIGNING_ENABLED"],"false")
        self.g.create_run.assert_not_called()

    def test_lost_response_can_be_explicitly_reconciled_without_dispatch(self):
        self.g.create_run.side_effect=RuntimeError("lost response")
        with self.assertRaises(RuntimeError):self.step()
        self.runs[11]=self.run_data(status="completed",conclusion="success")
        self.assertEqual(self.step(adopt=11),(11,None))
        self.assertEqual(tracked(self.l,self.c,"ci")[1],11)
        self.g.create_run.assert_called_once()

    def test_wait_polls_only_current_run(self):
        self.runs[11]=self.run_data(status="completed",conclusion="success")
        self.assertTrue(wait_current(self.g,{"run_id":11,"stage":"ci"},100,
                                     clock=lambda:0,pause=lambda _:None))
        self.g.api.assert_called_once_with("actions/runs/11")
        self.g.create_run.assert_not_called()

    def test_explicit_failed_acceptance_retry_is_append_only(self):
        spec={"workflow":ACCEPT,"revision":self.c.source_sha,"inputs":{"scope":"full"}}
        reserve(self.l,self.c,"acceptance",spec,21)
        failed=self.run_data(21,status="completed",conclusion="failure")
        self.runs[21]=failed;self.rows=[failed]
        orig=self.g.api.side_effect
        self.g.api.side_effect=lambda path: {"total_count":0,"artifacts":[]} if path.endswith("/artifacts?per_page=100") else orig(path)
        self.assertEqual(acceptance_attempt(self.l,self.c,self.g,None),("acceptance",()))
        stage,excluded=acceptance_attempt(self.l,self.c,self.g,21)
        self.assertEqual((stage,excluded),("acceptance-retry:21",(21,)))
        self.g.create_run.return_value=22;self.runs[22]=self.run_data(22)
        self.assertEqual(workflow_step(self.l,self.c,self.g,stage,ACCEPT,self.c.source_sha,{"scope":"full"},exclude=excluded)[0],22)
        self.assertEqual(acceptance_attempt(self.l,self.c,self.g,21),(stage,excluded))
        self.assertEqual(acceptance_attempt(self.l,self.c,self.g,None),(stage,excluded))
        self.assertEqual(tracked(self.l,self.c,"acceptance")[1],21)
        self.g.create_run.assert_called_once_with(ACCEPT,scope="full")

    def test_retry_rejects_success_or_existing_receipt(self):
        spec={"workflow":ACCEPT,"revision":self.c.source_sha,"inputs":{"scope":"full"}}
        reserve(self.l,self.c,"acceptance",spec,21)
        self.runs[21]=self.run_data(21,status="completed",conclusion="success")
        with self.assertRaisesRegex(ValueError,"terminal_failure"):
            acceptance_attempt(self.l,self.c,self.g,21)
        self.runs[21]["conclusion"]="failure"
        orig=self.g.api.side_effect
        self.g.api.side_effect=lambda path: {"total_count":1,"artifacts":[{"name":"android-rc-full-21"}]} if path.endswith("/artifacts?per_page=100") else orig(path)
        with self.assertRaisesRegex(ValueError,"receipt_exists"):
            acceptance_attempt(self.l,self.c,self.g,21)
        self.g.create_run.assert_not_called()
