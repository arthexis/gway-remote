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
