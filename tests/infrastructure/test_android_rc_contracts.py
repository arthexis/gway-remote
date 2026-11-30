import json
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import Mock

from gway_remote.android_release_candidate import Candidate
from gway_remote.android_rc_contracts import CASES, GROUPS, from_junit, receipt, reconcile, successful_run


class ContractEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.c = Candidate("a"*40, "b"*40, 801, "0.2.801")

    def write(self, root, *, missing=None, skipped=None, failed=None, duplicate=None):
        suite = ET.Element("testsuite")
        for case in sorted(CASES):
            if case == missing:
                continue
            cls, name = case.rsplit(".",1)
            row = ET.SubElement(suite,"testcase",classname=cls,name=name)
            if case == skipped:
                ET.SubElement(row,"skipped")
            if case == failed:
                ET.SubElement(row,"failure")
            if case == duplicate:
                ET.SubElement(suite,"testcase",classname=cls,name=name)
        ET.ElementTree(suite).write(root/"TEST-contract.xml",encoding="utf-8")

    def test_only_actual_named_passes_produce_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.write(root)
            result = from_junit(root,self.c.source_sha,self.c.source_tree,30)
            self.assertEqual(result, receipt(self.c.source_sha,self.c.source_tree,30))
            self.assertEqual(result["groups"],dict.fromkeys(GROUPS,"pass"))

    def test_missing_skipped_failed_and_duplicate_fail_closed(self):
        case = sorted(CASES)[0]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for failure in ("missing","skipped","failed","duplicate"):
                self.write(root,**{failure:case})
                with self.subTest(failure=failure), self.assertRaises(ValueError):
                    from_junit(root,self.c.source_sha,self.c.source_tree,30)
            (root/"TEST-contract.xml").write_text('<!DOCTYPE testsuite [<!ENTITY x "fixture">]><testsuite/>')
            with self.assertRaisesRegex(ValueError,"invalid_contract_report"):
                from_junit(root,self.c.source_sha,self.c.source_tree,30)

    def gate(self, *, bad_actor=False, expired=False, tamper=False, skipped_job=False):
        gate = Mock()
        gate.OWNER = "arthexis"
        def api(path):
            if path.endswith("/jobs?per_page=100"):
                n = int(path.split("/")[2])
                job = {31:"CI",32:"compose-ui",33:"build"}[n]
                return {"total_count":1,"jobs":[{"name":job,"conclusion":"skipped" if skipped_job else "success","run_attempt":1}]}
            if path.startswith("actions/runs/") and "/artifacts" not in path:
                return {"run_attempt":1,"status":"completed","conclusion":"success",
                        "actor":{"login":"other" if bad_actor else "arthexis"},
                        "triggering_actor":{"login":"arthexis"}}
            if path.endswith("/artifacts?per_page=100"):
                return {"total_count":1,"artifacts":[{"name":"android-rc-contract-32","id":34,"expired":expired}]}
            if path == "actions/artifacts/34":
                return {"name":"android-rc-contract-32","expired":expired,
                        "workflow_run":{"id":32,"head_sha":self.c.source_sha}}
            raise AssertionError(path)
        gate.api.side_effect = api
        def download(run_id, name, root):
            payload = receipt(self.c.source_sha,self.c.source_tree,32)
            if tamper:
                payload["cases"] = []
            (Path(root)/"contracts.json").write_text(json.dumps(payload))
        gate.download.side_effect = download
        return gate

    def test_reconcile_exact_workflows_and_artifact(self):
        gate = self.gate()
        result = reconcile(gate,self.c,ci_run=31,compose_run=32,build_run=33)
        self.assertEqual(result["contract_artifact_id"],34)
        self.assertEqual(result["hosted_groups"],dict.fromkeys(GROUPS,"pass"))
        expected = [("ci.yml",31),("android-release-candidate.yml",33),("android-compose-ui.yml",32)]
        self.assertEqual([(c.args[1],c.args[2]) for c in gate.verify_run_identity.call_args_list],expected)
        self.assertTrue(all(c.args[3:] == ("workflow_dispatch",self.c.source_sha)
                            for c in gate.verify_run_identity.call_args_list))

    def test_reject_untrusted_jobs_and_tampered_artifact(self):
        for failure in ("bad_actor","expired","tamper","skipped_job"):
            gate = self.gate(**{failure:True})
            with self.subTest(failure=failure), self.assertRaises(ValueError):
                reconcile(gate,self.c,ci_run=31,compose_run=32,build_run=33)
        with self.assertRaisesRegex(ValueError,"evidence_run_conflict"):
            reconcile(self.gate(),self.c,ci_run=31,compose_run=31,build_run=33)


