import io
import json
import zipfile
from pathlib import Path

import pytest

from gway_remote.browser_package import FILES, package_files


def sources():
    root = Path(__file__).resolve().parents[2] / "browser" / "firefox"
    return {name: (root / name).read_bytes() for name in FILES}


def test_repeatable_unsigned_package_exact_origin_and_identity():
    files = sources()
    one = package_files(files, "https://reports.example.test")
    assert one == package_files(files, "https://reports.example.test")
    with zipfile.ZipFile(io.BytesIO(one)) as archive:
        assert set(archive.namelist()) == set(FILES)
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["optional_permissions"] == ["https://reports.example.test/*"]
        assert manifest["permissions"] == ["activeTab", "nativeMessaging"]
        assert manifest["browser_specific_settings"]["gecko"]["id"] == "gway-browser@arthexis.com"
        assert archive.read("background.js") == files["background.js"]
        assert archive.read("reports.js") == files["reports.js"]


@pytest.mark.parametrize("origin", ["http://reports.test", "https://*.test", "https://a.test/path",
                                     "https://a.test:8443", "https://a.test@b.test"])
def test_invalid_origin(origin):
    with pytest.raises(ValueError):
        package_files(sources(), origin)


def test_refuse_expanded_permissions_or_extra_files():
    files = sources()
    manifest = json.loads(files["manifest.json"])
    manifest["permissions"].append("tabs")
    files["manifest.json"] = json.dumps(manifest).encode()
    with pytest.raises(ValueError):
        package_files(files, "https://reports.example.test")
    files = sources()
    files["extra.js"] = b""
    with pytest.raises(ValueError):
        package_files(files, "https://reports.example.test")
