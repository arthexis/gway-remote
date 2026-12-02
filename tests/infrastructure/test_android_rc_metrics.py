import io
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock
from gway_remote.android_release_candidate import Candidate,CandidateLedger
from gway_remote.android_rc_metrics import PipelineGate,read_timings
from gway_remote.android_rc_coordinator import wait_current


class PipelineMetricsTests(unittest.TestCase):
    def setUp(self):
        self.c=Candidate("a"*40,"b"*40,806,"0.2.806")
        self.l=CandidateLedger(":memory:")
        self.l.allocate(self.c,published_version=801,installed_version=800)
        self.raw=Mock()
        self.raw.api.return_value={"tree":{"sha":"b"*40}}
        self.g=PipelineGate(self.raw,self.l,self.c)
    def tearDown(self):
        self.l.close()

    def test_immutable_objects_cached_but_mutable_reads_fresh(self):
        p="git/commits/"+self.c.source_sha
        result=self.g.api(p)
        result["tree"]["sha"]="bad"
        self.assertEqual(self.g.api(p)["tree"]["sha"],"b"*40)
        self.g.new_tick()
        self.g.api(p)
        for path in ("branches/main","rules/branches/main","actions/runs/5",
                     "actions/workflows/sign/runs?status=in_progress","releases/latest",
                     "environments/android-release-signing/variables?per_page=100"):
            self.g.api(path); self.g.api(path)
        self.assertEqual(self.raw.api.call_count,13)
        self.assertEqual(self.g.hits,2)

    def test_proof_cached_only_for_one_tick_and_failure_not_cached(self):
        load=Mock(return_value={"ci_run":7})
        with redirect_stdout(io.StringIO()):
            self.g.premerge(self.c,load)
            self.g.premerge(self.c,load)
            self.g.new_tick()
            self.g.premerge(self.c,load)
            self.g.new_tick()
            load.side_effect=ValueError("bad evidence")
            with self.assertRaises(ValueError):
                self.g.premerge(self.c,load)
            with self.assertRaises(ValueError):
                self.g.premerge(self.c,load)
        self.assertEqual(load.call_count,4)
        self.assertEqual([r["result"] for r in read_timings(self.l,self.c.candidate_id)],
                         ["ok","ok","error","error"])

    def test_measure_records_counts_and_does_not_cache_dispatch(self):
        self.raw.create_run.return_value=12
        with redirect_stdout(io.StringIO()):
            with self.g.measure("build"):
                self.g.api("git/trees/"+self.c.source_tree)
                self.g.api("git/trees/"+self.c.source_tree)
                self.g.create_run("build.yml")
        r=read_timings(self.l,self.c.candidate_id)[0]
        self.assertEqual((r["stage"],r["gate_calls"],r["cache_hits"],r["result"]),("build",2,1,"ok"))
        self.raw.create_run.assert_called_once()

    def test_fast_poll_only_reads_existing_run(self):
        self.raw.api.return_value={"id":5,"status":"completed"}
        pause=Mock()
        self.assertTrue(wait_current(self.g,{"run_id":5,"stage":"built"},10,clock=lambda:0,pause=pause,interval=5))
        pause.assert_called_once_with(5)
        self.raw.api.assert_called_once_with("actions/runs/5")

    def test_workflow_owner_only_existing_runner_and_no_publication(self):
        root=Path(__file__).resolve().parents[2]
        w=(root/".github/workflows/android-release-candidate-coordinate.yml").read_text()
        for marker in ("workflow_dispatch:","github.ref == 'refs/heads/main'",
                       "github.actor == 'arthexis'","github.triggering_actor == 'arthexis'",
                       "PLAN_ONLY","PREPARE_SIGNED_APK","gway-001","--wait-seconds 420",
                       "persist-credentials: false","contents: read","env -u GH_TOKEN -u GITHUB_TOKEN"):
            self.assertIn(marker,w)
        for marker in ("secrets.","contents: write","actions: write","PUBLISH_EXACT",
                       "pull_request:","workflow_run:","schedule:","--full-acceptance"):
            self.assertNotIn(marker,w)
        from textwrap import dedent
        import subprocess
        script=dedent(w.split("        run: |\n",1)[1])
        self.assertEqual(subprocess.run(["bash","-n"],input=script,text=True).returncode,0)


    def test_batched_signing_checks_all_pins_without_single_pin_reads(self):
        from gway_remote.android_rc_coordinator import auto_review_pins,signing_pins,ENV
        built={"run_id":10,"artifact_id":12,"unsigned_sha256":"f"*64}
        values={"ANDROID_RC_AUTOMATIC_REVIEW_SIGNING":"true","ANDROID_RC_SIGNING_ENABLED":"false"}
        pins=signing_pins(self.c,built,self.c.source_sha)
        self.raw.REPO="arthexis/gway-remote"
        def api(path):
            if path=="branches/main":
                return {"protected":True,"commit":{"sha":self.c.source_sha}}
            if path==f"environments/{ENV}":
                return {"deployment_branch_policy":{"protected_branches":False,"custom_branch_policies":True}}
            if path.endswith("/deployment-branch-policies"):
                return {"total_count":1,"branch_policies":[{"name":"main","type":"branch"}]}
            if path.endswith("/variables?per_page=100"):
                return {"total_count":len(values),"variables":[{"name":k,"value":v} for k,v in values.items()]}
            if "runs?status=" in path:
                return {"total_count":0,"workflow_runs":[]}
            raise AssertionError(path)
        self.raw.api.side_effect=api
        self.raw.gh.side_effect=lambda *a:values.update({a[2]:a[-1]})
        auto_review_pins(self.g,self.c,built,self.c.source_sha,compatible_review=True)
        self.assertEqual(values,{**pins,"ANDROID_RC_AUTOMATIC_REVIEW_SIGNING":"true","ANDROID_RC_SIGNING_ENABLED":"true"})
        self.assertEqual(self.raw.gh.call_count,7)
        self.assertEqual(sum("/variables?" in a.args[0] for a in self.raw.api.call_args_list),3)
        self.assertFalse(any("/variables/" in a.args[0] for a in self.raw.api.call_args_list))
        auto_review_pins(self.g,self.c,built,self.c.source_sha,compatible_review=True)
        self.assertEqual(self.raw.gh.call_count,7)
        values["RC_APPROVED_VERSION_CODE"]="999"
        with self.assertRaisesRegex(ValueError,"signing_authorization_changed"):
            auto_review_pins(self.g,self.c,built,self.c.source_sha,compatible_review=True)
        self.assertEqual(self.raw.gh.call_count,7)

    def test_incomplete_pin_listing_is_rejected(self):
        from gway_remote.android_rc_coordinator import signing_snapshot
        self.raw.api.return_value={"total_count":2,"variables":[{"name":"A","value":"1"}]}
        with self.assertRaisesRegex(ValueError,"signing_policy_listing_incomplete"):
            signing_snapshot(self.g,{"A"})
        self.raw.gh.assert_not_called()


    def test_parallel_reads_bounded_and_mutable_fresh(self):
        import threading,time
        active=peak=0
        lock=threading.Lock()
        def get(path):
            nonlocal active,peak
            with lock:
                active+=1; peak=max(peak,active)
            time.sleep(.02)
            with lock:
                active-=1
            return {"path":path}
        self.raw.api.side_effect=get
        paths=tuple(f"actions/runs/{i}" for i in range(1,9))
        self.assertEqual(self.g.api_many(*paths),tuple({"path":p} for p in paths))
        self.assertGreater(peak,1)
        self.assertLessEqual(peak,4)
        self.g.api_many(*paths)
        self.assertEqual(self.raw.api.call_count,16)
        with self.assertRaises(ValueError):
            self.g.api_many(*paths,"actions/runs/9")
