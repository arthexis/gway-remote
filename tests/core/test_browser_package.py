import io
import json
import unittest
import zipfile
from pathlib import Path

from gway_remote.browser_package import FILES, package_files


def sources():
    root = Path(__file__).resolve().parents[2] / "browser" / "firefox"
    return {name: (root / name).read_bytes() for name in FILES}


class BrowserPackageTests(unittest.TestCase):
    def test_repeatable_unsigned_package_exact_origin_and_identity(self):
        files = sources()
        one = package_files(files, "https://reports.example.test")
        self.assertEqual(one, package_files(files, "https://reports.example.test"))
        with zipfile.ZipFile(io.BytesIO(one)) as archive:
            self.assertEqual(set(archive.namelist()), set(FILES))
            manifest = json.loads(archive.read("manifest.json"))
            self.assertEqual(manifest["optional_permissions"], ["https://reports.example.test/*"])
            self.assertEqual(manifest["permissions"], ["activeTab", "nativeMessaging"])
            self.assertEqual(manifest["browser_specific_settings"]["gecko"]["id"], "gway-browser@arthexis.com")
            self.assertEqual(archive.read("background.js"), files["background.js"])
            self.assertEqual(archive.read("reports.js"), files["reports.js"])

    def test_invalid_origin(self):
        for origin in ("http://reports.test", "https://*.test", "https://a.test/path",
                       "https://a.test:8443", "https://a.test@b.test"):
            with self.subTest(origin=origin), self.assertRaises(ValueError):
                package_files(sources(), origin)

    def test_refuse_expanded_permissions_or_extra_files(self):
        files = sources()
        manifest = json.loads(files["manifest.json"])
        manifest["permissions"].append("tabs")
        files["manifest.json"] = json.dumps(manifest).encode()
        with self.assertRaises(ValueError):
            package_files(files, "https://reports.example.test")
        files = sources()
        files["extra.js"] = b""
        with self.assertRaises(ValueError):
            package_files(files, "https://reports.example.test")
