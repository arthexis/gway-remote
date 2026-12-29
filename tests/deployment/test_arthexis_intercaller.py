"""No network, system service, privileged account or production artifacts."""
import hashlib
import importlib.util
import io
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[2]


def pair():
    spec = importlib.util.spec_from_file_location(
        "intercaller", ROOT / "deploy/abb/arthexis-intercaller.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def fixture(names):
    stream = io.BytesIO()
    with ZipFile(stream, "w") as archive:
        for name in names:
            entry = ZipInfo(name)
            entry.external_attr = (stat.S_IFREG | 0o644) << 16
            archive.writestr(entry, b"example")
    return stream.getvalue()


class IntercallerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        m = self.m = pair()
        m.BASE = Path(self.tmp.name)
        m.DROP = m.BASE / "override" / "60-intercaller.conf"
        m.ZIP = m.BASE / "kit.zip"
        self.blob = fixture(sorted(m.REQUIRED))
        self.pin(self.blob)
        m.restart = Mock()
        m.ready = Mock()

        def download(f):
            f.write(self.blob)
            m.verify(f)
        m.download = Mock(side_effect=download)

    def pin(self, payload):
        self.m.SHA = hashlib.sha256(payload).hexdigest()
        self.m.SIZE = len(payload)

    def install(self):
        with patch.object(self.m, "trusted", side_effect=self.check_local_owner):
            self.m.install()

    @staticmethod
    def check_local_owner(path, directory=False):
        meta = path.lstat()
        if (meta.st_uid != os.getuid() or path.is_symlink()
                or (not directory and stat.S_IMODE(meta.st_mode) != 0o444)):
            raise RuntimeError("unsafe test artifact")

    def test_idempotent_and_read_only(self):
        self.install()
        self.install()
        self.m.download.assert_called_once()
        self.m.restart.assert_called_once()
        self.assertEqual(self.m.ZIP.read_bytes(), self.blob)
        self.assertEqual(self.m.DROP.read_text(),
                         f"[Service]\nEnvironment=ARTHEXIS_INTERCAL_ZIP={self.m.ZIP}\n")
        self.assertEqual(self.m.ready.call_args_list[-1].args, (True,))

    def test_rollback_and_recheck(self):
        self.m.ready.side_effect = [None, RuntimeError("health"), None]
        with self.assertRaisesRegex(RuntimeError, "health"):
            self.install()
        self.assertEqual(list(self.m.BASE.iterdir()), [])
        self.assertEqual(self.m.restart.call_count, 2)
        self.assertEqual(self.m.ready.call_args_list[-1].args, (False,))

    def test_bad_pin_does_not_publish_or_restart(self):
        for data in (self.blob[:-1], b"x" * len(self.blob)):
            with self.assertRaises(RuntimeError):
                self.m.verify(io.BytesIO(data))
        self.m.SHA = "0" * 64
        with self.assertRaises(RuntimeError):
            self.install()
        self.assertEqual(list(self.m.BASE.iterdir()), [])
        self.m.restart.assert_not_called()

    def test_rejects_unsafe_or_incomplete_archives_even_with_matching_hash(self):
        for bad in ("../path", "site/../path", "/absolute", "a\\b", "a//b"):
            data = fixture([*self.m.REQUIRED, bad])
            self.pin(data)
            with self.assertRaises(RuntimeError):
                self.m.verify(io.BytesIO(data))
        data = fixture(["site/worker.mjs"])
        self.pin(data)
        with self.assertRaises(RuntimeError):
            self.m.verify(io.BytesIO(data))

    def test_foreign_override_and_symlink_untouched(self):
        self.m.DROP.parent.mkdir()
        self.m.DROP.write_text("operator-owned")
        self.m.DROP.chmod(0o444)
        with self.assertRaises(RuntimeError):
            self.install()
        self.m.ZIP.symlink_to(self.m.DROP)
        with self.assertRaises(RuntimeError):
            self.install()
        self.assertEqual(self.m.DROP.read_text(), "operator-owned")
        self.m.download.assert_not_called()
        self.m.restart.assert_not_called()

    def test_duplicate_and_symlink_are_rejected(self):
        for symlink in (True, False):
            stream = io.BytesIO(fixture(sorted(self.m.REQUIRED)))
            with ZipFile(stream, "a") as archive:
                if symlink:
                    entry = ZipInfo("site/link")
                    entry.external_attr = (stat.S_IFLNK | 0o777) << 16
                    archive.writestr(entry, "worker.mjs")
                else:
                    with self.assertWarns(UserWarning):
                        archive.writestr("site/worker.mjs", b"duplicate")
            self.pin(stream.getvalue())
            with self.assertRaises(RuntimeError):
                self.m.verify(stream)

    def test_exact_dispatch(self):
        workflow = (ROOT / ".github/workflows/arthexis-abb-auto.yml").read_text()
        self.assertIn("install_intercaller:", workflow)
        script = (ROOT / "scripts/reconcile-arthexis-main.sh").read_text()
        self.assertIn(self.m.APP, script)
        self.assertIn('[[ "$provider_only" == 0 && "$preview_only" == 0 && -z "$retry" ]]', script)
        self.assertLess(script.index("deployments_drained()"), script.index("arthexis-intercaller.py"))
        self.assertLess(script.index("arthexis-intercaller.py"), script.index("Already active:"))