class FastReviewTests(unittest.TestCase):
    def setUp(self):
        from gway_remote import android_release_gate
        self.c = Candidate("a"*40,"b"*40,803,"0.2.803")
        self.g = Mock()
        self.g.REPO = android_release_gate.REPO
        self.g.verify_run_identity.side_effect = android_release_gate.verify_run_identity
        self.head = "c"*40
        source = self.c.source_sha
        repo = {"full_name": self.g.REPO}
        self.pr = {"number": 7,"merged": True,"merge_commit_sha": source,
                   "merged_at": "2026-11-30T08:22:00Z",
                   "base": {"ref": "main","repo": repo},
                   "head": {"ref": "fix/fixture","sha": self.head,"repo": repo}}
        self.run = {"id": 31,"status": "completed","conclusion": "success","run_attempt": 1,
                    "head_sha": self.head,"head_branch": "fix/fixture","head_repository": repo,
                    "repository": repo,"path": ".github/workflows/ci.yml","event":"pull_request",
                    "updated_at": "2026-11-30T08:20:00Z"}
        self.rules = [{"type": "pull_request"}, {"type": "required_status_checks","parameters": {
            "strict_required_status_checks_policy": True,
            "required_status_checks": [{"context":"CI","integration_id":15368}]}}]
        self.data = {"branches/main": {"protected":True,"commit":{"sha":source}},
                     "rules/branches/main":self.rules,
                     f"commits/{source}/pulls?per_page=100":[self.pr],
                     "pulls/7":self.pr,
                     f"git/commits/{source}":{"tree":{"sha":self.c.source_tree}},
                     f"git/commits/{self.head}":{"tree":{"sha":self.c.source_tree}},
                     f"actions/workflows/ci.yml/runs?event=pull_request&head_sha={self.head}&per_page=100":
                         {"total_count":1,"workflow_runs":[self.run]},
                     "actions/runs/31/attempts/1/jobs?per_page=100":{"total_count":1,"jobs":[{"name":"CI","conclusion":"success","run_attempt":1}]}}
        self.g.api.side_effect = self.data.__getitem__

    def test_exact_merged_tree_reuses_pr_ci_without_dispatch(self):
        from gway_remote.android_rc_contracts import protected_review_main, premerge_review
        protected_review_main(self.g,self.c)
        evidence=premerge_review(self.g,self.c)
        self.assertEqual(evidence["ci_run"],31)
        self.assertEqual(evidence["source_tree"],self.c.source_tree)
        self.g.create_run.assert_not_called()

    def test_reject_wrong_tree_missing_ci_and_postmerge_test(self):
        from gway_remote.android_rc_contracts import premerge_review
        self.data[f"git/commits/{self.head}"]["tree"]["sha"]="d"*40
        with self.assertRaisesRegex(ValueError,"premerge_tree_mismatch"):
            premerge_review(self.g,self.c)
        self.data[f"git/commits/{self.head}"]["tree"]["sha"]=self.c.source_tree
        self.run["updated_at"]="2026-11-30T08:23:00Z"
        with self.assertRaisesRegex(ValueError,"premerge_ci_missing"):
            premerge_review(self.g,self.c)
        self.run["updated_at"]="2026-11-30T08:20:00Z"
        self.run["conclusion"]="failure"
        with self.assertRaisesRegex(ValueError,"premerge_ci_missing"):
            premerge_review(self.g,self.c)

    def test_reject_missing_strict_ci(self):
        from gway_remote.android_rc_contracts import protected_review_main
        self.rules[1]["parameters"]["strict_required_status_checks_policy"]=False
        with self.assertRaisesRegex(ValueError,"strict_ci"):
            protected_review_main(self.g,self.c)

    def test_workflow_only_dispatches_emulator_on_demand_and_build_only_assembles(self):
        root=Path(__file__).resolve().parents[2]/".github/workflows"
        compose=(root/"android-compose-ui.yml").read_text()
        trigger=compose.split("permissions:",1)[0]
        self.assertIn("workflow_dispatch:",trigger)
        self.assertNotIn("pull_request:",trigger)
        self.assertNotIn("push:",trigger)
        build=(root/"android-release-candidate.yml").read_text()
        self.assertIn("gradle :app:assembleRelease --no-daemon",build)
        self.assertNotIn(":app:testDebugUnitTest",build)
        pr=(root/"android.yml").read_text()
        self.assertIn(":app:testDebugUnitTest",pr)
