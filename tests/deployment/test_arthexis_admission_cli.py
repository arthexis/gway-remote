"""Exercise the manual admission CLI against an isolated GitHub API emulator."""
import contextlib
from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import runpy
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/arthexis-main-admission.py"
BASE, HEAD, TARGET, TREE = (c * 40 for c in "abcd")
MARKER = f"Reusable full CI v1 PR 7 {BASE} {HEAD}"
REPO = "arthexis/arthexis"
ROOT = f"/repos/{REPO}/"


STEPS = {
    "gitleaks": [
        "Fence label-driven CI to its requested commit",
        "Validate version-only PR",
        "Install Gitleaks",
        "Scan pull request commits",
        "Scan current tree",
        "Verify tested tree eligibility"
    ],
    "python / Clean install": [
        "Fence label-driven CI to its requested commit",
        "Install into an empty data directory",
        "Verify the installed schema",
        "Verify tested tree eligibility"
    ],
    "python / Package": [
        "Fence label-driven CI to its requested commit",
        "Validate version-only PR",
        "Install build tooling",
        "Build distributions",
        "Check distributions exist",
        "Clean wheel install",
        "Installed package smoke check",
        "Verify tested tree eligibility"
    ],
    "Classify test scope": [
        "Fence label-driven CI to its requested commit",
        "Determine test scope"
    ],
    "Tests (Python 3.12)": [
        "Fence label-driven CI to its requested commit",
        "Validate version-only PR",
        "Install test runtime",
        "Compile rebuilt source",
        "Django startup check",
        "Run test suite",
        "Require all validation checks",
        "Verify tested tree eligibility"
    ],
    "python / Python compatibility": [
        "Require all Python versions"
    ],
    "python / Quality": [
        "Fence label-driven CI to its requested commit",
        "Validate version-only PR",
        "Install actionlint",
        "GitHub Actions workflow lint",
        "Verify tested tree eligibility"
    ]
}


