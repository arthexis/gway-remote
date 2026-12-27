"""Run with Box #144 tests. No device, live state, or backup admission."""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from gway_remote import mcp_deployment_broker as broker
from tests.support.legacy_box import box_rehearsal as r
from tests.core.test_box_capture_scope import identity, CaptureTests
from tests.core.test_box_rehearsal import Rehearsal
from tests.core.test_broker_generation import Generation


def fixture_inventory(root, case, spec, fault):
    # Only the disposable fixture publisher can change the cursor. Produce
    # actual intent before the atomic replace and settlement after readback.
    def write(name, value):
        path = root / name
        data = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
        path.write_bytes(data)
        return dict(path=str(path), sha256=r.sha(data))

    operations = [w["operation"] for w in spec["writers"]]
    generation = r.digest(spec["writers"])
    source = dict(generation=generation, operations=operations, high_water=1, roles=["publish"])
    mutation = r.digest([generation, "replace-cursor"])
    target = b"1"
    with open(spec["writers"][0]["lock"], "rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        source["intent"] = write("intent", dict(kind="intent", generation=generation,
                                  entries=[[1, "publish", mutation, r.sha(target)]]))
        new = case.cursor.with_suffix(".new")
        new.write_bytes(target)
        new.replace(case.cursor)
        if fault != "pending":
            source["settled"] = write("settled", dict(kind="settled", generation=generation,
                                       entries=[[1, "publish", mutation, r.sha(case.cursor.read_bytes())]]))
        else:
            source["settled"] = write("settled", dict(kind="settled", generation=generation, entries=[]))
    evidence = {k: spec[k] for k in ("node", "boot", "uid", "registry", "writers")}
    evidence.update(system_units=[], effects=[source])
    index = write("inventory", evidence)
    return dict(evidence, inventory_path=index["path"], inventory_sha256=index["sha256"])


def run(mode, fault=None):
    from test_live_capture import LiveCapture
    case = LiveCapture("test_" + mode)
    generation = Generation("test_restart_preserves_revocation")
    owner = CaptureTests("test_both_modes")
    channel = Rehearsal("test_success")
    try:
        case.setUp()
        owner.setUp()
        owner.jobs.thaw_admission(owner.token)
        generation.state, generation.jobs = owner.state, owner.jobs
        generation.prepare_request()
        generation.verify_retired()
        owner.jobs.freeze_admission(owner.token)
        channel.bind(owner)
        terminal = owner.state / ("request-" + "d"*32 + ".json")
        terminal.write_text(json.dumps(dict(request_id="d"*32, application="demo",
                                           state="failed", phase="terminal", revision="a"*40,
                                           declaration_sha256="f"*64)))
        terminal.chmod(0o600)
        from gway_remote import broker_history
        for rid in (generation.rid, "d"*32):
            case.assertFalse(broker_history.operate(owner.state, owner.jobs, rid)["eligible"])
        originals = {p: p.read_bytes() for p in (generation.path, terminal)}
        original = case.prepare
        spec = channel.spec
        home = generation.root
        observed = []

        def prepare(mode):
            plan = original(mode)
            owner.plan, owner.review = plan, case.f.review
            spec.update(node=owner.review["box_id"], selection=owner.review["selection_sha256"],
                        policy=owner.review["policy_sha256"])
            writers = spec["writers"]
            case.operator = home / ".local/state/gway-remote"
            case.lock = case.operator / "deploy.lock"
            case.pending = case.operator / "publication.pending"
            spec["writers"] = [writers[0], *writers[-2:]] + [
                dict(writers[1], operation="mutate:" + name, resource=name, kind="mutate")
                for group in plan["groups"].values() for name in group["members"]]
            channel.manifest = fixture_inventory(home, case, spec, fault)
            return plan

        def verify():
            observed.append(True)
            return r.inventory(channel.manifest)

        @contextmanager
        def boundary():
            # Box already holds this exact flock. Identify the fixture descriptor
            # without changing the production Box API or reopening it for scope.
            fds = [int(p.name) for p in Path("/proc/self/fd").iterdir()
                   if p.exists() and p.samefile(case.lock)]
            case.assertEqual(len(fds), 1)
            with channel.session(verify, 20) as (message, exchange):
                with r.held_observation(message, owner.jobs, exchange, operator_fd=fds[0]) as check:
                    check()
                    yield SimpleNamespace(recheck=check)
            case.assertEqual(identity(case.lock), (os.fstat(fds[0]).st_dev, os.fstat(fds[0]).st_ino))

        def blocked():
            with case.assertRaises(BlockingIOError):
                broker._provider_lock(owner.state)
            with owner.schema.open() as other, case.assertRaises(BlockingIOError):
                fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)

        def private(path, **kwargs):
            case.assertEqual(path.parent, home)
            return path.read_bytes()

        case.prepare, case.boundary, case.blocked = prepare, boundary, blocked
        with patch.object(r.os, "uname", return_value=SimpleNamespace(nodename="gway-001")), \
                patch.object(r, "protected", side_effect=private):
            if fault:
                case.prepare(mode)
                with owner.schema.open() as fd:
                    if fault == "busy":
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    with case.assertRaises(BlockingIOError if fault == "busy" else ValueError):
                        case.dispatch(mode)
                case.assertNotIn("base-build", case.f.events)
                case.assertNotIn("write", case.f.events)
                case.assertEqual(bool(observed), fault == "pending")
            else:
                case.success(mode)
                case.assertGreater(len(observed), 3)
        channel.free()
        for path, raw in originals.items():
            case.assertEqual(path.read_bytes(), raw)
        with case.assertRaises(PermissionError):
            broker.worker("demo", generation.rid, **generation.opts)
        print(mode, fault or "verified", "with private exchange and unchanged historical outcomes")
    finally:
        channel.doCleanups()
        generation.doCleanups()
        owner.doCleanups()
        case.doCleanups()


if __name__ == "__main__":
    for mode in ("manual", "scheduled"):
        for fault in ("pending", "busy", None):
            run(mode, fault)
