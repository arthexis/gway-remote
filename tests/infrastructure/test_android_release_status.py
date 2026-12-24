"""Read-only dashboard contract. No real GitHub, USB, secrets, or credentials."""
import base64
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from gway_remote import mcp_android
from gway_remote.android_release_candidate import Candidate, RepositoryCandidate, CandidateLedger, PACKAGE
from gway_remote.android_release_status import release_status

BASE = "a" * 40
HEAD = "b" * 40
TREE = "c" * 40
DIGEST = "d" * 64
CERT = "e" * 64
REPO = "arthexis/gway-remote"


class ReleaseStatusTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "ledger.sqlite"
        self.db = CandidateLedger(self.path)
        self.addCleanup(self.db.close)
        self.path.chmod(0o600)
        self.stable = self.candidate(799, BASE)
        self.allocate(self.stable, installed=True, published=True)
        self.calls = []

    def candidate(self, version, sha):
        return Candidate(sha, TREE, version, f"0.2.{version}")

    def allocate(self, c, *, installed=False, published=False):
        self.db.allocate(c, published_version=0, installed_version=0)
        if installed:
            signed = {"apk_sha256": DIGEST, "certificate_sha256": CERT}
            self.db.record(c.candidate_id, "built", {"run_id": 1})
            self.db.record(c.candidate_id, "signed", signed)
            self.db.record(c.candidate_id, "installed", {
                **signed, "candidate_id": c.candidate_id, "device": "gway-001",
                "status": "installed", "install_run_id": 20,
                "installed_after": {**signed, "package": PACKAGE,
                                    "version_code": c.version_code},
                "private_fixture": "DO_NOT_EXPORT"})
        if published:
            for stage in ("accepted", "approved", "published"):
                self.db.record(c.candidate_id, stage, {"fixture": True})

    def api(self, path, *, timeout):
        self.calls.append(path)
        self.assertGreater(timeout, 0)
        self.assertLessEqual(timeout, 2.5)
        return {
            "releases/latest": {"tag_name": "android-v0.2.799", "draft": False, "prerelease": False},
            "commits/android-v0.2.799": {"sha": BASE},
            "branches/main": {"commit": {"sha": HEAD}},
            f"contents/.github/workflows/android.yml?ref={HEAD}": {
                "encoding": "base64", "content": base64.b64encode(b"name: Android APK").decode()},
            f"compare/{BASE}...{HEAD}?per_page=1": {
                "status": "ahead", "ahead_by": 3, "behind_by": 0,
                "files": [{"filename": "android/app/X.kt"}, {"filename": "gway_remote/api.py"}]},
            "actions/runs/55": {"id": 55, "repository": {"full_name": REPO},
                                "status": "in_progress", "conclusion": None},
        }[path]

    def status(self):
        return release_status(ledger_path=self.path, api=self.api)

    def external_status(self, destination=REPO, head=TREE, repo_id=1498223820,
                        files=None, successor=False):
        origin = "arthexis/gway-android"
        tag = "android-v0.2.820"
        target = BASE if destination == REPO else TREE
        plan = dict(destination=destination, target_commit=target, release_id=17,
                    scope="external_owner_review_v1", lab_install_run=20 if destination == REPO else None)
        published = dict(version="0.2.820", version_code=820, source_sha=TREE,
                         repository=origin, promotion=plan, recorded_stages=["published"])
        latest = (dict(version_code=821, repository=origin, source_sha=head,
                       recorded_stages=["allocated", "built", "signed"]) if successor else published)
        snapshot = dict(latest=latest, published=published, installed=None, runs=[])
        release = {"id": 17, "tag_name": tag}
        def remote(path, *, timeout):
            if path == "releases/latest":
                return release
            if path == "commits/" + tag:
                return {"sha": target}
            self.assertFalse(path.startswith("compare/"))
            return self.api(path, timeout=timeout)

        def gh(command, endpoint, *, timeout):
            self.assertEqual(command, "api")
            self.assertLessEqual(timeout, 2.5)
            root = "repos/" + origin
            return json.dumps({
                root: {"id": repo_id, "full_name": origin},
                root + "/branches/main": {"commit": {"sha": head}},
                root + "/releases/latest": release,
                root + "/commits/" + tag: {"sha": target},
                root + f"/compare/{TREE}...{head}?per_page=1": {
                    "status": "ahead", "ahead_by": 1, "behind_by": 0, "files": files},
            }[endpoint])

        with patch("gway_remote.android_release_status._snapshot", return_value=snapshot), \
             patch("gway_remote.android_rc_external_promotion.verify_release"), \
             patch("gway_remote.android_release_status.gate.gh", side_effect=gh):
            return release_status(ledger_path=self.path, api=remote)


    def test_bridge_uses_extracted_source_even_when_target_is_remote(self):
        status = self.external_status()
        diff = status["accumulated_android_changes"]
        self.assertEqual(status["main_sha"], HEAD)
        self.assertEqual((diff["base_sha"], diff["head_sha"]), (TREE, TREE))
        self.assertFalse(diff["has_android_changes"])
        self.assertEqual(status["blockers"], [])

    def test_extracted_diff_tracks_root_paths_and_renames_on_both_channels(self):
        for destination in (REPO, "arthexis/gway-android"):
            result = self.external_status(destination, head="e"*40,
                files=[{"filename": "app/B.kt", "previous_filename": "app/A.kt"}])
            diff = result["accumulated_android_changes"]
            self.assertEqual(diff["android_paths"], ["app/A.kt", "app/B.kt"])
            self.assertIn("android_changes_not_reserved", result["blockers"])

    def test_wrong_origin_or_truncation_cannot_clear_diff(self):
        result = self.external_status(repo_id=42)
        self.assertIsNone(result["accumulated_android_changes"])
        self.assertIn("android_diff_unverified", result["blockers"])
        result = self.external_status(head="e"*40, files=[{"filename": "app/X.kt"}]*300)
        self.assertIn("android_diff_incomplete", result["blockers"])

    def test_signed_successor_needs_owner_review_without_another_bridge_install(self):
        result = self.external_status(successor=True)
        self.assertEqual(result["active_candidate"]["next_stage"], "accepted")
        self.assertEqual(result["blockers"], ["external_publication_approval_pending"])
        self.assertFalse(result["publication_admission"])

    def test_published_idle_and_unreserved_android_changes(self):
        before = self.path.read_bytes()
        result = self.status()
        self.assertEqual(result["published"]["version_code"], 799)
        self.assertEqual(result["last_verified_installation"]["version_code"], 799)
        self.assertFalse(result["last_verified_installation"]["live_device_verified"])
        self.assertIsNone(result["active_candidate"])
        self.assertEqual(result["candidate_state"], "idle")
        self.assertIs(result["publication_hold"], False)
        self.assertEqual(result["accumulated_android_changes"]["android_paths"], ["android/app/X.kt"])
        self.assertIn("android_changes_not_reserved", result["blockers"])
        self.assertNotIn("DO_NOT_EXPORT", json.dumps(result))
        self.assertEqual(before, self.path.read_bytes())
        self.assertFalse(result["publication_admission"])

    def test_new_reservation_and_unknown_dispatch_are_not_replayed(self):
        c = self.candidate(800, HEAD)
        self.allocate(c)
        self.db.db.execute("INSERT INTO dispatch_intent VALUES (?,?,?,?)",
                           (c.candidate_id, "built", "PRIVATE INPUT", None))
        self.db.db.execute("CREATE TABLE coordinator_run(candidate_id TEXT, stage TEXT, spec TEXT, run_id INTEGER)")
        self.db.db.execute("INSERT INTO coordinator_run VALUES (?,?,?,?)",
                           (c.candidate_id, "ci", "PRIVATE SPEC", 55))
        result = self.status()
        self.assertEqual(result["active_candidate"]["next_stage"], "built")
        self.assertEqual(result["candidate_state"], "reserved")
        self.assertIn("dispatch_reconciliation_required", result["blockers"])
        self.assertIn({"stage": "ci", "run_id": 55, "status": "in_progress"}, result["operations"])
        self.assertNotIn("PRIVATE", json.dumps(result))
        self.assertFalse(result["publication_admission"])

    def test_external_reservation_preserves_legacy_status_without_cross_repo_reads(self):
        c = RepositoryCandidate("f"*40, TREE, 800, "0.2.800")
        self.allocate(c)
        from gway_remote.android_rc_external import build_inputs
        self.db.claim_dispatch(c.candidate_id, "built", build_inputs(c))
        self.db.bind_dispatch(c.candidate_id, "built", 55)
        result = self.status()
        self.assertEqual(result["latest_reserved"]["repository_id"], c.repository_id)
        self.assertEqual(result["active_candidate"]["next_stage"], "built")
        self.assertEqual(result["last_verified_installation"]["version_code"], 799)
        self.assertIn("external_candidate_signer_not_admitted", result["blockers"])
        self.assertNotIn("main_advanced_compatibility_review_required", result["blockers"])
        self.assertNotIn("actions/runs/55", self.calls)
        self.assertFalse(result["publication_admission"])

    def test_review_ready_keeps_actual_installation_separate(self):
        c=self.candidate(800,HEAD)
        self.allocate(c)
        self.db.record(c.candidate_id,"built",{"run_id":1})
        self.db.record(c.candidate_id,"signed",{"run_id":2,"artifact_id":3,"apk_sha256":DIGEST})
        self.db.record(c.candidate_id,"review_ready",{"scope":"owner_review_ready_v1",
            "candidate_id":c.candidate_id,"signing_run_id":2,"artifact_id":3,"apk_sha256":DIGEST})
        result=self.status()
        self.assertEqual(result["active_candidate"]["next_stage"],"approved")
        self.assertEqual(result["active_candidate"]["physical_acceptance"],"not_run")
        self.assertEqual(result["last_verified_installation"]["version_code"],799)
        self.assertNotIn("authenticated_acceptance_pending",result["blockers"])
        self.assertIn("publication_approval_pending",result["blockers"])

    def test_independent_reads_overlap_with_two_worker_ceiling(self):
        first = threading.Barrier(2, timeout=2)
        second = threading.Barrier(2, timeout=2)
        lock = threading.Lock()
        active = peak = 0

        def api(path, *, timeout):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
            try:
                if path in {"releases/latest", "branches/main"}:
                    first.wait()
                if path.startswith(("contents/", "compare/")):
                    second.wait()
                return self.api(path, timeout=timeout)
            finally:
                with lock:
                    active -= 1

        result = release_status(ledger_path=self.path, api=api)
        self.assertEqual(peak, 2)
        self.assertIs(result["publication_hold"], False)
        self.assertTrue(result["accumulated_android_changes"]["complete"])
        self.assertEqual(len(self.calls), 5)

    def test_queued_reads_respect_the_same_observation_deadline(self):
        first = threading.Barrier(2, timeout=2)
        lock = threading.Lock()
        now = 0

        def clock():
            with lock:
                return now

        def api(path, *, timeout):
            nonlocal now
            if path not in {"releases/latest", "branches/main"}:
                self.fail("API request dispatched after budget expiry")
            first.wait()
            with lock:
                now = 11.75
            return self.api(path, timeout=timeout)

        result = release_status(ledger_path=self.path, api=api, clock=clock)
        self.assertCountEqual(self.calls, ["releases/latest", "branches/main"])
        self.assertIsNone(result["published"])
        self.assertIsNotNone(result["main_sha"])
        self.assertIsNone(result["publication_hold"])
        self.assertIn("publication_policy_unverified", result["blockers"])

    def test_missing_ledger_does_not_create_it(self):
        missing = self.path.parent / "missing.sqlite"
        result = release_status(ledger_path=missing, api=self.api)
        self.assertFalse(missing.exists())
        self.assertEqual(result["candidate_state"], "unknown")
        self.assertIn("ledger_unavailable_or_invalid", result["blockers"])

    def test_github_error_preserves_receipt_but_not_idle_claim(self):
        def offline(path, *, timeout):
            raise OSError("SECRET_ERROR")
        result = release_status(ledger_path=self.path, api=offline)
        self.assertEqual(result["last_verified_installation"]["version_code"], 799)
        self.assertIsNone(result["published"])
        self.assertEqual(result["candidate_state"], "unknown")
        self.assertNotIn("SECRET_ERROR", json.dumps(result))

    def test_publication_hold_is_observation_not_admission(self):
        def held(path, *, timeout):
            if path.startswith("contents/"):
                return {"encoding": "base64", "content": base64.b64encode(
                    b"# ANDROID_PUBLICATION_HOLD_718").decode()}
            return self.api(path, timeout=timeout)
        result = release_status(ledger_path=self.path, api=held)
        self.assertIs(result["publication_hold"], True)
        self.assertIn("publication_held", result["blockers"])
        self.assertFalse(result["publication_admission"])

    def test_truncated_diff_is_not_complete(self):
        def truncated(path, *, timeout):
            if path.startswith("compare/"):
                return {"status": "ahead", "ahead_by": 40, "behind_by": 0,
                        "files": [{"filename": f"docs/file-{i}.md"} for i in range(300)]}
            return self.api(path, timeout=timeout)
        result = release_status(ledger_path=self.path, api=truncated)
        diff = result["accumulated_android_changes"]
        self.assertFalse(diff["complete"])
        self.assertIsNone(diff["has_android_changes"])

    def test_mcp_read_only_no_device_lock_or_trace(self):
        tool = next(t for t in mcp_android.TOOLS if t["name"] == "release_status")
        self.assertTrue(tool["annotations"]["readOnlyHint"])
        self.assertFalse(tool["annotations"]["destructiveHint"])
        with patch.object(mcp_android, "_device_session", side_effect=AssertionError("USB lock")), \
             patch.object(mcp_android.diagnostics, "invocation", side_effect=AssertionError("trace")), \
             patch.object(mcp_android.Device, "invoke", side_effect=AssertionError("ADB")), \
             patch("gway_remote.android_release_status.release_status", return_value={"schema": "fixture"}) as read:
            response = mcp_android.call_tool("release_status", {})
            self.assertEqual(json.loads(response["content"][0]["text"]), {"schema": "fixture"})
            self.assertTrue(mcp_android.call_tool("release_status", {"path": "/tmp/other"})["isError"])
            read.assert_called_once_with()
