import json
import unittest
from pathlib import Path
from unittest.mock import Mock,patch
from gway_remote.android_rc_split import observe,output_from_tick,WORKFLOWS


class SplitTests(unittest.TestCase):
    def test_local_ticks_yield_and_resume_without_waiting(self):
        def out(stage,run):
            return json.dumps({"status":"waiting","stage":stage,"run_id":run})
        first=output_from_tick(out("built",10))
        second=output_from_tick(out("signed",20))
        final=output_from_tick('{"status":"signed_ready_for_owner_review"}',final=True)
        self.assertEqual((first["run_id"],second["run_id"],final["status"]),("10","20","ready"))
        self.assertEqual(output_from_tick('{"status":"published_verified"}',plan=True)["status"],"ready")
        self.assertEqual(output_from_tick('{"status":"execution_not_authorized"}',plan=True)["status"],"planned")
        for value,kw in [(out("built",10),{"final":True}),(out("built",10),{"plan":True}),
                         (out("installed",10),{}),(out("signed",0),{}),
                         ('{"status":"operator_signing_authorization_required"}',{})]:
            with self.assertRaises(ValueError):
                output_from_tick(value,**kw)

    def test_hosted_only_observes_known_run_and_returns_failure_for_reconcile(self):
        import gway_remote.android_release_gate as gate
        row={"id":20,"path":".github/workflows/"+WORKFLOWS["signed"],"event":"workflow_dispatch",
             "head_sha":"a"*40,"head_branch":"main","repository":{"full_name":gate.REPO},
             "head_repository":{"full_name":gate.REPO},"actor":{"login":gate.OWNER},
             "triggering_actor":{"login":gate.OWNER},"run_attempt":1}
        read=Mock(side_effect=[dict(row,status="in_progress"),dict(row,status="completed",conclusion="failure")])
        pause=Mock()
        self.assertEqual(observe("signed",20,api=read,clock=lambda:0,pause=pause),"failure")
        self.assertEqual([c.args[0] for c in read.call_args_list],["actions/runs/20"]*2)
        pause.assert_called_once_with(5)
        with self.assertRaises(ValueError):
            observe("signed",20,api=Mock(return_value=dict(row,run_attempt=2,status="completed",conclusion="success")),clock=lambda:0,pause=pause)

    def test_workflow_split_releases_local_runner_and_gates_publication(self):
        import re, subprocess, textwrap
        p=Path(__file__).resolve().parents[2]/".github/workflows/android-release-candidate-coordinate-split.yml"
        source=p.read_text()
        # Inspect the fixed workflow's job boundaries using only the standard library.
        sections=re.split(r"(?m)^  ([a-z_]+):\n",source.split("\njobs:\n",1)[1])
        jobs=dict(zip(sections[1::2],sections[2::2]))
        self.assertEqual(list(jobs),["initial","wait_first","reconcile_first","wait_second","reconcile_final","publish","verify_publication"])
        for name,job in jobs.items():
            self.assertIn("github.actor == 'arthexis'",job)
            self.assertIn("github.ref == 'refs/heads/main'",job)
            shell=textwrap.dedent(job.split("        run: |\n",1)[1])
            self.assertEqual(subprocess.run(["bash","-n"],input=shell,text=True).returncode,0)
            if name == "publish":
                self.assertIn("PREPARE_AND_PUBLISH_APK", job)
                self.assertIn("needs.reconcile_final.outputs.status == 'ready'", job)
                self.assertIn("needs.reconcile_final.result == 'success'", job)
                self.assertIn("!cancelled()", job)
                self.assertIn("gway-001", job)
                self.assertIn("android_rc_auto_publish dispatch", shell)
            elif name == "verify_publication":
                self.assertIn("runs-on: ubuntu-latest", job)
                self.assertIn("android_rc_auto_publish verify", shell)
                self.assertNotIn(" dispatch ", shell)
            elif name.startswith("wait_"):
                self.assertIn("runs-on: ubuntu-latest",job)
                self.assertIn("observe --stage",shell)
                self.assertNotIn("tick",shell)
            else:
                self.assertIn("runs-on: [self-hosted, Linux, ARM64, gway-001]",job)
                self.assertIn("env -u GH_TOKEN -u GITHUB_TOKEN",shell)
                self.assertIn("tick",shell)
                self.assertNotIn("observe --stage",shell)
        for marker in ("contents: write","actions: write","PUBLISH_EXACT","secrets.","workflow_run:","pull_request:","schedule:"):
            self.assertNotIn(marker,source)
