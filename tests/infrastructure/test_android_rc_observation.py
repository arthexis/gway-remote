import json
from gway_remote.android_rc_coordinator import setup
import unittest
from unittest.mock import patch

from gway_remote import android_rc_observation as obs


class ObservationTests(unittest.TestCase):
    def setUp(self):
        self.base = obs.RepositoryCandidate("a"*40, "b"*40, 80, "0.2.80")
        self.target = obs.RepositoryCandidate("c"*40, "d"*40, 81, "0.2.81")
        self.identity = dict(package=self.base.package, version_code=80,
                             apk_sha256="a"*64, certificate_sha256="b"*64,
                             scope="installed_apk_v2_certificate_evidence")
        self.release = dict(id=11, target_commitish=self.base.source_sha, tag_name="android-v0.2.80",
                            draft=False, prerelease=False,
                            assets=[dict(name="gway-remote.apk", state="uploaded", digest="sha256:"+"a"*64)])
        self.pub = dict(destination=self.base.repository, candidate_id=self.base.candidate_id,
                        release_id=11, lab_install_run=None, apk_sha256="a"*64, certificate_sha256="b"*64)

    def verify(self, **changes):
        args = dict(base=self.base, target=self.target, published=self.pub, release=self.release,
                    certificate="b"*64, audit=self.identity, live=self.identity)
        return obs.verify_identity(**{**args, **changes})

    def test_exact_and_fail_closed(self):
        self.assertEqual(self.verify(), self.identity)
        for field in self.identity:
            for source in ("audit", "live"):
                with self.subTest(field=field, source=source), self.assertRaises(ValueError):
                    self.verify(**{source: {**self.identity, field: "wrong"}})
        for change in (dict(id=12), dict(draft=True), dict(prerelease=True), dict(assets=[]),
                       dict(assets=self.release["assets"]*2), dict(target_commitish="f"*40),
                       dict(tag_name="android-v0.2.81")):
            with self.assertRaises(ValueError):
                self.verify(release={**self.release, **change})
        with self.assertRaises(ValueError):
            self.verify(target=self.base)
        with self.assertRaises(ValueError):
            self.verify(certificate="f"*64)

    @patch.object(obs.gate, "gh")
    @patch.object(obs.gate, "api")
    @patch.object(obs, "verified_run")
    def test_runner_and_unique_evidence(self, verified, api, gh):
        repo = {"id": obs.SigningBackend.REPOSITORY_ID}
        verified.return_value = dict(repository=repo, head_repository=repo,
                                     status="completed", conclusion="success")
        job = dict(name="audit", runner_name="gway-001", id=1, run_id=2, conclusion="success")
        api.return_value = dict(total_count=1, jobs=[job])
        line = "audit\tRead installed public APK evidence only\t2026-01-01 " + json.dumps(self.identity)
        gh.return_value = line
        self.assertEqual(obs.audited_apk(2, "a"*40), self.identity)
        gh.return_value = line + "\n" + line
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            obs.audited_apk(2, "a"*40)
        job["runner_name"] = "other"
        with self.assertRaisesRegex(ValueError, "wrong_audit_runner"):
            obs.audited_apk(2, "a"*40)

    def test_replay_preserves_history_and_conflicts_fail(self):
        ledger = obs.CandidateLedger(":memory:")
        self.addCleanup(ledger.close)
        ledger.allocate(self.target, published_version=80, installed_version=80)
        db = ledger.db
        history = ledger.read(self.target.candidate_id)
        db.execute("BEGIN IMMEDIATE")
        event = dict(kind="observed", target=self.target.candidate_id, audit_run=2,
                     identity=self.identity, device_digest="d"*64)
        stamp = obs.append_observation(db, event)
        self.assertEqual(stamp, obs.append_observation(db, event))
        for change in (dict(device_digest="e"*64), dict(audit_run=3)):
            with self.assertRaisesRegex(ValueError, "observation_conflict"):
                obs.append_observation(db, {**event, **change})
        self.assertEqual(ledger.read(self.target.candidate_id), history)
        self.assertEqual(db.execute("SELECT count(*) FROM android_baseline_observation").fetchone()[0], 1)

    def test_unresolved_outer_reservation_blocks_observation(self):
        ledger = obs.CandidateLedger(":memory:")
        self.addCleanup(ledger.close)
        ledger.allocate(self.target, published_version=80, installed_version=80)
        setup(ledger)
        ledger.db.execute("INSERT INTO coordinator_run VALUES (?, 'install', '{}', NULL)",
                          (self.target.candidate_id,))
        with self.assertRaisesRegex(ValueError, "reconcile_existing_install"):
            obs.signed_candidate(ledger, self.target.candidate_id)

    def test_executor_must_be_exact_reviewed_merge(self):
        signer, old, revision, tree, head = (x*40 for x in "abcde")
        repo = {"id":obs.SigningBackend.REPOSITORY_ID, "full_name":obs.SigningBackend.REPO}
        run = dict(id=1, head_sha=head, head_repository=repo, repository=repo, status="completed",
                   path=".github/workflows/ci.yml", run_attempt=1, event="pull_request", conclusion="success")
        parents = [{"sha":signer}, {"sha":head}]
        blobs = [dict(path=p, type="blob", mode="100644", sha="1"*40) for p in obs.DELIVERY_PATHS]
        rows = {
            "actions/runs/1":run,
            "git/commits/"+revision:dict(parents=parents, tree=dict(sha=tree)),
            "git/commits/"+head:dict(tree=dict(sha=tree)),
            "git/commits/"+signer:dict(tree=dict(sha=old)),
            "git/trees/"+old+"?recursive=1":dict(sha=old, truncated=False, tree=[]),
            "git/trees/"+tree+"?recursive=1":dict(sha=tree, truncated=False, tree=blobs),
        }
        def check():
            obs.verify_executor(rows.__getitem__, signer, revision, tree, head, 1)
        check()
        for obj, change in ((run, dict(conclusion="failure")), (run, dict(run_attempt=2)),
                            (parents[0], dict(sha="9"*40)), (rows["git/commits/"+head]["tree"], dict(sha=old)),
                            (rows["git/trees/"+tree+"?recursive=1"], dict(truncated=True))):
            with patch.dict(obj, change), self.assertRaises(ValueError):
                check()
        blobs.append(dict(path=".github/workflows/android-release-candidate-sign.yml",
                          type="blob", mode="100644", sha="2"*40))
        with self.assertRaisesRegex(ValueError, "executor_scope_mismatch"):
            check()