class AdmissionCLI(unittest.TestCase):
    def setUp(self):
        self.main_reads = self.check_reads = 0
        self.push = False
        self.race = ""
        self.clock = datetime(2026, 12, 15, 12, tzinfo=timezone.utc)
        now = self.clock.isoformat()
        repo = dict(id=1352560928, full_name=REPO)
        self.pr = dict(number=7, merged=True, merge_commit_sha=TARGET, merged_by=dict(id=780437),
                       merged_at=now, created_at=now, base=dict(ref="main", sha=BASE, repo=repo),
                       head=dict(ref="feature", sha=HEAD, repo=repo))
        self.required = [dict(context="python / " + n, integration_id=15368)
                         for n in ("Quality", "Package", "Python compatibility")]
        self.merged = dict(sha=TARGET, tree=dict(sha=TREE), parents=[dict(sha=BASE)])
        self.checks, self.runs, self.jobs = [], [], []
        self.data = {
            "branches/main": dict(commit=dict(sha=TARGET)),
            "rules/branches/main": [
                dict(type="pull_request", parameters=dict(required_approving_review_count=0)),
                dict(type="required_status_checks", parameters=dict(
                    strict_required_status_checks_policy=True, required_status_checks=self.required))],
            f"commits/{TARGET}/pulls": [dict(number=7)], "pulls/7": self.pr,
            f"git/commits/{TARGET}": self.merged, f"git/commits/{HEAD}": dict(sha=HEAD, tree=dict(sha=TREE)),
            f"compare/{BASE}...{HEAD}": dict(merge_base_commit=dict(sha=BASE)),
        }
        for rid, (workflow, names) in enumerate([
            ("python-quality", ["python / Quality"]),
            ("python-package", ["python / Package", "python / Clean install"]),
            ("python-compatibility", ["Classify test scope", "Tests (Python 3.12)", "python / Python compatibility"]),
            ("secret-scan", ["gitleaks"]),
        ], 1):
            common = dict(head_sha=HEAD, status="completed", conclusion="success")
            run = dict(**common, id=rid, head_branch="feature", event="pull_request",
                       repository=repo, head_repository=repo, run_attempt=1, pull_requests=[],
                       path=f".github/workflows/{workflow}.yml", updated_at=now, created_at=now)
            self.runs.append(run)
            self.data[f"actions/workflows/{workflow}.yml/runs"] = dict(total_count=1, workflow_runs=[run])
            jobs = []
            for name in names:
                jid = len(self.checks) + 1
                result = dict(**common, name=name, id=jid, started_at=now, completed_at=now)
                url = f"https://github.com/{REPO}/actions/runs/{rid}/job/{jid}"
                self.checks.append(dict(**result, app=dict(id=15368), details_url=url))
                steps = []
                for label in STEPS[name]:
                    inactive = label.startswith(("Fence label", "Validate version", "Scan current"))
                    steps.append(dict(name=label, status="completed", started_at=now, completed_at=now,
                                      conclusion="skipped" if inactive else "success"))
                if "Verify tested tree eligibility" in STEPS[name]:
                    steps.append(dict(steps[-1], name=MARKER))
                jobs.append(dict(**result, html_url=url, run_id=rid, run_attempt=1, steps=steps))
            self.jobs.extend(jobs)
            self.data[f"actions/runs/{rid}/attempts/1/jobs"] = dict(total_count=len(jobs), jobs=jobs)
        self.data[f"commits/{HEAD}/check-runs"] = dict(total_count=len(self.checks), check_runs=self.checks)

    def respond(self, request, timeout):
        url = urlsplit(request.full_url)
        self.assertEqual((url.scheme, url.netloc, request.get_method()),
                         ("https", "api.github.com", "GET"))
        self.assertTrue(url.path.startswith(ROOT))
        path = url.path[len(ROOT):]
        result = self.data[path]
        if path == "branches/main":
            self.main_reads += 1
            if self.main_reads == 2 and self.race == "main":
                result = dict(commit=dict(sha=BASE))
        if path.endswith("/check-runs"):
            self.check_reads += 1
            if self.check_reads == 2 and self.race == "checks":
                self.checks[0]["status"] = "in_progress"
        if parse_qs(url.query).get("event") == ["push"]:
            run = dict(result["workflow_runs"][0], event="push", head_sha=TARGET, head_branch="main")
            result = dict(workflow_runs=[run] if self.push else [])
        return io.BytesIO(json.dumps(result).encode())

    def cli(self):
        class FrozenClock(datetime):
            @classmethod
            def now(cls, tz=None):
                return self.clock.astimezone(tz)

        out = io.StringIO()
        with patch.dict("os.environ", {}, clear=True), patch("urllib.request.urlopen", self.respond), \
                patch("datetime.datetime", FrozenClock), contextlib.redirect_stdout(out):
            runpy.run_path(str(SCRIPT), run_name="__main__")
        return out.getvalue().strip()

    def test_seven_days_from_earliest_job_even_after_delayed_merge(self):
        # Quality started almost a week before everything else, including merge.
        early = self.clock - timedelta(days=7) + timedelta(minutes=5)
        self.pr["created_at"] = (early - timedelta(minutes=10)).isoformat()
        self.runs[0]["created_at"] = (early - timedelta(minutes=2)).isoformat()
        for row in (self.jobs[0], self.checks[0]):
            row["started_at"] = early.isoformat()
        self.assertEqual(self.cli(), TARGET)
        self.clock += timedelta(minutes=5)
        self.assertEqual(self.cli(), TARGET)
        self.clock += timedelta(microseconds=1)
        self.assertEqual(self.cli(), "")

    def test_successful_post_merge_rerun_invalidates_prior_evidence(self):
        self.assertEqual(self.cli(), TARGET)
        self.clock += timedelta(minutes=1)
        later = self.clock.isoformat()
        self.runs[0].update(run_attempt=2, updated_at=later)
        self.jobs[0].update(run_attempt=2, started_at=later, completed_at=later)
        self.checks[0].update(started_at=later, completed_at=later)
        for step in self.jobs[0]["steps"]:
            step.update(started_at=later, completed_at=later)
        self.data["actions/runs/1/attempts/2/jobs"] = dict(total_count=1, jobs=[self.jobs[0]])
        self.assertEqual(self.cli(), "")

    def test_squash_and_merge(self):
        self.assertEqual(self.cli(), TARGET)
        self.merged["parents"].append(dict(sha=HEAD))
        self.assertEqual(self.cli(), TARGET)

    def test_legacy_needs_push_too(self):
        steps = self.jobs[-1]["steps"]
        steps[-2:] = [dict(steps[0], name="Scan pushed commits")]
        self.assertEqual(self.cli(), "")
        self.push = True
        self.assertEqual(self.cli(), TARGET)

    def test_invalid_job_ids_even_with_matching_url(self):
        for jid in (None, False, True, 0, -1, 1.0, "1"):
            with self.subTest(jid=jid):
                self.setUp()
                url = f"https://github.com/{REPO}/actions/runs/1/job/{jid}"
                self.jobs[0].update(id=jid, html_url=url)
                self.checks[0].update(id=jid, details_url=url)
                self.assertEqual(self.cli(), "")

    def test_missing_or_skipped_work_despite_marker(self):
        for label in ("Run test suite", "Require all validation checks", "Verify tested tree eligibility"):
            for missing in (True, False):
                with self.subTest(label=label, missing=missing):
                    self.setUp()
                    steps = self.jobs[4]["steps"]
                    step = next(s for s in steps if s["name"] == label)
                    if missing:
                        steps.remove(step)
                    else:
                        step["conclusion"] = "skipped"
                    self.assertEqual(self.cli(), "")

    def test_deny(self):
        old = (self.clock - timedelta(days=8)).isoformat()
        for mutate in (
            lambda: self.data[f"commits/{TARGET}/pulls"].clear(),
            lambda: self.data[f"commits/{TARGET}/pulls"].append(dict(number=8)),
            lambda: self.pr.update(merged_by=dict(id=42)),
            lambda: self.pr["base"].update(sha=TREE),
            lambda: self.merged.update(tree=dict(sha=BASE)),
            lambda: self.merged["parents"].append(dict(sha=TREE)),
            lambda: self.runs[0].update(event="workflow_dispatch"),
            lambda: self.runs[0].update(head_sha=BASE),
            lambda: self.runs[0].update(repository=dict(id=1)),
            lambda: self.runs[0].update(status="queued"),
            lambda: self.jobs[0].update(run_attempt=2),
            lambda: self.jobs[0].update(completed_at=old),
            lambda: self.jobs[0].update(steps=[]),
            lambda: self.jobs[-1].update(conclusion="skipped"),
            lambda: self.checks[0].update(app=dict(id=1)),
            lambda: self.checks[0].update(conclusion="failure"),
            lambda: self.checks[0].update(completed_at="2020-01-01T00:00:00Z"),
            lambda: self.checks[0].update(started_at=old),
            lambda: self.checks[0].update(details_url=self.checks[0]["details_url"] + "?x"),
            lambda: self.jobs[0].update(html_url="https://example.invalid"),
            lambda: self.jobs[-1]["steps"].append(self.jobs[-1]["steps"][-1]),
            lambda: self.jobs[-1]["steps"][-1].update(conclusion="skipped"),
            lambda: self.jobs[0]["steps"][-1].update(completed_at=old),
            lambda: self.jobs[0]["steps"][0].update(name="Other skipped step"),
            lambda: self.data["rules/branches/main"][0]["parameters"].update(
                required_approving_review_count=False),
            lambda: self.runs[0].update(id=True),
            lambda: self.jobs[0].update(run_attempt=True),
            lambda: self.checks.pop(),
            lambda: self.required.pop(),
            lambda: self.required[0].update(integration_id=1),
            lambda: setattr(self, "race", "main"),
            lambda: setattr(self, "race", "checks"),
        ):
            with self.subTest(line=mutate.__code__.co_firstlineno):
                self.setUp()
                mutate()
                self.assertEqual(self.cli(), "")
