"""Build an unsigned reproducible Firefox XPI from reviewed Git objects.

Firefox's normal signing and operator installation remain required.
No browser profile, signing account, or network operation is performed here.
"""
import argparse
import hashlib
import io
import json
from pathlib import Path
import re
import subprocess
import zipfile

FILES = ("manifest.json", "background.js", "reports.js")
ORIGIN = re.compile(r"https://[a-z0-9][a-z0-9.-]+[a-z0-9]\Z")
REVISION = re.compile(r"[0-9a-f]{40}\Z")


def package_files(files, origin):
    if (type(origin) is not str or not ORIGIN.fullmatch(origin) or
            set(files) != set(FILES) or any(type(v) is not bytes for v in files.values())):
        raise ValueError("invalid package inputs")
    manifest = json.loads(files["manifest.json"])
    if (manifest.get("manifest_version") != 2 or
            manifest.get("browser_specific_settings", {}).get("gecko", {}).get("id")
            != "gway-browser@arthexis.com" or
            manifest.get("permissions") != ["activeTab", "nativeMessaging"] or
            manifest.get("optional_permissions") != ["https://reports.example.invalid/*"]):
        raise ValueError("unexpected reviewed extension permissions or identity")
    manifest["optional_permissions"] = [origin + "/*"]
    payload = dict(files)
    payload["manifest.json"] = (json.dumps(manifest, sort_keys=True, indent=2) + "\n").encode()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as archive:
        for name in sorted(FILES):
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, payload[name])
    return buf.getvalue()


def from_git(repo, revision, origin):
    if not REVISION.fullmatch(revision):
        raise ValueError("revision must be a full lowercase commit SHA")
    def git(*args):
        return subprocess.run(["git", "-C", str(repo), *args], check=True,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              timeout=10).stdout
    if git("rev-parse", "--verify", revision + "^{commit}").decode().strip() != revision:
        raise ValueError("revision does not identify the exact commit")
    return package_files({name: git("show", revision + ":browser/firefox/" + name)
                          for name in FILES}, origin)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path("."))
    parser.add_argument("--revision", required=True)
    parser.add_argument("--origin", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    data = from_git(args.repo, args.revision, args.origin)
    with args.output.open("xb") as stream:
        stream.write(data)
    print(json.dumps({"revision": args.revision, "sha256": hashlib.sha256(data).hexdigest(),
                      "size": len(data), "signed": False}, sort_keys=True))


if __name__ == "__main__":
    main()
