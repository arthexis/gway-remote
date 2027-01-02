"""Exercise the installed writer entry point against a private release tree."""
import hashlib
import json
import os
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/verify-mcp-writer.py"
PACKAGE = Path("deploy/mcp-bearer")
OLD = "8463712ebeb3b2ba366a5848fe2164755944c505"
GATEWAY = "gway-mcp-gateway.service"
LINK = "gway-mcp-link.service"
DROP = GATEWAY + ".d"
UNITS = Path("/etc/systemd/system")
CHECK = "/usr/local/libexec/gway-mcp-writer-policy"


class WriterPolicyTests(unittest.TestCase):
    def prepare(self, legacy=False):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        revision = OLD if legacy else "a" * 40
        self.units = self.root / UNITS.relative_to("/")
        (self.units / DROP).mkdir(parents=True)
        runtime = self.root / "opt/gway-mcp"
        self.release = runtime / "releases" / revision
        package = self.release / PACKAGE
        package.mkdir(parents=True)
        (runtime / "current").symlink_to("releases/" + revision)
        self.props = {}
        for unit, user, base in [(GATEWAY, "gway-mcp-gateway", "/var/lib/gway-mcp-exec"),
                                 (LINK, "gway-mcp-auth", "/var/lib/gway-mcp-auth")]:
            data = (ROOT / PACKAGE / unit).read_bytes()
            if legacy:
                data = b"".join(line for line in data.splitlines(True) if not line.startswith(b"ExecStartPre=")
                                and not (unit == LINK and line.startswith(b"CapabilityBoundingSet=")))
                # Exact prior git blobs, even under a shallow CI checkout.
                self.assertEqual(hashlib.sha256(data).hexdigest(), {
                    GATEWAY: "1f23932f25866ba6c841e9297d7f613db35989d517100ac6ed4e982f0a84fb4f",
                    LINK: "166bda58d3707d432c08e1c3a4ef377ed0138829e22b89901131171b499774cd"}[unit])
            (package / unit).write_bytes(data)
            (self.units / unit).write_bytes(data)
            props = dict(LoadState="loaded", FragmentPath=str(UNITS / unit), User=user,
                         NoNewPrivileges="yes", ProtectSystem="strict", ReadWritePaths=base,
                         AmbientCapabilities="", BindPaths="", StateDirectory="", LogsDirectory="",
                         CacheDirectory="", ConfigurationDirectory="", NeedDaemonReload="no",
                         CapabilityBoundingSet="cap_sys_admin" if legacy and unit == LINK else "",
                         DropInPaths="")
            if not legacy:
                props["ExecStartPre"] = CHECK + (" gateway" if unit == GATEWAY else " link")
            self.props[unit] = props
        self.gateway = self.props[GATEWAY]
        self.files = sorted((ROOT / PACKAGE / DROP).glob("*.conf"))
        self.gateway["DropInPaths"] = " ".join(str(UNITS / DROP / f"fixture-{i}.conf") for i in range(35))
        for file in self.files:
            target = package / file.name if legacy else package / DROP / file.name
            target.parent.mkdir(exist_ok=True)
            target.write_bytes(file.read_bytes())
            (self.units / DROP / file.name).write_bytes(file.read_bytes())
            self.gateway["DropInPaths"] += " " + str(UNITS / DROP / file.name)
            for line in file.read_text().splitlines():
                if line.startswith("ReadWritePaths="):
                    self.gateway["ReadWritePaths"] += " " + line.split("=", 1)[1]
        self.manifest = self.release / "manifest.json"
        self.manifest.write_text(json.dumps({"revision": revision, "sha256": {
            str(path.relative_to(self.release)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in package.rglob("*") if path.is_file()}}))
        for path in self.root.rglob("*"):
            if not path.is_symlink():
                path.chmod(0o755 if path.is_dir() else 0o644)
        self.first = self.units / DROP / self.files[0].name
        self.untrusted = None

    def verify(self, restore=False):
        # Translate only the two fixed host roots. Simulate root ownership on
        # the fixture without granting the test process any privilege.
        def local(path):
            return self.root / path.relative_to("/") if path.is_absolute() else path

        def show(argv, **kwargs):
            return "".join(f"{k}={v}\n" for k, v in self.props[argv[-1]].items())

        def owned(info, uid=0):
            fields = list(info)
            fields[4] = uid
            return os.stat_result(fields)

        readlink, open_fd, fstat, read_text = os.readlink, os.open, os.fstat, Path.read_text
        def lstat(path):
            return owned(os.stat(local(path), follow_symlinks=False), 42 if path == self.untrusted else 0)

        argv = [str(SCRIPT)] + (["--restore"] if restore else []) + ["gateway", "link"]
        with (patch("sys.argv", argv), patch.object(subprocess, "check_output", show),
              patch.object(os, "readlink", lambda p: readlink(local(p))),
              patch.object(Path, "lstat", lstat),
              patch.object(Path, "read_text", lambda p: read_text(local(p))),
              patch.object(os, "open", lambda p, flags: open_fd(local(p), flags)),
              patch.object(os, "fstat", lambda fd: owned(fstat(fd)))):
            runpy.run_path(str(SCRIPT), run_name="__main__")

    def test_forward_and_exact_legacy_restore_with_existing_dropins(self):
        for legacy in (False, True):
            self.prepare(legacy)
            self.assertEqual(len(self.gateway["DropInPaths"].split()), 37)
            self.verify(legacy)
            self.gateway["ReadWritePaths"] = self.gateway["ReadWritePaths"].replace(" -/", " /")
            self.verify(legacy)
            if legacy:
                with self.assertRaises(SystemExit):
                    self.verify(False)
            self.props[LINK]["ReadWritePaths"] += " /var/lib/gwayfeed"
            with self.assertRaises(SystemExit):
                self.verify(legacy)

    def test_future_extension_requires_both_release_declaration_and_loaded_file(self):
        self.prepare()
        name = "90-test-extension.conf"
        data = b"[Service]\nReadWritePaths=-/var/lib/fixture-only\n"
        member = PACKAGE / DROP / name
        for path in (self.units / DROP / name, self.release / member):
            path.write_bytes(data)
            path.chmod(0o644)
        self.gateway["ReadWritePaths"] += " -/var/lib/fixture-only"
        with self.assertRaises(SystemExit):
            self.verify()
        manifest = json.loads(self.manifest.read_text())
        manifest["sha256"][str(member)] = hashlib.sha256(data).hexdigest()
        self.manifest.write_text(json.dumps(manifest))
        with self.assertRaises(SystemExit):
            self.verify()
        self.gateway["DropInPaths"] += " " + str(UNITS / DROP / name)
        self.verify()

    def test_absent_extensions_only_allow_base(self):
        self.prepare()
        self.gateway["DropInPaths"] = ""
        with self.assertRaises(SystemExit):
            self.verify()
        self.gateway["ReadWritePaths"] = "/var/lib/gway-mcp-exec"
        self.verify()

    def test_tampering_and_unknown_writes_are_rejected(self):
        for case in ("bytes", "dir", "file", "uid", "hardlink", "symlink", "parent_link",
                     "manifest", "release", "unknown", "missing", "alias", "stale", "bind", "caps"):
            with self.subTest(case=case), self.assertRaises(SystemExit):
                self.prepare()
                if case == "bytes":
                    self.first.write_bytes(b"[Service]\n")
                elif case == "dir":
                    self.first.parent.chmod(0o775)
                elif case == "file":
                    self.first.chmod(0o664)
                elif case == "uid":
                    self.untrusted = UNITS / DROP
                elif case == "hardlink":
                    os.link(self.first, self.root / "alias")
                elif case in ("symlink", "parent_link"):
                    path = self.first if case == "symlink" else self.first.parent
                    saved = path.rename(self.root / "alias")
                    path.symlink_to(saved)
                elif case == "manifest":
                    self.manifest.write_text("{}")
                elif case == "release":
                    (self.release / PACKAGE / DROP / self.first.name).write_bytes(b"changed")
                    self.first.write_bytes(b"changed")
                elif case == "unknown":
                    self.gateway["ReadWritePaths"] += " /var/lib/unreviewed"
                elif case == "missing":
                    self.gateway["ReadWritePaths"] = self.gateway["ReadWritePaths"].split()[0]
                elif case == "alias":
                    self.gateway["DropInPaths"] = self.gateway["DropInPaths"].replace("/etc/", "/run/")
                elif case == "stale":
                    self.gateway["NeedDaemonReload"] = "yes"
                elif case == "bind":
                    self.gateway["BindPaths"] = "/var/lib"
                else:
                    self.gateway["CapabilityBoundingSet"] = "cap_sys_admin"
                self.verify()
