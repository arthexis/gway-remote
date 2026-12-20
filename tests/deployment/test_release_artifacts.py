"""Cross-artifact immutable source contract, no host changes."""
import hashlib
import io
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
import zipfile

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
