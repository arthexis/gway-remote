"""Hermetic release gate checks; never dispatch, install or contact GitHub."""
import copy
import importlib.util
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("box_deploy", ROOT / "scripts/deploy-gway-box-timer.py")
box = importlib.util.module_from_spec(spec)
spec.loader.exec_module(box)


class BoxDeployTests(unittest.TestCase):
    rev, head, tree, prior = "1" * 40, "2" * 40, "3" * 40, "4" * 40

    def setUp(self):
        base = "repos/arthexis/gway-box"
        self.branch = f"{base}/branches/main"
        self.pr = f"{base}/pulls/68"
        self.head_commit = f"{base}/git/commits/{self.head}"
        self.runs = f"{base}/actions/workflows/offline-contract.yml/runs?head_sha={self.head}&event=pull_request&per_page=100"
        self.jobs = f"{base}/actions/runs/123/attempts/1/jobs?per_page=100"
        self.data = {
            self.branch: {"commit": {"sha": self.rev, "parents": [{"sha": self.prior}, {"sha": self.head}],
                                      "commit": {"tree": {"sha": self.tree}}}},
            self.pr: {"number": 68, "merged": True, "draft": False, "merge_commit_sha": self.rev,
                      "base": {"ref": "main", "repo": {"full_name": box.REPO}},
                      "head": {"sha": self.head, "repo": {"full_name": box.REPO}}},
            self.head_commit: {"tree": {"sha": self.tree}},
            self.runs: {"total_count": 1, "workflow_runs": [{"id": 123, "head_sha": self.head,
                          "event": "pull_request", "path": box.WORKFLOW,
                          "head_repository": {"full_name": box.REPO}, "run_number": 1,
                          "run_attempt": 1, "status": "completed", "conclusion": "success"}]},
            self.jobs: {"total_count": 12, "jobs": [{"name": name, "status": "completed", "conclusion": "success"}
                                                    for name in sorted(box.JOBS)]},
        }

    def gate(self):
        return box.verify_release(self.rev, 68, read=lambda path: copy.deepcopy(self.data[path]))

    def test_exact_merge_and_ci(self):
        self.assertEqual(self.gate(), {"tree": self.tree, "head": self.head, "run_id": 123})

    def test_main_merge_and_origin_drift_rejected(self):
        variants = [(self.branch, lambda d: d["commit"].update(sha=self.prior)),
                    (self.pr, lambda d: d.update(merged=False)),
                    (self.pr, lambda d: d["head"]["repo"].update(full_name="other/gway-box")),
                    (self.head_commit, lambda d: d["tree"].update(sha=self.prior)),
                    (self.branch, lambda d: d["commit"].update(parents=[{"sha": self.head}]))]
        for endpoint, mutate in variants:
            with self.subTest(endpoint=endpoint):
                original = copy.deepcopy(self.data[endpoint])
                mutate(self.data[endpoint])
                with self.assertRaises(ValueError):
                    self.gate()
                self.data[endpoint] = original

    def test_incomplete_pending_failed_or_wrong_ci_rejected(self):
        variants = [lambda d: d.update(total_count=2),
                    lambda d: d["workflow_runs"][0].update(status="in_progress"),
                    lambda d: d["workflow_runs"][0].update(conclusion="failure"),
                    lambda d: d["workflow_runs"][0].update(head_sha=self.prior),
                    lambda d: d["workflow_runs"][0].update(path=".github/workflows/another.yml")]
        for mutate in variants:
            original = copy.deepcopy(self.data[self.runs])
            mutate(self.data[self.runs])
            with self.assertRaises(ValueError):
                self.gate()
            self.data[self.runs] = original
        self.data[self.jobs]["jobs"][0]["conclusion"] = "failure"
        with self.assertRaises(ValueError):
            self.gate()

    def test_latest_attempt_must_succeed(self):
        row = copy.deepcopy(self.data[self.runs]["workflow_runs"][0])
        row.update(id=124, run_number=2, status="queued", conclusion=None)
        self.data[self.runs]["workflow_runs"].append(row)
        self.data[self.runs]["total_count"] = 2
        with self.assertRaises(ValueError):
            self.gate()

    def test_inputs_and_owner_only_workflow(self):
        self.assertEqual(box.inputs(self.rev, "68"), (self.rev, 68))
        for revision, number in (("main", "68"), (self.rev, "0"), (self.rev, "68;id")):
            with self.assertRaises(ValueError):
                box.inputs(revision, number)
        workflow = (ROOT / ".github/workflows/gway-box-timer-deploy.yml").read_text()
        for fragment in ("workflow_dispatch:", "github.actor == 'arthexis'",
                         "github.triggering_actor == 'arthexis'", "github.ref == 'refs/heads/main'",
                         "runs-on: [self-hosted, Linux, ARM64, gway-001]", "needs: admission",
                         "operator_deploy_lock_acquire", "--verify-only", "--install"):
            self.assertIn(fragment, workflow)
        for forbidden in ("pull_request_target:", "  push:", "secrets.", "node_exec", "--config"):
            self.assertNotIn(forbidden, workflow)
