import json
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from gway_remote.android_rc_published_lab import installer, reserve_install, upgrade_needed, validate_revision
from gway_remote.android_release_candidate import Candidate, SignedArtifact


class PublishedLabTests(unittest.TestCase):
    def setUp(self):
        self.c = Candidate("a"*40, "b"*40, 813, "0.2.813")
        self.artifact = SignedArtifact(self.c, "c"*64, "d"*64, 10, 20)

    def test_only_incremental_or_exact_same_apk(self):
        installed = {"package": self.c.package, "version_code": 800,
                     "apk_sha256": "e"*64, "certificate_sha256": "d"*64}
        self.assertTrue(upgrade_needed(self.artifact, installed))
        self.assertFalse(upgrade_needed(self.artifact, dict(installed, version_code=813, apk_sha256="c"*64)))
        for updates in ({"version_code": 813}, {"version_code": 814}, {"version_code": 0},
                        {"certificate_sha256": "e"*64}, {"package": "other"},
                        {"apk_sha256": "not-verified"}):
            with self.subTest(updates=updates), self.assertRaises(ValueError):
                upgrade_needed(self.artifact, dict(installed, **updates))

    def test_intent_no_replay_or_symlink(self):
        with TemporaryDirectory() as path:
            root = Path(path)
            receipt = root / f"published-lab-{self.c.candidate_id}.json"
            reserve_install(root, self.artifact, 42)
            self.assertEqual(json.loads(receipt.read_text()), {"run_id": 42, "apk_sha256": "c"*64})
            self.assertEqual(receipt.stat().st_mode & 0o777, 0o600)
            with self.assertRaisesRegex(ValueError, "prior_attempt"):
                reserve_install(root, self.artifact, 43)
            receipt.unlink()
            receipt.symlink_to(root / "unexpected")
            with self.assertRaisesRegex(ValueError, "prior_attempt"):
                reserve_install(root, self.artifact, 44)
            self.assertFalse((root / "unexpected").exists())

    def test_compatible_runner_is_main_and_has_identical_android_tree(self):
        revision = "e"*40
        current_tree, android_tree = "f"*40, "1"*40
        same = {"truncated": False, "tree": [{"mode": "040000", "path": "android",
                                             "type": "tree", "sha": android_tree}]}
        data = {"branches/main": {"commit": {"sha": revision}},
                f"compare/{self.c.source_sha}...{revision}":
                    {"status": "ahead", "merge_base_commit": {"sha": self.c.source_sha}},
                f"git/commits/{revision}": {"tree": {"sha": current_tree}},
                f"git/trees/{current_tree}": same, f"git/trees/{self.c.source_tree}": same}
        gate = Mock()
        gate.api.side_effect = data.__getitem__
        validate_revision(self.c, revision, gate)
        with self.assertRaisesRegex(ValueError, "superseded"):
            validate_revision(self.c, self.c.source_sha, gate)
        data[f"git/trees/{current_tree}"] = dict(same,
            tree=[dict(same["tree"][0], sha="2"*40)])
        with self.assertRaisesRegex(ValueError, "android_since_publication_changed"):
            validate_revision(self.c, revision, gate)
        data[f"compare/{self.c.source_sha}...{revision}"]["status"] = "diverged"
        with self.assertRaisesRegex(ValueError, "not_ancestor"):
            validate_revision(self.c, revision, gate)

    def test_upgrade_uses_verified_file_and_no_reinstall_on_resume(self):
        payload = b"a" * 20000
        digest = hashlib.sha256(payload).hexdigest()
        artifact = SignedArtifact(self.c, digest, "d"*64, 10, 20)
        old = {"package": self.c.package, "version_code": 800,
               "apk_sha256": "e"*64, "certificate_sha256": "d"*64}
        new = dict(old, version_code=813, apk_sha256=digest)
        gate = Mock()
        gate.api.side_effect = {"branches/main": {"commit": {"sha": self.c.source_sha}},
            "releases/latest": {"id": 17, "draft": False, "prerelease": False,
                "tag_name": "android-v0.2.813", "target_commitish": self.c.source_sha,
                "assets": [{"name": "gway-remote.apk", "state": "uploaded", "digest": "sha256:"+digest}],
                "body": f"Android-Version-Code: 813\nSource-Commit: {self.c.source_sha}\n"
                        f"APK-SHA256: {digest}\nOwner-Review-Signing-Run: 20"}}.__getitem__
        device = Mock()
        device.screen_state.return_value = {"screen_on": True, "locked": False}
        device.serial.return_value = "test-usb"
        with TemporaryDirectory() as path:
            root = Path(path)
            directory = root / "artifacts"
            directory.mkdir(mode=0o700)
            apk = directory / f"{self.c.candidate_id}.apk"
            apk.write_bytes(payload)
            apk.chmod(0o600)
            with patch("gway_remote.android_canary_certificate.installed_evidence",
                       side_effect=[old, old, new, new]), \
                 patch("gway_remote.android_canary_certificate.certificate_sha256",
                       return_value=artifact.certificate_sha256), \
                 patch("gway_remote.android_canary_install.authorized_usb", return_value="test-usb"), \
                 patch("gway_remote.android_canary_install.run_command") as adb, \
                 patch("gway_remote.android_canary_install.adb_install_succeeded", return_value=True):
                run = installer(root, self.c.source_sha, gate)
                self.assertEqual(run(artifact, device, "test-usb", 51), "incremental_update")
                self.assertEqual(run(artifact, device, "test-usb", 52), "already_exact")
                adb.assert_called_once_with(
                    ["/usr/bin/adb", "-s", "test-usb", "install", "-r", str(apk)], 100)
