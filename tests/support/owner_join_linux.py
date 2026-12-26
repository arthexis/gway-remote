"""Offline cross-package smoke. Synthetic registry ownership, cgroups, renderer and policy."""

import fcntl
import hashlib
import importlib.util
import json
import os
import time
from contextlib import contextmanager, nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from gway_repo import release_guard as guard
from gway_repo import release_observation as native

from gway_remote import maintenance_lcd as lcd
from gway_remote import maintenance_provider_facts as facts
from gway_remote import maintenance_repo as remote
from gway_remote import mcp_installed_providers as providers


def digest(b):
    return hashlib.sha256(b).hexdigest()


@pytest.fixture
def joint(tmp_path, monkeypatch):
    home = tmp_path.resolve()
    monkeypatch.setenv("HOME", str(home))
    root = home / ".local/share/gway-repo"
    rev, old = "a" * 40, "b" * 40
    with guard.writer(root, "stage", rev):
        pass
    directory = root / "releases"
    directory.mkdir(mode=0o700)
    for v in [old, rev]:
        (directory / v).mkdir(mode=0o700)
        exe = directory / v / "bin/gway-repo-mcp"
        exe.parent.mkdir()
        exe.write_bytes(v.encode())
        exe.chmod(0o700)
    checkout = root / "checkouts" / rev
    checkout.mkdir(parents=True)
    runner = checkout / "deploy.sh"
    runner.write_bytes(b"not runnable")
    runner.chmod(0o700)
    entry = {
        "source_id": "repo",
        "revision": rev,
        "executable": str(exe),
        "argv": [str(exe)],
        "deployment": {
            "schema": 1,
            "checkout": str(checkout),
            "runner": str(runner),
            "revision": rev,
        },
    }
    registry = home / "registry"
    registry.mkdir(mode=0o700)
    manifest = registry / "repo.json"
    raw = json.dumps(entry).encode()
    manifest.write_bytes(raw)
    manifest.chmod(0o600)
    policy = home / "policy" / "gateway"
    policy.parent.mkdir()
    policy.write_bytes(b"fixture")
    # Only the two synthetic registry paths are reported as administrative.
    orig = Path.lstat

    class Admin:
        st_uid = 0

        def __init__(self, value):
            self.value = value

        def __getattr__(self, key):
            return getattr(self.value, key)

    def fake(self):
        value = orig(self)
        return Admin(value) if self in (registry, manifest) else value

    orig_fd = os.fstat

    def fake_fd(fd):
        result = orig_fd(fd)
        if os.path.samestat(result, orig(manifest)):
            return Admin(result)
        return result

    monkeypatch.setattr(Path, "lstat", fake)
    monkeypatch.setattr(os, "fstat", fake_fd)
    monkeypatch.setattr(native, "MANIFEST", manifest)
    for module in (facts, remote):
        monkeypatch.setattr(module, "INSTALL_DIR", str(registry))
        monkeypatch.setattr(
            module,
            "discover_installed_providers",
            lambda: providers.discover_installed_providers(registry),
        )
    monkeypatch.setattr(facts, "load_source_policy", lambda *a, **k: ((), {}))
    host = ("test-boot", (), "1")
    monkeypatch.setattr(facts, "_host", lambda: host)
    tree = home / "cgroup"
    folder = tree / "repo"
    folder.mkdir(parents=True)
    events = folder / "cgroup.events"
    events.write_bytes(b"populated 0\nfrozen 0\n")
    monkeypatch.setattr(facts, "ROOT", tree)
    reviewed = dict(entry, run_as="arthe", enabled=True)
    expected = digest(
        json.dumps(
            {
                "registration": reviewed,
                "code": digest(rev.encode()),
                "runner": digest(b"not runnable"),
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    )
    pin = facts.Pin(expected, None, (("repo", folder.stat().st_dev, folder.stat().st_ino),))
    lock = root / guard.LOCK
    st = lock.stat()
    reglock = home / "reg.lock"
    reglock.touch(mode=0o600)
    deadline = time.monotonic_ns() + 10_000_000_000
    with reglock.open("rb") as fd:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        local = {
            "uid": os.getuid(),
            "lock": (st.st_dev, st.st_ino),
            "active": rev,
            "manifest_sha256": digest(raw),
            "runner_sha256": digest(b"not runnable"),
            "releases": {v: digest(v.encode()) for v in [old, rev]},
            "deadline_ns": deadline,
        }
        outer = {
            "revision": rev,
            "manifest_sha256": digest(raw),
            "launchers": 2,
            "lock_stat": st,
            "held": {"@registry": (reglock, fd.fileno(), reglock.stat())},
            "deadline_ns": deadline,
            "pins": {"repo": pin},
            "host": host,
            "policy_path": str(policy),
            "policy_sha256": digest(b"fixture"),
        }
        yield SimpleNamespace(**locals())


def test_joint(joint):
    x = joint
    with native.observe(**x.local) as reader:
        with remote.with_repo(native=reader, **x.outer) as sample:
            for op in ("stage", "publish", "prune"):
                with pytest.raises(BlockingIOError), guard.writer(x.root, op, x.rev):
                    pytest.fail()
                assert sample() == {
                    "registrations": 1,
                    "empty_subtrees": 1,
                    "effects": "unverified",
                    "backup_admitted": False,
                }
        with pytest.raises(BlockingIOError), guard.writer(x.root, "stage", x.rev):
            pytest.fail()
    with pytest.raises(ValueError):
        sample()
    with guard.inventory(x.root) as check:
        assert check()["pending"] is None


@pytest.mark.parametrize(
    "fault",
    ["registry", "owner", "pending", "staging", "replacement", "retained", "subtree", "runner"],
)
def test_change(joint, fault):
    x = joint
    entered = False
    with (
        pytest.raises(ValueError),
        native.observe(**x.local) as reader,
        remote.with_repo(native=reader, **x.outer) as sample,
    ):
        assert sample()["backup_admitted"] is False
        entered = True
        if fault == "registry":
            fcntl.flock(x.fd, fcntl.LOCK_UN)
        if fault == "owner":
            x.lock.rename(x.root / "old")
            x.lock.touch(mode=0o600)
        if fault == "pending":
            (x.root / guard.PENDING).touch(mode=0o600)
        if fault == "staging":
            (x.directory / ".stage.abcdefgh").mkdir(mode=0o700)
        if fault == "replacement":
            tmp = x.registry / "temp"
            tmp.write_bytes(x.raw)
            tmp.replace(x.manifest)
        if fault == "retained":
            (x.directory / x.old / "bin/gway-repo-mcp").write_bytes(b"new")
        if fault == "subtree":
            x.events.write_bytes(b"populated 1\n")
        if fault == "runner":
            x.runner.write_bytes(b"changed")
        with pytest.raises(ValueError):
            sample()
    assert entered


@contextmanager
def trio(joint):
    x = joint
    spec = importlib.util.spec_from_file_location(
        "lcd_fixture",
        Path(os.environ["LCD_SOURCE"]).resolve(strict=True) / "tests/test_release_activation.py",
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    case = mod.ActivationTests()
    with patch.object(
        mod.tempfile,
        "TemporaryDirectory",
        return_value=SimpleNamespace(name=str(x.home), cleanup=lambda: None),
    ):
        case.setUp()
    try:
        start = case.observation()
        mod.evidence._renderer.return_value = ("loaded", "inactive", "dead", "0", "0", "")
        files = {
            str(p.relative_to(case.new)): (p.read_bytes(), p.stat().st_mode & 0o777)
            for p in case.new.rglob("*")
            if p.is_file()
        }
        payload = mod.evidence.payload_digest(files)
        st = case.new.stat()
        shared = (x.home / ".local/state/gway-lcd-sound/deploy.lock").stat()
        mgr = x.home / "manager.lock"
        mgr.touch(mode=0o600)
        m = mgr.stat()
        pin = lcd.DisplayPin(
            "b" * 40,
            payload,
            (st.st_dev, st.st_ino, st.st_ctime_ns, st.st_mtime_ns),
            (os.major(shared.st_dev), os.minor(shared.st_dev), shared.st_ino),
            (m.st_dev, m.st_ino),
            mod.evidence._renderer.return_value,
        )
        subtree = x.tree / "lcd"
        subtree.mkdir()
        (subtree / "cgroup.events").write_bytes(b"populated 0\nfrozen 0\n")
        f = subtree.stat()
        display = x.home / "standalone"
        display.write_bytes(b"fixture")
        display.chmod(0o700)
        entry = {
            "source_id": "lcd_sound",
            "revision": "b" * 40,
            "executable": str(display),
            "argv": [str(display)],
        }
        manifest = x.registry / "lcd_sound.json"
        manifest.write_text(json.dumps(entry))
        manifest.chmod(0o600)
        raw = Path.lstat
        with patch.object(Path, "lstat", lambda p: x.Admin(x.orig(p)) if p == manifest else raw(p)):
            approved = dict(entry, run_as="arthe", enabled=True, deployment=None)
            expected = digest(
                json.dumps(
                    {"registration": approved, "code": digest(b"fixture"), "runner": None},
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode()
            )
            x.outer["pins"]["lcd_sound"] = facts.Pin(expected, None, (("lcd", f.st_dev, f.st_ino),))
            with mgr.open("rb") as manager:
                fcntl.flock(manager, fcntl.LOCK_EX | fcntl.LOCK_NB)
                x.outer["held"]["lcd_sound"] = (mgr, manager.fileno(), m)
                with native.observe(**x.local) as repo_reader, start() as display_reader:
                    yield SimpleNamespace(**locals())
    finally:
        case.doCleanups()


def test_complete_join(joint):
    with trio(joint) as t:
        check_clean(t)


def check_clean(t):
    with lcd.with_display(
        pin=t.pin, reader=t.display_reader, repo=dict(t.x.outer, native=t.repo_reader)
    ) as sample:
        assert sample() == {
            "registrations": 2,
            "empty_subtrees": 2,
            "effects": "unverified",
            "backup_admitted": False,
        }
        with pytest.raises(BlockingIOError), guard.writer(t.x.root, "publish", t.x.rev):
            pytest.fail()
        with pytest.raises(t.mod.locks.UnsafeLock):
            t.mod.locks.verify(t.x.home)


@pytest.mark.parametrize(
    "fault", ["manager", "unloaded", "renderer", "journal", "restart", "code", "live", "staging"]
)
def test_three_way_rejects(joint, fault):
    entered = False
    with (
        pytest.raises(ValueError),
        trio(joint) as t,
        lcd.with_display(
            pin=t.pin, reader=t.display_reader, repo=dict(t.x.outer, native=t.repo_reader)
        ) as sample,
    ):
        assert sample()["effects"] == "unverified"
        entered = True
        if fault == "manager":
            fcntl.flock(t.manager, fcntl.LOCK_UN)
        if fault == "unloaded":
            t.mod.evidence._renderer.return_value = ("not-found", "inactive", "dead", "0", "0", "")
        if fault == "renderer":
            t.mod.evidence._renderer.return_value = (
                "loaded",
                "active",
                "running",
                "0",
                "31",
                "f" * 32,
            )
        if fault == "journal":
            t.case.layout.journal.write_bytes(b"pending")
        if fault == "restart":
            t.case.layout.marker.write_bytes(b"pending")
        if fault == "code":
            next(p for p in t.case.new.rglob("*") if p.is_file()).write_bytes(b"changed")
        if fault == "live":
            (t.subtree / "cgroup.events").write_bytes(b"populated 1\n")
        if fault == "staging":
            (t.x.directory / ".stage.abcdefgh").mkdir(mode=0o700)
        with pytest.raises(ValueError):
            sample()
    assert entered


@contextmanager
def four(joint):
    from gway_remote import maintenance_agentops as ops

    spec = importlib.util.spec_from_file_location(
        "ops_fixture",
        Path(os.environ["OPS_SOURCE"]).resolve(strict=True) / "tests/test_maintenance_effects.py",
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    x = joint
    record = mod.fixtures.repair.provider_fields(
        x.home / ".local/share/gway-agent-ops/current", "a" * 40
    )
    manifest = x.registry / "agentops.json"
    manifest.write_bytes(json.dumps(record).encode())
    manifest.chmod(0o600)
    with trio(x) as t:
        case = mod.fixtures.ReleaseObservationTests()
        try:
            # Both upstream fixtures normally create their own private home.
            # Reuse the already-created bin and unit directories for this test.
            mkdir = Path.mkdir

            def shared(path, mode=0o777, parents=False, exist_ok=False):
                return mkdir(
                    path,
                    mode,
                    parents,
                    exist_ok or path in (x.home / ".local/bin", x.home / ".config/systemd/user"),
                )

            with (
                patch.object(
                    mod.fixtures.tempfile, "TemporaryDirectory", return_value=nullcontext(x.home)
                ),
                patch.object(Path, "mkdir", shared),
            ):
                case.setUp()
            mod.prepare(case)
            assert record == mod.fixtures.repair.provider_fields(
                case.root / "current", case.revision
            )
            folder = x.tree / "ops"
            folder.mkdir()
            (folder / "cgroup.events").write_bytes(b"populated 0\nfrozen 0\n")
            st = folder.stat()
            original, by_fd = Path.lstat, os.fstat
            approved = dict(record, run_as="arthe", enabled=True, deployment=None)
            expected = digest(
                json.dumps(
                    {"registration": approved, "code": digest(b"fixture"), "runner": None},
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode()
            )
            stamp = facts._stamp
            x.outer["pins"]["agentops"] = facts.Pin(
                expected,
                None,
                (("ops", st.st_dev, st.st_ino),),
                stamp((case.root / "current").lstat()),
            )
            pin = ops.AgentPin(
                case.revision,
                case.previous,
                case.options["manifest_sha256"],
                digest((case.root / mod.fixtures.state.HISTORY).read_bytes()),
                tuple(mod.fixtures.repair.identity(case.current)),
                stamp((case.root / ".deploy.lock").stat()),
                mod.effects.evidence_digest(case.pin),
                case.pin.slots,
                frozenset(case.digests),
            )

            def fake_fd(fd):
                val = by_fd(fd)
                return x.Admin(val) if os.path.samestat(val, original(manifest)) else val

            display = dict(
                pin=t.pin, reader=t.display_reader, repo=dict(x.outer, native=t.repo_reader)
            )
            with (
                patch.object(
                    Path, "lstat", lambda p: x.Admin(original(p)) if p == manifest else original(p)
                ),
                patch.object(os, "fstat", fake_fd),
                mod.effects.observe(
                    case.owner,
                    checkpoint=case.pin,
                    locks=case.locks,
                    indexes=case.indexes,
                    options=case.options,
                    deadline_ns=x.deadline,
                ) as native_ops,
            ):
                yield SimpleNamespace(**locals())
        finally:
            case.doCleanups()


def test_four_owners(joint):
    with (
        four(joint) as a,
        a.ops.with_agentops(pin=a.pin, native=a.native_ops, display=a.display) as sample,
    ):
        assert sample() == {
            "registrations": 3,
            "empty_subtrees": 3,
            "effects": "unverified",
            "backup_admitted": False,
        }
        with (a.case.root / ".deploy.lock").open("rb") as lock, pytest.raises(BlockingIOError):
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    with pytest.raises(ValueError):
        sample()


@pytest.mark.parametrize(
    "fault",
    [
        "lock",
        "lease",
        "settlement",
        "renderer",
        "systemd",
        "current",
        "prune",
        "cgroup",
        "manifest",
    ],
)
def test_four_reject(joint, fault):
    entered = False
    with (
        pytest.raises((ValueError, FileNotFoundError)),
        four(joint) as a,
        a.ops.with_agentops(pin=a.pin, native=a.native_ops, display=a.display) as sample,
    ):
        entered = True
        if fault == "lock":
            fcntl.flock(a.case.locks["direct_install"][1], fcntl.LOCK_UN)
        if fault == "lease":
            leases = a.case.root / "dispatch/distributed-leases"
            leases.mkdir(mode=0o700, exist_ok=True)
            (leases / "unsettled").touch(mode=0o600)
        if fault == "settlement":
            a.case.indexes[1].write_bytes(b"{")
        if fault == "renderer":
            a.t.case.layout.marker.write_bytes(b"pending")
        if fault == "systemd":
            a.case.fields["Job"] = "19"
        if fault == "current":
            link = a.case.root / "current"
            link.unlink()
            link.symlink_to(a.case.current)
        if fault == "prune":
            (a.x.directory / ".stage.abcdefgh").mkdir(mode=0o700)
        if fault == "cgroup":
            (a.folder / "cgroup.events").write_bytes(b"populated 1\n")
        if fault == "manifest":
            a.manifest.write_bytes(b"{}")
        with pytest.raises((ValueError, FileNotFoundError)):
            sample()
    assert entered
