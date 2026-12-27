"""Disposable direct writer and manager boundary through the executor socket."""
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tests.support.legacy_box import box_rehearsal as r, box_writer_runtime as runtime
from tests.core import test_box_rehearsal as fixtures


class HeldWriter(unittest.TestCase):
    def setUp(self):
        owner = self.owner = fixtures.Rehearsal("test_success")
        self.addCleanup(owner.doCleanups)
        owner.setUp()
        temp = tempfile.TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.target = root / "config"
        self.target.write_text("first")
        self.writer = root / "publish.py"
        self.writer.write_text("""from pathlib import Path
import fcntl
root = Path(__file__).parent
with (root / "lock").open() as f:
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit(75)
    (root / "new").write_text("second")
    (root / "new").replace(root / "config")
""")
        lock = root / "lock"
        lock.touch(mode=0o600)
        unit = root / "publish.service"
        unit.write_text("[Service]\nType=oneshot\nExecStart=/usr/bin/python3 " + str(self.writer))
        self.props = dict(Id=unit.name, LoadState="loaded", ActiveState="inactive", SubState="dead",
                          Job="0", MainPID="0", ControlPID="0", ControlGroup="", NeedDaemonReload="no",
                          FragmentPath=str(unit), DropInPaths="", StateChangeTimestampMonotonic="12",
                          InvocationID="", KillMode="control-group")
        row = dict(operation="edit", lock=str(lock), resource="config", kind="mutate",
                   identity=fixtures.fixture.identity(lock))
        owner.spec["writers"].append(row)
        self.binding = dict(method="stable-tree", selectors=[dict(kind="directory", path=str(root))])
        self.entry = dict(operation="edit", binding=r.digest(row),
                          programs=[dict(path=str(self.writer), sha256=r.sha(self.writer.read_bytes()))],
                          unit=dict(name=unit.name, manager="system", fragment_sha256=r.sha(unit.read_bytes())),
                          outcome=dict(atomic_file=str(self.target), binding_sha256=r.digest(self.binding)))
        self.source = dict(method=runtime.METHOD, entries=[self.entry], operations=["edit"])
        owner.spec["runtime"] = [self.source]
        owner.case.plan["groups"]["files"] = dict(requires=[], system_review=False, members={
            "config": dict(method="stable-tree", proof="stable-tree-restore", binding_sha256=r.digest(self.binding))})
        def show(argv, **kwargs):
            self.assertEqual(argv[:2], ["/usr/bin/systemctl", "show"])
            self.assertEqual(argv[-1], unit.name)
            return SimpleNamespace(stdout="".join(f"{k}={v}\n" for k, v in self.props.items()))
        stub = patch.object(runtime, "_show", side_effect=show)
        stub.start()
        self.addCleanup(stub.stop)

    def publish(self):
        return subprocess.run([sys.executable, "-IBS", str(self.writer)], timeout=2).returncode

    def verify(self):
        rows = self.owner.spec["writers"]
        r.select_writers(self.source, rows, {"config": self.binding}, r.digest)
        self.assertEqual(self.publish(), 75)
        return rows

    def test_exclusion_and_next_attempt(self):
        self.owner.pair(self.verify)
        self.owner.free()
        self.assertEqual(self.target.read_text(), "first")
        self.assertEqual(self.publish(), 0)
        self.owner.pair(self.verify)
        self.owner.free()

    def test_manager_and_effect_drift(self):
        for key, value in (("Job", "3"), ("ControlPID", "14"), ("ControlGroup", "/busy"),
                           ("StateChangeTimestampMonotonic", "13"), ("NeedDaemonReload", "yes")):
            before = self.props[key]
            def change():
                self.props[key] = value
                return self.owner.spec["writers"]
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.owner.pair(change)
            self.owner.free()
            self.props[key] = before
        def drift():
            self.target.write_text("foreign")
            return self.owner.spec["writers"]
        with self.assertRaises(ValueError):
            self.owner.pair(drift)
        self.owner.free()

    def test_missing_or_rebound(self):
        with self.assertRaises(ValueError):
            r.select_writers(self.source, self.owner.spec["writers"],
                             {"config": dict(self.binding, selectors=[])}, r.digest)
        self.writer.write_text("different")
        with self.assertRaises(ValueError):
            self.owner.pair(self.verify)
        self.owner.free()


    def pin_drop_ins(self):
        folder = self.writer.parent / "publish.service.d"
        folder.mkdir(mode=0o700)
        paths = [folder / f"{n}-limits.conf" for n in (10, 20, 30)]
        for path in paths:
            path.write_text("[Service]\nTimeoutStopSec=5\n")
        self.props["DropInPaths"] = " ".join(map(str, paths))
        self.entry["unit"]["drop_in_paths"] = list(map(str, paths))
        self.entry["programs"].extend(dict(path=str(p), sha256=r.sha(p.read_bytes())) for p in paths)
        return paths

    def test_reviewed_order_and_legacy(self):
        paths = self.pin_drop_ins()
        self.owner.pair(self.verify)
        self.owner.free()
        reported = self.props["DropInPaths"]
        pins = self.entry["unit"].pop("drop_in_paths")
        with self.assertRaises(ValueError):
            self.owner.pair(self.verify)
        self.owner.free()
        self.entry["unit"]["drop_in_paths"] = pins
        for value in ("", " ".join(map(str, reversed(paths))), reported + " /extra.conf"):
            self.props["DropInPaths"] = value
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.owner.pair(self.verify)
            self.owner.free()
        for bad in (pins[:2] + pins[:1], pins[:2] + ["/unreviewed.conf"], None):
            self.entry["unit"]["drop_in_paths"] = bad
            with self.assertRaises(ValueError):
                runtime.layout(self.source, self.owner.spec["writers"])

    def test_drop_in_drift_under_exclusion(self):
        path = self.pin_drop_ins()[1]
        data = path.read_bytes()

        def replace():
            new = path.with_suffix(".new")
            new.write_bytes(data)
            new.replace(path)
            return self.owner.spec["writers"]

        with self.assertRaises(ValueError):
            self.owner.pair(replace)
        self.owner.free()
        path.write_bytes(data + b"# changed")
        with self.assertRaises(ValueError):
            self.owner.pair(self.verify)
        self.owner.free()
        path.write_bytes(data)
        path.chmod(0o666)
        with self.assertRaises(ValueError):
            self.owner.pair(self.verify)
        self.owner.free()
        other = path.with_suffix(".other")
        path.rename(other)
        other.chmod(0o600)
        path.symlink_to(other)
        with self.assertRaises(ValueError):
            self.owner.pair(self.verify)
        self.owner.free()
