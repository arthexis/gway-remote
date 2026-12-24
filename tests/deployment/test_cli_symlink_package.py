"""CLI uses the verified receiver pointer, never generated cache files."""
import os
from pathlib import Path
import tempfile
import unittest
import zipfile

from gway_remote import release_artifacts as artifacts


class CliPackageSymlinkTests(unittest.TestCase):
    def test_managed_receiver_manifest_and_cache_exclusion(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            digest = "a" * 64
            package = root / ".package-releases" / digest / "gway_remote"
            package.mkdir(parents=True)
            files = {"gway_remote/__init__.py": b"",
                     "gway_remote/__main__.py": b"def main(): pass\n"}
            for name, payload in files.items():
                (package.parent / name).write_bytes(payload)
            (root / "gway_remote").symlink_to(f".package-releases/{digest}/gway_remote")
            (package / "__pycache__").mkdir()
            (package / "__pycache__/__main__.cpython-311.pyc").write_bytes(b"cache")
            with self.assertRaisesRegex(ValueError, "missing receiver source manifest"):
                artifacts.installed_files(root, uid=os.getuid())
            self.assertEqual(artifacts.installed_files(root, uid=os.getuid(), legacy=True), files)
            marker = package.parent / artifacts.SOURCE_MANIFEST
            marker.write_bytes(artifacts.manifest_bytes("b" * 40, files, archive_digest=digest))
            source = artifacts.installed_files(root, uid=os.getuid())
            out = root / "out.pyz"
            artifacts.build_zipapp(out, source)
            with zipfile.ZipFile(out) as archive:
                self.assertEqual(set(archive.namelist()), {*files, "__main__.py"})
            (package / "unexpected.py").write_text("bad")
            for legacy in (False, True):
                with self.assertRaisesRegex(ValueError, "source manifest mismatch"):
                    artifacts.installed_files(root, uid=os.getuid(), legacy=legacy)


if __name__ == "__main__":
    unittest.main()
