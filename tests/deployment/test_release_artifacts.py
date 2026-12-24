"""Cross-artifact immutable source contract, no host changes."""
import hashlib
import io
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
import zipfile
from unittest.mock import patch

from gway_remote import release_artifacts as artifacts


class ArtifactContractTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.repo = self.root / "source"
        self.repo.mkdir()
        self.git("init", "-q")
        self.pkg = self.repo / "gway_remote"
        self.pkg.mkdir()
        (self.pkg / "__init__.py").write_bytes(b"")
        (self.pkg / "__main__.py").write_bytes(b"def main(): print('committed')\n")
        (self.repo / "deploy/mcp-bearer").mkdir(parents=True)
        (self.repo / "deploy/mcp-bearer/config").write_text("isolated")
        self.git("add", ".")
        self.git("-c", "user.name=test", "-c", "user.email=test@example.invalid",
                 "commit", "-qm", "fixture")
        self.revision = self.git("rev-parse", "HEAD").decode().strip()

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.repo), *args])

    def test_exact_commit_same_receiver_digest_and_isolated_mcp(self):
        revision, archive = artifacts.committed_archive(self.repo)
        self.assertEqual(revision, self.revision)
        old_format = self.git("archive", "--format=tar", "HEAD", "--", "gway_remote")
        self.assertEqual(hashlib.sha256(archive).digest(), hashlib.sha256(old_format).digest())
        files = artifacts.archive_files(archive)
        (self.pkg / "__main__.py").write_bytes(b"raise RuntimeError()")
        (self.pkg / "__pycache__").mkdir()
        (self.pkg / "__pycache__/bad.pyc").write_bytes(b"cache")
        (self.pkg / "untracked.py").write_bytes(b"unreviewed")
        self.assertEqual(artifacts.committed_archive(self.repo, revision)[1], archive)
        _, mcp = artifacts.committed_archive(self.repo, revision,
                                            roots=("gway_remote", "deploy/mcp-bearer"))
        mcp_files = artifacts.archive_files(mcp, roots=("gway_remote", "deploy/mcp-bearer"))
        self.assertEqual(mcp_files, {**files, "deploy/mcp-bearer/config": b"isolated"})
        self.assertNotIn("deploy/mcp-bearer/config", files)

    def test_deterministic_zipapp_and_strict_verification(self):
        _, archive = artifacts.committed_archive(self.repo)
        files = artifacts.archive_files(archive)
        first = self.root / "a.pyz"
        second = self.root / "b.pyz"
        artifacts.build_zipapp(first, files)
        old_umask = os.umask(0o077)
        try:
            artifacts.build_zipapp(second, files)
        finally:
            os.umask(old_umask)
        self.assertEqual(first.read_bytes(), second.read_bytes())
        self.assertEqual(subprocess.check_output(["python3", str(first)]), b"committed\n")
        with zipfile.ZipFile(second, "a") as bundle:
            bundle.writestr("gway_remote/__pycache__/bad.pyc", b"cache")
        with self.assertRaises(ValueError):
            artifacts.verify_zipapp(second.read_bytes(), files)

    def test_zipapp_content_or_entrypoint_drift_is_rejected(self):
        _, archive = artifacts.committed_archive(self.repo)
        files = artifacts.archive_files(archive)
        out = self.root / "drift.pyz"
        for bad in ("gway_remote/__main__.py", "__main__.py"):
            with self.subTest(bad=bad):
                with out.open("wb") as stream:
                    stream.write(artifacts.SHEBANG)
                    with zipfile.ZipFile(stream, "w") as bundle:
                        for name, payload in {**files, "__main__.py": artifacts.ENTRYPOINT}.items():
                            bundle.writestr(name, b"unreviewed" if name == bad else payload)
                with self.assertRaises(ValueError):
                    artifacts.verify_zipapp(out.read_bytes(), files)

    def test_valid_zip_members_cannot_certify_a_foreign_executable(self):
        _, archive = artifacts.committed_archive(self.repo)
        files = artifacts.archive_files(archive)
        for prefix in (b"", b"#!/bin/sh\nexit 0\n", artifacts.SHEBANG + b"unreviewed\n"):
            with self.subTest(prefix=prefix):
                stream = io.BytesIO()
                stream.write(prefix)
                with zipfile.ZipFile(stream, "w") as bundle:
                    for name, payload in {**files, "__main__.py": artifacts.ENTRYPOINT}.items():
                        bundle.writestr(name, payload)
                with self.assertRaisesRegex(ValueError, "executable envelope"):
                    artifacts.verify_zipapp(stream.getvalue(), files)

    def receiver_fixture(self):
        root = self.root / "opt"
        root.mkdir()
        revision, archive = artifacts.committed_archive(self.repo)
        files = artifacts.archive_files(archive)
        digest = artifacts.sha256(archive)
        release = root / ".package-releases" / digest
        for name, payload in files.items():
            dest = release / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(payload)
        (release / artifacts.SOURCE_MANIFEST).write_bytes(
            artifacts.manifest_bytes(revision, files, archive_digest=digest))
        (root / "gway_remote").symlink_to(f".package-releases/{digest}/gway_remote")
        return root, release

    def test_stage_only_is_idempotent_and_preserves_live_receiver(self):
        root, release = self.receiver_fixture()
        live = root / "gway_remote"
        pointer, manifest = os.readlink(live), (release / artifacts.SOURCE_MANIFEST).read_bytes()
        self.assertTrue(artifacts.stage_cli(self.repo, self.revision, root, uid=os.getuid()))
        stage = root / "releases" / self.revision
        self.assertEqual({p.name for p in stage.iterdir()},
                         {artifacts.STAGE_ARCHIVE, artifacts.STAGE_REVISION, artifacts.SOURCE_MANIFEST,
                          artifacts.STAGE_DIGEST})
        before = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in stage.iterdir()}
        self.assertFalse(artifacts.stage_cli(self.repo, self.revision, root, uid=os.getuid()))
        self.assertEqual(before, {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in stage.iterdir()})
        self.assertEqual(os.readlink(live), pointer)
        self.assertEqual((release / artifacts.SOURCE_MANIFEST).read_bytes(), manifest)
        self.assertFalse((root / "current").exists())
        self.assertFalse((root / "previous").exists())

    def test_failed_probe_does_not_publish_stage(self):
        root = self.root / "opt"
        with patch.object(artifacts, "_probe_stage", side_effect=subprocess.CalledProcessError(1, "probe")):
            with self.assertRaises(subprocess.CalledProcessError):
                artifacts.stage_cli(self.repo, self.revision, root, uid=os.getuid())
        self.assertEqual(list((root / "releases").iterdir()), [])
        self.assertFalse((root / "gway_remote").exists())

    def test_probe_mutation_cannot_publish_candidate(self):
        root = self.root / "opt"
        def mutate(stage):
            (stage / artifacts.STAGE_ARCHIVE).write_bytes(b"changed")
        with patch.object(artifacts, "_probe_stage", side_effect=mutate):
            with self.assertRaisesRegex(ValueError, "staged CLI digest mismatch"):
                artifacts.stage_cli(self.repo, self.revision, root, uid=os.getuid())
        self.assertEqual(list((root / "releases").iterdir()), [])

    def test_existing_drift_is_not_replaced_or_used_for_cli_install(self):
        root, _ = self.receiver_fixture()
        uid = os.getuid()
        self.assertTrue(artifacts.stage_cli(self.repo, self.revision, root, uid=uid))
        stage = root / "releases" / self.revision
        out = self.root / "out.pyz"
        self.assertEqual(artifacts.build_installed_cli(root, out, uid=uid), "staged")
        original = out.read_bytes()
        self.assertEqual(original, (stage / artifacts.STAGE_ARCHIVE).read_bytes())
        # Manifest-valid older source is not enough after ZIP data drift.
        with zipfile.ZipFile(stage / artifacts.STAGE_ARCHIVE, "a") as bundle:
            bundle.comment = b"modified metadata"
        changed = (stage / artifacts.STAGE_ARCHIVE).read_bytes()
        # The source bytes still validate, but the staged executable's
        # original digest no longer matches. Refuse to reuse or rewrite it.
        _, archive = artifacts.committed_archive(self.repo)
        artifacts.verify_zipapp(changed, artifacts.archive_files(archive))
        with self.assertRaisesRegex(ValueError, "staged CLI digest mismatch"):
            artifacts.stage_cli(self.repo, self.revision, root, uid=uid)
        self.assertEqual(artifacts.build_installed_cli(root, out, uid=uid), "built")
        self.assertEqual(out.read_bytes(), original)
        self.assertEqual((stage / artifacts.STAGE_ARCHIVE).read_bytes(), changed)

    def test_legacy_unmanifested_stage_revalidated_but_never_reused(self):
        root, _ = self.receiver_fixture()
        uid = os.getuid()
        self.assertTrue(artifacts.stage_cli(self.repo, self.revision, root, uid=uid))
        stage = root / "releases" / self.revision
        (stage / artifacts.STAGE_DIGEST).unlink()
        out = self.root / "out.pyz"
        self.assertFalse(artifacts.stage_cli(self.repo, self.revision, root, uid=uid))
        self.assertEqual(artifacts.build_installed_cli(root, out, uid=uid), "built")
        (stage / artifacts.SOURCE_MANIFEST).unlink()
        self.assertFalse(artifacts.stage_cli(self.repo, self.revision, root, uid=uid))
        self.assertFalse((stage / artifacts.SOURCE_MANIFEST).exists())
        self.assertFalse((stage / artifacts.STAGE_DIGEST).exists())
        self.assertEqual(artifacts.build_installed_cli(root, out, uid=uid), "built")
        # An explicit maintenance repair must not consult the stage.
        with patch.object(artifacts, "_stage_paths",
                          side_effect=AssertionError("repair consulted stage")):
            self.assertEqual(artifacts.build_installed_cli(root, out, uid=uid, legacy=True), "built")

    def test_symlinked_stage_parent_and_wrong_revision_are_refused(self):
        root = self.root / "opt"
        root.mkdir()
        outside = self.root / "outside"
        outside.mkdir()
        (root / "releases").symlink_to(outside)
        with self.assertRaises(ValueError):
            artifacts.stage_cli(self.repo, self.revision, root, uid=os.getuid())
        self.assertEqual(list(outside.iterdir()), [])
        (root / "releases").unlink()
        with self.assertRaises(ValueError):
            artifacts.stage_cli(self.repo, "HEAD", root, uid=os.getuid())
        self.assertFalse((root / "releases").exists())

    def test_committed_cache_and_symlinks_are_rejected(self):
        (self.pkg / "bad.pyc").write_bytes(b"cache")
        self.git("add", ".")
        self.git("-c", "user.name=test", "-c", "user.email=test@example.invalid",
                 "commit", "-qm", "bad")
        with self.assertRaises(ValueError):
            artifacts.archive_files(artifacts.committed_archive(self.repo)[1])
        (self.pkg / "bad.pyc").unlink()
        (self.pkg / "alias.py").symlink_to("__main__.py")
        self.git("add", "-A")
        self.git("-c", "user.name=test", "-c", "user.email=test@example.invalid",
                 "commit", "-qm", "bad link")
        with self.assertRaises(ValueError):
            artifacts.archive_files(artifacts.committed_archive(self.repo)[1])


if __name__ == "__main__":
    unittest.main()
