"""Hermetic proof checks for supersession after installation."""
from pathlib import Path
import runpy
import subprocess
import tempfile
import textwrap
import unittest

ROOT = Path(__file__).resolve().parents[2]
MODULE = runpy.run_path(str(ROOT / "scripts/reconcile-backend-runs.py"))
WORKFLOW = (ROOT / MODULE["WORKFLOW"]).read_text()


class ReconciliationTests(unittest.TestCase):
    def setUp(self):
        self.responses = {}
        repo = {"full_name": MODULE["REPO"]}
        for number, sha in [(1, "a" * 40), (2, "b" * 40)]:
            path = f"actions/runs/{number}"
            outcome = "failure" if number == 1 else "success"
            self.responses[path] = dict(id=number, run_number=number, workflow_id=10, run_attempt=1,
                repository=repo, head_repository=repo, head_sha=sha, head_branch="main", event="push",
                path=MODULE["WORKFLOW"], status="completed", conclusion=outcome)
            def job(name, result, steps):
                return dict(name=name, status="completed", conclusion=result, head_sha=sha,
                            run_id=number, steps=[dict(name=n, conclusion=c) for n, c in steps])
            rows = [
                job("deploy-local", "success", [("Run bash scripts/deploy-backend-local.sh", "success")]),
                job("deploy-watchtower-parallel", "skipped", []),
                job("deploy-watchtower-sequential", "success",
                    [("Run bash scripts/deploy-backend-watchtower.sh", "success")]),
                job("verify", outcome, [("Require current main revision", outcome),
                    ("Run bash scripts/deploy-backend-verify.sh", "skipped" if number == 1 else "success")]),
            ]
            self.responses[path + "/attempts/1/jobs?per_page=100"] = dict(total_count=4, jobs=rows)
        self.compare = "compare/" + "a" * 40 + "..." + "b" * 40 + "?per_page=1"
        self.responses[self.compare] = dict(status="ahead", merge_base_commit={"sha": "a" * 40})

    def check_pair(self):
        return MODULE["reconcile"](1, 2, self.responses.__getitem__)

    def test_only_successor_gets_credit(self):
        result = self.check_pair()
        self.assertFalse(result["original_verified"])
        self.assertEqual(result["verified_sha"], "b" * 40)

    def test_skip_or_partial_receipts_cannot_resolve(self):
        page = self.responses["actions/runs/2/attempts/1/jobs?per_page=100"]
        for job in page["jobs"]:
            with self.subTest(job=job["name"]):
                old = job["conclusion"]
                job["conclusion"] = "failure" if old == "skipped" else "skipped"
                with self.assertRaises(ValueError):
                    self.check_pair()
                job["conclusion"] = old
        page["total_count"] += 1
        with self.assertRaises(ValueError):
            self.check_pair()

    def test_wrong_event_history_or_actual_verification_failure(self):
        new = self.responses["actions/runs/2"]
        for field, value in (("event", "workflow_dispatch"), ("head_branch", "other"),
                             ("workflow_id", 12), ("run_number", 1), ("status", "in_progress")):
            old = new[field]
            new[field] = value
            with self.assertRaises(ValueError):
                self.check_pair()
            new[field] = old
        self.responses[self.compare]["status"] = "diverged"
        with self.assertRaises(ValueError):
            self.check_pair()
        self.responses[self.compare]["status"] = "ahead"
        self.responses["actions/runs/1/attempts/1/jobs?per_page=100"]["jobs"][-1]["steps"][-1]["conclusion"] = "failure"
        with self.assertRaises(ValueError):
            self.check_pair()

    def test_unrelated_failure_or_mixed_attempt_is_unresolved(self):
        jobs = self.responses["actions/runs/1/attempts/1/jobs?per_page=100"]["jobs"]
        jobs[0]["run_attempt"] = 2
        with self.assertRaises(ValueError):
            self.check_pair()
        jobs[0]["run_attempt"] = 1
        jobs.append(dict(jobs[0], name="summary", conclusion="failure"))
        self.responses["actions/runs/1/attempts/1/jobs?per_page=100"]["total_count"] += 1
        with self.assertRaises(ValueError):
            self.check_pair()

    def test_verify_guard_only_reports_confirmed_movement(self):
        verify = WORKFLOW.split("\n  verify:\n", 1)[1]
        guard = textwrap.dedent(verify.split("run: |\n", 1)[1].split("      - uses:", 1)[0])
        for observed, code, expected in (("a" * 40, 0, ""), ("b" * 40, 1, "superseded_by=" + "b" * 40),
                                         ("invalid", 1, ""), ("error", 1, "")):
            with tempfile.TemporaryDirectory() as root:
                out = Path(root) / "result"
                out.touch()
                result = subprocess.run(["bash", "-c",
                    'gh() { [[ "$OBS" != error ]] && echo "$OBS"; }\n' + guard],
                    env={"TARGET_SHA": "a" * 40, "GITHUB_OUTPUT": str(out), "OBS": observed},
                    capture_output=True)
                self.assertEqual(result.returncode, code)
                self.assertEqual(out.read_text().strip(), expected)
