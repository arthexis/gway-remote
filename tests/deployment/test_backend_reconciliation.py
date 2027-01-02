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

    def skipped_page(self):
        page = self.responses["actions/runs/2/attempts/1/jobs?per_page=100"]
        jobs = page["jobs"]
        for name in ("watchtower-baseline", "Verify deployment compatibility"):
            jobs.append(dict(jobs[0], name=name))
        for job in jobs:
            job.update(run_attempt=1, conclusion="skipped", steps=[])
        for name, step in (
            ("Classify push impact (hosted, read-only)", "Evaluate complete push range (fail closed)"),
            ("Deployment execution summary", "Publish deployment outcomes"),
        ):
            # Historical push-skip step names remain part of the old receipt contract.
            jobs.append(dict(jobs[0], name=name, conclusion="success",
                             steps=[dict(name=step, conclusion="success")]))
        page["total_count"] = len(jobs)
        return page

    def test_skip_cli_checks_only_actions_and_cannot_verify_successor(self):
        import json
        from unittest.mock import patch
        page = self.skipped_page()
        with patch("sys.argv", ["tool", "--check-skip", "2"]), patch("builtins.print") as out, \
                patch("subprocess.run") as gh:
            gh.side_effect = [subprocess.CompletedProcess([], 0, json.dumps(value))
                              for value in (self.responses["actions/runs/2"], page)]
            self.assertEqual(MODULE["main"](), 0)
            self.assertEqual(gh.call_count, 2)
            for call in gh.call_args_list:
                self.assertEqual(call.args[0][:6], ["gh", "api", "--hostname", "github.com", "--method", "GET"])
            report = json.loads(out.call_args.args[0])
            self.assertEqual(report["status"], "backend_jobs_skipped")
            self.assertFalse(report["deployment_verified"])
            self.assertEqual(report["sha"], "b" * 40)
        with self.assertRaises(ValueError):
            self.check_pair()

    def test_skip_requires_complete_exact_job_set_and_hosted_steps(self):
        check = MODULE["check_skip"]
        with self.assertRaises(ValueError):
            check(2, self.responses.__getitem__)
        page = self.skipped_page()
        jobs = page["jobs"]
        for job in jobs:
            original = job.copy()
            for change in (dict(conclusion="failure"), dict(steps=[dict(name="unexpected", conclusion="success")]),
                           dict(name="renamed"), dict(run_attempt=2)):
                with self.subTest(name=job["name"], change=change), self.assertRaises(ValueError):
                    job.update(change)
                    check(2, self.responses.__getitem__)
                job.update(original)
        jobs.pop()
        page["total_count"] -= 1
        with self.assertRaises(ValueError):
            check(2, self.responses.__getitem__)

    def test_skip_rejects_reruns_even_with_all_jobs_skipped_again(self):
        page = self.skipped_page()
        self.responses["actions/runs/2"]["run_attempt"] = 2
        for job in page["jobs"]:
            job["run_attempt"] = 2
        self.responses["actions/runs/2/attempts/2/jobs?per_page=100"] = page
        with self.assertRaises(ValueError):
            MODULE["check_skip"](2, self.responses.__getitem__)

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
        for field, value in (("event", "schedule"), ("head_branch", "other"),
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

    def test_verify_guard_uses_admitted_revision_without_network(self):
        verify = WORKFLOW.split("\n  verify:\n", 1)[1]
        guard = textwrap.dedent(verify.split("run: |\n", 1)[1].split("      - run:", 1)[0])
        sha = "a" * 40
        for admitted, checkout, attempt, approved_attempt, code in (
                (sha, sha, "1", "1", 0), ("b" * 40, sha, "1", "1", 1),
                (sha, "b" * 40, "1", "1", 1), (sha, sha, "2", "1", 1),
                ("", sha, "1", "1", 1), (sha, sha, "1", "", 1)):
            with self.subTest(admitted=admitted, checkout=checkout, attempt=attempt):
                result = subprocess.run(["bash", "-c",
                    'gh() { exit 99; }\ngit() { echo "$CHECKOUT"; }\n' + guard],
                    env={"ADMITTED_SHA": admitted, "CHECKOUT": checkout, "GITHUB_SHA": sha,
                         "GITHUB_RUN_ATTEMPT": attempt, "ADMITTED_ATTEMPT": approved_attempt},
                    capture_output=True)
                self.assertEqual(result.returncode, code, result.stderr)

    def test_legacy_failure_can_be_reconciled_by_new_admission_guard(self):
        steps = self.responses["actions/runs/2/attempts/1/jobs?per_page=100"]["jobs"][-1]["steps"]
        steps[0]["name"] = "Verify admitted local revision"
        self.assertEqual(self.check_pair()["verified_sha"], "b" * 40)
        steps.append(dict(name="Require current main revision", conclusion="success"))
        with self.assertRaises(ValueError):
            self.check_pair()

    def inspect(self):
        return MODULE["inspect_run"](1, self.responses.__getitem__)

    def test_interrupted_remote_after_local_success(self):
        jobs = self.responses["actions/runs/1/attempts/1/jobs?per_page=100"]["jobs"]
        for outcome in ("cancelled", "timed_out", "failure"):
            self.responses["actions/runs/1"]["conclusion"] = outcome
            jobs[2]["conclusion"] = outcome
            jobs[2]["steps"][0]["conclusion"] = outcome
            jobs[3].update(conclusion="skipped", steps=None)
            report = self.inspect()
            self.assertEqual(report["action"], "do_not_replay")
            self.assertEqual(report["status"], "unresolved")
            self.assertEqual(report["gway-001"]["script"], "success")
            self.assertEqual(report["watchtower"]["sequential"]["script"], outcome)
            self.assertEqual(len(report["checks"]), 3)
            with self.assertRaises(ValueError):
                self.check_pair()

    def test_parallel_and_missing_step_preserve_uncertainty(self):
        jobs = self.responses["actions/runs/1/attempts/1/jobs?per_page=100"]["jobs"]
        jobs[0].update(conclusion="failure", steps=[])
        jobs[1].update(conclusion="failure", steps=jobs[2]["steps"])
        jobs[2].update(conclusion="skipped", steps=None)
        report = self.inspect()
        self.assertEqual(report["gway-001"]["script"], "unknown")
        self.assertEqual(report["watchtower"]["parallel"], {"job": "failure", "script": "success"})
        self.assertEqual(len(report["checks"]), 3)
        jobs[1]["steps"][0]["conclusion"] = "skipped"
        self.assertEqual(len(self.inspect()["checks"]), 2)

    def test_inspect_incomplete_ambiguous_or_successful_run(self):
        with self.assertRaises(ValueError):
            MODULE["inspect_run"](2, self.responses.__getitem__)
        page = self.responses["actions/runs/1/attempts/1/jobs?per_page=100"]
        steps = page["jobs"][0]["steps"]
        steps.append(steps[0])
        with self.assertRaises(ValueError):
            self.inspect()
        steps.pop()
        page["jobs"].pop()
        page["total_count"] -= 1
        with self.assertRaises(KeyError):
            self.inspect()

    def test_cli_inspection_is_read_only_and_never_accepts(self):
        import json
        from unittest.mock import patch
        self.responses["actions/runs/1"]["run_attempt"] = 2
        self.responses["actions/runs/1/attempts/2/jobs?per_page=100"] = self.responses[
            "actions/runs/1/attempts/1/jobs?per_page=100"]
        with patch("sys.argv", ["tool", "--inspect", "1"]), patch("builtins.print") as output, \
                patch("subprocess.run") as gh:
            gh.side_effect = [subprocess.CompletedProcess([], 0, json.dumps(self.responses[path]))
                              for path in ("actions/runs/1", "actions/runs/1/attempts/2/jobs?per_page=100")]
            self.assertEqual(MODULE["main"](), 1)
            self.assertEqual(gh.call_count, 2)
            for call in gh.call_args_list:
                self.assertEqual(call.args[0][:6], ["gh", "api", "--hostname", "github.com", "--method", "GET"])
            report = json.loads(output.call_args.args[0])
            self.assertIn("inspect_prior_attempts_on_both_hosts", report["checks"])

    def historical_attempt(self):
        path = "actions/runs/1/attempts/1"
        self.responses[path] = self.responses["actions/runs/1"].copy()
        self.responses["actions/runs/1"].update(run_attempt=2, conclusion="success")
        jobs = self.responses[path + "/jobs?per_page=100"]["jobs"]
        for job in jobs:
            job["run_attempt"] = 1
        jobs[0].update(conclusion="failure", steps=[])
        jobs[-1].update(conclusion="skipped", steps=[])
        return path, jobs

    def test_inspect_failed_attempt_after_successful_retry(self):
        import json
        from unittest.mock import patch

        path, _ = self.historical_attempt()
        paths = [path, path + "/jobs?per_page=100"]
        with patch("sys.argv", ["tool", "--inspect", "1", "--attempt", "1"]), patch(
                "builtins.print") as output, patch("subprocess.run") as gh:
            gh.side_effect = [subprocess.CompletedProcess([], 0, json.dumps(self.responses[p]))
                              for p in paths]
            self.assertEqual(MODULE["main"](), 1)
            self.assertEqual([call.args[0] for call in gh.call_args_list], [
                ["gh", "api", "--hostname", "github.com", "--method", "GET",
                 "repos/" + MODULE["REPO"] + "/" + p] for p in paths])
            report = json.loads(output.call_args.args[0])
        self.assertEqual(report["attempt"], 1)
        self.assertEqual(report["status"], "unresolved")
        self.assertEqual(report["action"], "do_not_replay")
        self.assertEqual(report["gway-001"], {"job": "failure", "script": "unknown"})
        self.assertEqual(report["watchtower"]["sequential"]["script"], "success")
        self.assertEqual(report["verify"]["job"], "skipped")

    def test_pinned_inspection_requires_exact_attempt_metadata(self):
        path, jobs = self.historical_attempt()
        for value in (None, True, 2, "1"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                jobs[0]["run_attempt"] = value
                MODULE["inspect_run"](1, self.responses.__getitem__, attempt=1)
        del jobs[0]["run_attempt"]
        with self.assertRaises(ValueError):
            MODULE["inspect_run"](1, self.responses.__getitem__, attempt=1)
        jobs[0]["run_attempt"] = 1
        for change in (dict(run_attempt=2), dict(conclusion="success"), dict(status="in_progress")):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.responses[path] = dict(self.responses["actions/runs/1"], run_attempt=1,
                                            conclusion="failure")
                self.responses[path].update(change)
                MODULE["inspect_run"](1, self.responses.__getitem__, attempt=1)

    def test_attempt_option_is_inspection_only(self):
        from unittest.mock import patch

        for args in (["1", "2", "--attempt", "1"], ["--check-skip", "1", "--attempt", "1"],
                     ["--inspect", "1", "--attempt", "0"], ["--inspect", "1", "--attempt", "-1"]):
            with self.subTest(args=args), patch("sys.argv", ["tool", *args]), patch(
                    "sys.stderr"), patch("subprocess.run") as gh, self.assertRaises(SystemExit) as error:
                MODULE["main"]()
            self.assertEqual(error.exception.code, 2)
            gh.assert_not_called()

    def summary(self, *, attempt="1", local="failure", verify="skipped", moved="", deploy="true",
                parallel="skipped", sequential="success"):
        summary = WORKFLOW.split("\n  summary:\n", 1)[1]
        script = textwrap.dedent(summary.split("run: |\n", 1)[1])
        with tempfile.TemporaryDirectory() as root:
            out = Path(root) / "summary"
            env = dict(MODE="false", PLAN="success", LOCAL=local, VERIFY=verify,
                       SUPERSEDED_BY=moved, ADMISSION="success", DEPLOY=deploy,
                       WATCHTOWER_DEPLOY=deploy, PARALLEL=parallel, SEQUENTIAL=sequential,
                       GITHUB_RUN_ID="123", GITHUB_SHA="b" * 40, GITHUB_STEP_SUMMARY=str(out))
            if attempt is not None:
                env["GITHUB_RUN_ATTEMPT"] = attempt
            env.update(REQUESTED_MODE="deploy" if deploy == "true" else "inspect",
                       BASELINE_JOB="success", RECEIPT=f"{env['GITHUB_SHA']}:123:{attempt}")
            proc = subprocess.run(["bash", "-c", script], env=env)
            self.assertEqual(proc.returncode, 0 if deploy == "false" or verify == "success" else 1)
            return out.read_text()

    def test_summary_pins_interrupted_attempt(self):
        for attempt, local, verify in (("1", "failure", "skipped"), ("12", "success", "cancelled")):
            with self.subTest(attempt=attempt):
                report = self.summary(attempt=attempt, local=local, verify=verify)
                self.assertIn(f"`python3 scripts/reconcile-backend-runs.py --inspect 123 --attempt {attempt}`",
                              report)
                self.assertIn("Do not replay", report)

    def test_summary_pins_each_watchtower_lane_independently(self):
        for lane in ("parallel", "sequential"):
            for result in ("failure", "cancelled"):
                with self.subTest(lane=lane, result=result):
                    jobs = {"parallel": "skipped", "sequential": "skipped"}
                    jobs[lane] = result
                    report = self.summary(attempt="3", local="success", **jobs)
                    self.assertIn("--inspect 123 --attempt 3`", report)
                    self.assertIn("Do not replay", report)

    def test_summary_cannot_redirect_to_latest_attempt(self):
        for attempt in (None, "", "0", "01", "-1", "1 --check-skip", "bad\nvalue"):
            with self.subTest(attempt=attempt):
                report = self.summary(attempt=attempt)
                self.assertIn("Do not replay", report)
                self.assertNotIn("--inspect", report)
                self.assertIn("Revision", report)

    def test_summary_treats_failed_verification_as_actual_failure(self):
        report = self.summary(local="success", verify="failure", moved="a" * 40)
        self.assertIn("--inspect 123 --attempt 1", report)
        self.assertNotIn("SUCCESSOR_RUN_ID", report)

    def test_summary_routes_interrupted_jobs_only(self):
        for options, expected in (
            (dict(local="success", verify="success"), "Joint verification passed"),
            (dict(local="skipped", deploy="false"), "No deployment authorized"),
        ):
            with self.subTest(expected=expected):
                report = self.summary(**options)
                self.assertIn(expected, report)
                self.assertNotIn("--inspect", report)


    def test_summary_reports_each_target_without_inferred_acceptance(self):
        cases = [
            (dict(local="success", verify="success"), "verified", "verified"),
            (dict(local="success", verify="failure"), "job_succeeded_unverified", "job_succeeded_unverified"),
            (dict(local="success", sequential="failure"), "job_succeeded_unverified", "interrupted"),
            (dict(local="failure", sequential="skipped"), "interrupted", "not_attempted"),
            (dict(local="skipped", deploy="false", sequential="skipped"), "not_attempted", "not_attempted"),
        ]
        for options, controller, gateway in cases:
            with self.subTest(options=options):
                report = self.summary(**options)
                self.assertIn(f"| Controller outcome | {controller} |", report)
                self.assertIn(f"| Watchtower outcome | {gateway} |", report)
