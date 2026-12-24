import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from gway_remote.android_release_candidate import Candidate, CandidateLedger
from gway_remote.android_release_gate import verify_run_identity
from gway_remote.android_rc_auto_publish import (
    MODE, STAGE, PARENTS, PUBLISH_WORKFLOW, dispatch, verify_publication,
)
from gway_remote.android_rc_coordinator import setup, tracked


class AutoPublishTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.c = Candidate("a"*40, "b"*40, 809, "0.2.809")
        self.l = CandidateLedger(Path(self.tmp.name)/"ledger.sqlite")
        self.l.allocate(self.c, published_version=808, installed_version=800)
        setup(self.l)
        self.g = Mock()
        self.g.OWNER = "arthexis"
        self.g.REPO = "arthexis/gway-remote"
        self.g.api.side_effect = self.api
        self.g.verify_run_identity.side_effect = verify_run_identity
        self.digest = "c"*64
        self.title = f"Promote RC 809 {self.digest} owner-review 20"
        self.parent = self.run_data(10, next(iter(PARENTS)), f"Coordinate Android RC 809 {MODE}")
        self.child = self.run_data(30, PUBLISH_WORKFLOW, self.title)
        self.rows = []
        self.g.create_run.return_value = 30
        self.plan = patch("gway_remote.android_rc_auto_publish.promotion_plan",
                          return_value={"apk_sha256": self.digest}).start()
        self.addCleanup(patch.stopall)
        self.l.record(self.c.candidate_id, "built", {"run_id": 19})
        self.l.record(self.c.candidate_id, "signed", {"run_id": 20, "artifact_id": 21, "apk_sha256": self.digest})
        self.l.record(self.c.candidate_id, "review_ready", {
            "scope": "owner_review_ready_v2", "candidate_id": self.c.candidate_id,
            "artifact_id": 21, "apk_sha256": self.digest, "signing_run_id": 20})

    def tearDown(self):
        self.l.close()
        self.tmp.cleanup()

    def run_data(self, run_id, workflow, title):
        return {"id": run_id, "path": ".github/workflows/"+workflow,
                "status": "in_progress", "run_attempt": 1, "head_sha": self.c.source_sha,
                "event": "workflow_dispatch", "head_branch": "main",
                "repository": {"full_name": self.g.REPO}, "head_repository": {"full_name": self.g.REPO},
                "display_title": title, "actor": {"login": "arthexis"},
                "triggering_actor": {"login": "arthexis"}}

    def api(self, path):
        if path == "branches/main":
            return {"commit": {"sha": self.c.source_sha}}
        if path == "actions/runs/10":
            return self.parent
        if path == "actions/runs/30":
            return self.child
        if path.startswith("actions/workflows/"):
            return {"total_count": len(self.rows), "workflow_runs": self.rows}
        raise AssertionError(path)

    def step(self):
        return dispatch(self.l, self.c, self.g, Path(self.tmp.name),
                        revision=self.c.source_sha, parent_run=10)

    def test_exact_reservation_and_reuse(self):
        self.assertEqual(self.step()["run_id"], "30")
        self.assertEqual(self.step()["digest"], self.digest)
        self.g.create_run.assert_called_once_with(
            PUBLISH_WORKFLOW, source_sha=self.c.source_sha, source_tree=self.c.source_tree,
            version_code="809", apk_sha256=self.digest, review_sign_run="20",
            acceptance_run="0", confirmation="PUBLISH_EXACT_OWNER_REVIEWED_APK")
        self.assertEqual(tracked(self.l, self.c, STAGE)[1], 30)

    def test_prepare_only_and_wrong_owner_cannot_publish(self):
        self.parent["display_title"] = "Coordinate Android RC 809 PREPARE_SIGNED_APK"
        with self.assertRaisesRegex(ValueError, "owner_mode_required"):
            self.step()
        self.parent["display_title"] = f"Coordinate Android RC 809 {MODE}"
        self.parent["triggering_actor"] = {"login": "other"}
        with self.assertRaisesRegex(ValueError, "owner_or_attempt"):
            self.step()
        self.g.create_run.assert_not_called()

    def test_signing_preflight_failure_blocks_publication(self):
        self.plan.side_effect = ValueError("publication_held")
        with self.assertRaisesRegex(ValueError, "publication_held"):
            self.step()
        self.g.create_run.assert_not_called()
        self.assertIsNone(tracked(self.l, self.c, STAGE))

    def test_uncertain_dispatch_is_not_replayed(self):
        self.g.create_run.side_effect = RuntimeError("lost response")
        with self.assertRaisesRegex(RuntimeError, "lost response"):
            self.step()
        with self.assertRaisesRegex(ValueError, "dispatch_uncertain"):
            self.step()
        self.g.create_run.assert_called_once()

    def test_failed_child_and_existing_exact_run(self):
        self.rows = [self.child]
        self.child.update(status="completed", conclusion="failure")
        for _ in range(2):
            with self.assertRaisesRegex(ValueError, "failed_review_before_retry"):
                self.step()
        self.g.create_run.assert_not_called()

    def test_unsettled_title_after_dispatch_is_verified_after_completion(self):
        self.child.update(status="queued", display_title="Android release candidate (exact artifact promotion)")
        self.assertEqual(self.step()["run_id"], "30")
        self.assertEqual(tracked(self.l, self.c, STAGE)[1], 30)
        self.assertEqual(self.step()["run_id"], "30")
        self.g.create_run.assert_called_once()
        self.child.update(status="completed", conclusion="success", display_title=self.title)
        self.assertEqual(self.step()["run_id"], "30")
        self.g.create_run.assert_called_once()

    def test_identity_still_required_before_hosted_handoff(self):
        self.child.update(status="queued", display_title="unsettled", head_sha="f"*40)
        with self.assertRaisesRegex(RuntimeError, "unexpected workflow identity"):
            self.step()
        self.g.create_run.assert_called_once()
        self.assertEqual(tracked(self.l, self.c, STAGE)[1], 30)

    def test_hosted_final_title_mismatch_fails_closed(self):
        self.child.update(status="completed", conclusion="success", display_title="wrong")
        with self.assertRaisesRegex(ValueError, "run_unverified"):
            verify_publication(self.c, self.c.source_sha, 30, self.digest, 20,
                               adapter=self.g, observer=Mock(return_value="success"))
        self.g.api.assert_called_once_with("actions/runs/30")

    def test_hosted_completed_exact_release(self):
        self.child.update(status="completed", conclusion="success")
        tag = "android-v0.2.809"
        release = {"tag_name": tag, "target_commitish": self.c.source_sha,
                   "draft": False, "prerelease": False, "assets": [
                       {"name": "gway-remote.apk", "state": "uploaded", "digest": "sha256:"+self.digest}],
                   "body": "\n".join(["Android-Version-Code: 809", "Source-Commit: "+self.c.source_sha,
                                     "APK-SHA256: "+self.digest, "Owner-Review-Signing-Run: 20"])}
        def api(path):
            if path == "releases/latest":
                return release
            if path == "commits/"+tag:
                return {"sha": self.c.source_sha}
            return self.api(path)
        self.g.api.side_effect = api
        self.assertEqual(verify_publication(self.c, self.c.source_sha, 30, self.digest, 20,
                         adapter=self.g, observer=Mock(return_value="success")), tag)
        release["assets"][0]["digest"] = "sha256:"+"f"*64
        with self.assertRaisesRegex(ValueError, "release_asset_mismatch"):
            verify_publication(self.c, self.c.source_sha, 30, self.digest, 20,
                               adapter=self.g, observer=Mock(return_value="success"))

    def test_hosted_observer_fails_closed(self):
        with self.assertRaisesRegex(ValueError, "promotion_failed"):
            verify_publication(self.c, self.c.source_sha, 30, self.digest, 20,
                               adapter=self.g, observer=Mock(return_value="failure"))
        self.g.api.assert_not_called()


if __name__ == "__main__":
    unittest.main()
