"""Disposable files and real flock descriptors. No systemd or provider launch."""
from dataclasses import replace
import fcntl
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from gway_remote import maintenance_provider_facts as facts
from gway_remote.mcp_source_registry import SourceRegistration


class ProviderFactsTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        (self.root / "etc").mkdir()
        self.policy = self.root / "etc/policy"
        self.policy.touch()
        self.registry = self.root / "registry"
        self.registry.mkdir()
        (self.registry / "agentops.json").write_bytes(b"fixture")
        self.host = ("test-boot", (), "10")
        self.rows, self.pins, self.held = [], {}, {}
        for name in ("@registry", "agentops", "lcd_sound", "repo", "aeon_score", "odoo"):
            path = self.root / (name + ".lock")
            path.touch(mode=0o600)
            stream = path.open("rb")
            self.addCleanup(stream.close)
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.held[name] = path, stream.fileno(), path.stat()
            if name == "@registry":
                continue
            folder = self.root / name
            folder.mkdir()
            (folder / "cgroup.events").write_bytes(b"populated 0\nfrozen 0\n")
            exe = folder / "provider"
            exe.write_bytes(b"not executable code")
            exe.chmod(0o700)
            row = SourceRegistration(name, "b"*40, str(exe), (str(exe),), "owner", True)
            self.rows.append(row)
            actual = facts._registrations((row,))[name]
            info = folder.stat()
            self.pins[name] = facts.Pin(actual, actual, ((name, info.st_dev, info.st_ino),))
        for name, value in (("INSTALL_DIR", str(self.registry)), ("ROOT", self.root), ("_host", lambda: self.host),
                            ("discover_installed_providers", lambda: self.rows),
                            ("load_source_policy", lambda *a, **k: (self.rows, {}))):
            override = patch.object(facts, name, value)
            override.start()
            self.addCleanup(override.stop)

    def observe(self):
        return facts.observe(pins=self.pins, host=self.host, policy_path=str(self.policy),
                             policy_sha256="c"*64, held=self.held,
                             deadline_ns=time.monotonic_ns() + 5_000_000_000)

    def test_partial_facts_never_admit_and_expire(self):
        with self.observe() as read:
            self.assertEqual(read(), {"registrations": 5, "empty_subtrees": 5,
                                      "effects": "unverified", "backup_admitted": False})
        with self.assertRaises(ValueError):
            read()

    def test_kernel_unknown_or_populated(self):
        path = self.root / "repo/cgroup.events"
        for value in (b"populated 1\n", b"frozen 0\n", b"populated 0",
                      b"populated 1\npopulated 0\n", b"x"*4097):
            with self.subTest(value=value[:20]), self.assertRaises(ValueError):
                path.write_bytes(value)
                with self.observe():
                    self.fail()

    def test_caught_failure_invalidates_series(self):
        path = self.root / "odoo/cgroup.events"
        with self.assertRaisesRegex(ValueError, "provider-context"):
            with self.observe() as read:
                path.write_bytes(b"populated 1\n")
                with self.assertRaisesRegex(ValueError, "populated"):
                    read()
                path.write_bytes(b"populated 0\n")

    def test_boot_or_namespace_change(self):
        with self.assertRaisesRegex(ValueError, "provider-context"):
            with self.observe():
                self.host = ("other", (), "10")

    def test_directory_recycled(self):
        with self.assertRaisesRegex(ValueError, "cgroup-identity"):
            with self.observe():
                (self.root / "agentops").rename(self.root / "old")
                (self.root / "agentops").mkdir()
                (self.root / "old/provider").rename(self.root / "agentops/provider")

    def test_lost_registry_lock(self):
        with self.assertRaisesRegex(ValueError, "exclusion-lost"):
            with self.observe():
                fcntl.flock(self.held["@registry"][1], fcntl.LOCK_UN)

    def test_unreviewed_registration_or_changed_code(self):
        with self.assertRaisesRegex(ValueError, "provider-set"):
            with self.observe():
                self.rows.append(replace(self.rows[0], source_id="extra"))
        self.rows.pop()
        with self.assertRaisesRegex(ValueError, "provider-identity"):
            with self.observe():
                (self.root / "aeon_score/provider").write_bytes(b"different")

    def test_no_matching_gateway(self):
        with patch.object(facts, "load_source_policy", return_value=([], {})):
            with self.assertRaisesRegex(ValueError, "provider-identity"):
                with self.observe():
                    self.fail()

    def test_no_missing_lock_or_duplicate_subtree(self):
        self.pins["repo"] = replace(self.pins["repo"], subtrees=self.pins["odoo"].subtrees)
        with self.assertRaisesRegex(ValueError, "provider-subtrees"):
            with self.observe():
                self.fail()
        self.held.pop("repo")
        with self.assertRaisesRegex(ValueError, "provider-boundaries"):
            with self.observe():
                self.fail()

    def test_publication_restores_same_content_with_another_inode(self):
        path = self.registry / "agentops.json"
        with self.assertRaisesRegex(ValueError, "provider-publication-changed"):
            with self.observe():
                replacement = self.registry / "replacement"
                replacement.write_bytes(path.read_bytes())
                replacement.replace(path)

    def test_change_during_registry_load(self):
        def publish():
            (self.registry / "agentops.json").rename(self.registry / "other.json")
            return self.rows

        with patch.object(facts, "discover_installed_providers", publish):
            with self.assertRaisesRegex(ValueError, "provider-publication-race"):
                with self.observe():
                    self.fail()

    def repo_scope(self, change=lambda row: None):
        from gway_remote import maintenance_repo as repo

        path, fd, info = self.held["repo"]
        lock = self.root / ".local/share/gway-repo/.deploy.lock"
        lock.parent.mkdir(parents=True)
        path.rename(lock)
        pin = lock.stat()
        self.held["repo"] = lock, fd, pin
        outer = {k: v for k, v in self.held.items() if k != "repo"}
        home = patch.object(Path, "home", return_value=self.root)
        home.start()
        self.addCleanup(home.stop)
        manifest = patch.object(repo, "_manifest", return_value=None)
        manifest.start()
        self.addCleanup(manifest.stop)

        def native(challenge):
            row = dict(challenge=challenge, observed_ns=time.monotonic_ns(),
                       revision="b"*40, manifest_sha256="d"*64,
                       lock=(info.st_dev, info.st_ino), launchers=2,
                       external_effects="unverified", backup_admitted=False)
            change(row)
            return row

        return repo.with_repo(native=native, revision="b"*40, manifest_sha256="d"*64,
                              launchers=2, lock_stat=pin, held=outer, pins=self.pins,
                              host=self.host, policy_path=str(self.policy),
                              policy_sha256="c"*64, deadline_ns=time.monotonic_ns()+5_000_000_000)

    def test_join_uses_existing_repo_descriptor_and_leaves_it_held(self):
        with self.repo_scope() as sample:
            self.assertFalse(sample()["backup_admitted"])
        with self.assertRaises(ValueError):
            sample()
        with self.held["repo"][0].open("rb") as contender, self.assertRaises(BlockingIOError):
            fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_join_rejects_replay(self):
        with self.assertRaisesRegex(ValueError, "repo-observation"):
            with self.repo_scope(lambda row: row.update(challenge="stale")):
                self.fail()

    def test_join_rejects_second_descriptor(self):
        scope = self.repo_scope()
        with self.held["repo"][0].open("rb"), self.assertRaisesRegex(ValueError, "ambiguous"):
            with scope:
                self.fail()

    def test_join_rechecks_scope_after_native_read(self):
        def activate(row):
            (self.root / "repo/cgroup.events").write_bytes(b"populated 1\n")
        with self.assertRaisesRegex(ValueError, "populated"):
            with self.repo_scope(activate):
                self.fail()
