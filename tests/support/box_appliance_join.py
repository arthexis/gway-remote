"""Hosted CI only. Actual Remote installer, pinned owner release and Ansible."""
from dataclasses import asdict
import json
import fcntl
import os
from pathlib import Path
import shutil
import sys
import time
import subprocess
from unittest.mock import patch

from gway_remote import __main__ as cli, best_effort as batch
from tests.support.legacy_box import box_rehearsal as r
from gway_remote.mcp_source_registry import SourceRegistration
from tests.core.test_box_capture_scope import identity
from tests.core.test_box_rehearsal import Rehearsal

PIN = "129063c8649d0c427bcd41d9d793ed73d6cb247e"


def main():
    if os.geteuid() == 0 or os.environ.get("GITHUB_ACTIONS") != "true":
        raise RuntimeError("disposable Actions runner required")
    owner = Rehearsal("test_success")
    try:
        owner.setUp()
        home = owner.case.state.parent
        registry = Path(subprocess.check_output(
            ["/usr/bin/sudo", "-n", "/usr/bin/mktemp", "-d", "/run/box-registry.XXXXXXXX"],
            text=True).strip())
        source = home / "source"
        tools = home / "tools"
        tools.mkdir(mode=0o700)
        directory = home / ".local/state/gway-remote"
        agent = home / ".local/share/gway-agent-ops"
        upstream = Path("rehearsal/gway-agent-ops").resolve()
        subprocess.run(["git", "clone", "-q", "--no-hardlinks", str(upstream), str(source)], check=True)

        def git(*args):
            return subprocess.check_output(["git", "-C", str(source), *args], text=True).strip()

        owner.assertEqual(git("rev-parse", "HEAD"), PIN)
        git("switch", "-qc", "offline-publisher")
        # Same approved bytes at a second local identity to exercise previous.
        git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
            "commit", "--allow-empty", "-qm", "Local prior release")
        prior = git("rev-parse", "HEAD")
        ansible = shutil.which("ansible-playbook")
        owner.assertTrue(ansible and Path(ansible).is_absolute())
        # Same redirection as the pinned project tests/ci_release_wrapper.py.
        adapter = tools / "sudo"
        adapter.write_text("""#!/bin/sh
set -eu
test "$1" = -n
test "$2" = ansible-playbook
shift 2
exec /usr/bin/sudo -n "$FIXTURE_ANSIBLE" "$@" -e "agentops_checkout_owner=$(id -un)" -e "agentops_owner_home=$HOME" -e "agentops_manifest_dir=$FIXTURE_REGISTRY" -e "agentops_test_inject_verify_failure=$FIXTURE_FAULT"
""")
        adapter.chmod(0o700)
        env = dict(HOME=str(home), PATH=str(tools) + ":" + os.environ["PATH"],
                   FIXTURE_REGISTRY=str(registry), FIXTURE_ANSIBLE=ansible,
                   FIXTURE_FAULT="false", GWAY_REMOTE_SOUND_DISABLE="1",
                   PYTHONDONTWRITEBYTECODE="1", GIT_CONFIG_COUNT="1",
                   GIT_CONFIG_KEY_0="url." + str(source) + ".insteadOf",
                   GIT_CONFIG_VALUE_0="https://github.com/arthexis/gway-agent-ops.git")
        def install(revision):
            with batch.component_publication(directory, "gway-agent-ops") as handle:
                batch._run_locked_attempt("gway-agent-ops", revision, cli.deploy_agent_ops, directory, handle)

        with patch.dict(os.environ, env):
            try:
                install(prior)
                install(PIN)
            except Exception:
                print(batch.read_log(directory, name="gway-agent-ops", lines=20), flush=True)
                raise
            marker = directory / ".publication-returned-gway-agent-ops"
            row = json.loads(marker.read_bytes())
            attempt = json.loads((directory / "attempt-gway-agent-ops.json").read_bytes())["gway-agent-ops"]
            owner.assertEqual(row["revision"], PIN)
            owner.assertEqual(attempt["status"], "installed")
            journal = directory / ".publication-effects-gway-agent-ops"
            prefix = row["nonce"] + "."
            owner.assertEqual((journal / (prefix + "operation")).read_bytes(), marker.read_bytes())
            for kind in ("intent", "settled"):
                proof = json.loads((journal / (prefix + kind)).read_bytes())
                owner.assertEqual(proof["kind"], kind)
                owner.assertEqual(proof["entries"][0][1], "direct_install")
            caller = "appliance:agentops"
            publisher = "publisher:agentops"
            pin = r.digest([row, attempt])
            spec = owner.spec
            lock = agent / ".deploy.lock"
            spec["writers"].extend([dict(spec["writers"][-1], operation=caller),
                dict(operation=publisher, resource="@base", kind="publish",
                     lock=str(lock), identity=identity(lock))])
            git("remote", "set-url", "origin", "https://github.com/arthexis/gway-agent-ops.git")
            workspace = [str(home / ".local/bin/agent"), "workspace-run", "--actor", "remote",
                         "--cwd", str(source), "arthexis/gway-agent-ops", "--", "/usr/bin/true"]
            subprocess.run(workspace, check=True, timeout=10)
            # Exercise the actual timer command, offline and with no reports.
            # No substitute receipt, manager status or Box authorization.
            dispatch = agent / "dispatch"
            (dispatch / "outbox").mkdir(mode=0o700, exist_ok=True)
            report = [workspace[0], "report", "--json"]
            subprocess.run(report, check=True, timeout=5, capture_output=True)
            delivered = dispatch / "delivered"
            delivered.rename(dispatch / "first-empty-delivery-directory")
            with (dispatch / "report.lock").open("rb") as gate_file:
                fcntl.flock(gate_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
                subprocess.run(report, check=True, timeout=5, capture_output=True)
                owner.assertFalse(delivered.exists())
            subprocess.run(report, check=True, timeout=5, capture_output=True)
            owner.assertTrue(delivered.is_dir())
            print("Installed agent report deferred under its native gate and resumed")
            gate = agent / "dispatch/requests/submission.lock"
            spec["writers"].append(dict(operation="workspace", resource="@base", kind="mutate",
                                        lock=str(gate), identity=identity(gate)))
            declared = [dict(method="owner-release-v1", operations=[publisher], external="workspace"),
                        dict(method="appliance-publication-v1", operations=[caller], receipt_sha256=pin)]
            spec["appliance"] = r.appliance_pins(dict(spec, effects=declared))
            with owner.assertRaises(ValueError):
                r.effects(dict(spec, effects=declared, system_units=[]))
            spec["native"] = [publisher]
            owner.spec["sequences"] = {}
            for component, directory_root in [("agentops", agent)]:
                sequence_path = directory_root / ".release-events-v1"
                raw_sequence = sequence_path.read_bytes()
                owner.spec["sequences"]["publisher:" + component] = dict(
                    identity=list(identity(sequence_path)), events=len(raw_sequence.splitlines()),
                    generation=json.loads(raw_sequence.splitlines()[0])["generation"], tip=r.sha(raw_sequence))
            manifest = registry / "agentops.json"
            active = json.loads(manifest.read_bytes())
            owner.assertEqual(active["revision"], PIN)
            # Call the unmodified root verifier with real protected paths.
            # Independently pin the expected indexes from the requested target,
            # begin identity and current manifest. No synthetic indexes.
            subprocess.run(["/usr/bin/sudo", "-n", "/usr/bin/python3", "-IBS", "-c", """
import runpy, sys, os, json
from pathlib import Path
r = runpy.run_path(sys.argv[1])
registry = Path(sys.argv[2])
uid = int(sys.argv[3])
canon = lambda obj: json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()
sha = r["sha"]
op = sha((registry / ".agentops-publication-returned").read_bytes())
generation = sha(canon(["agentops-manifest-v1", op]))
raw = (registry / "agentops.json").read_bytes()
assert json.loads(raw)["revision"] == sys.argv[4]
binding = sha(canon(["agentops.json", op, sha(raw), "verified-readback"]))
pins = dict(generation=generation)
for kind in ("intent", "settled"):
    pins[kind] = sha(canon(dict(generation=generation, kind=kind, entries=[[1,"ansible",op,binding]])))
r["ansible_pair"](registry, uid, pins)
for invalid in (dict(pins, settled="0"*64), dict(pins, intent="1"*64)):
    try:
        r["ansible_pair"](registry, uid, invalid)
    except ValueError:
        continue
    raise AssertionError("unverified publication")
print("Verified actual privileged publication indexes and refused wrong pins")
""", str(Path(r.__file__).resolve()), str(registry), str(os.getuid()), PIN], check=True, timeout=10)

            owner.case.sources.append(SourceRegistration("agentops", PIN, active["executable"],
                                                       tuple(active["argv"]), "owner", True))
            spec["registry"] = r.digest([asdict(s) for s in sorted(
                owner.case.sources, key=lambda item: item.source_id)])

            def read(path, **options):
                owner.assertIn(path, (manifest, registry / ".agentops-publication-returned"))
                owner.assertEqual(path.lstat().st_uid, 0)
                owner.assertEqual(path.resolve(strict=True), path)
                return subprocess.check_output(["/usr/bin/sudo", "-n", "/usr/bin/cat", str(path)])

            def verify():
                with owner.assertRaises(RuntimeError), batch.component_publication(directory, "gway-agent-ops"):
                    owner.fail("publication not excluded")
                attempt = subprocess.run(workspace, timeout=5, capture_output=True)
                owner.assertEqual(attempt.returncode, 1)
                owner.assertIn(b"workspace writer unavailable", attempt.stderr)
                return spec["writers"]

            # Substitute only the registry location and access to the root file.
            with patch.object(r, "REGISTRY", registry), patch.object(r, "protected", side_effect=read):
                # Real installed CLI. A new-session writer without the lock FD
                # must still exclude capture after the foreground command exits.
                descendant = """
import pathlib, time
root = pathlib.Path.home()
(root / "ready").touch()
limit = time.monotonic() + 4
while not (root / "release").exists():
    if time.monotonic() > limit:
        raise SystemExit(9)
    time.sleep(.01)
(root / "finished").touch()
"""
                launch = ("import subprocess, sys; subprocess.Popen([sys.executable, '-c', "
                          "sys.argv[1]], start_new_session=True, close_fds=True)")
                command = workspace[:-1] + [sys.executable, "-c", launch, descendant]
                with subprocess.Popen(command) as writer:
                    try:
                        limit = time.monotonic() + 5
                        while not (home / "ready").exists():
                            owner.assertLess(time.monotonic(), limit)
                            time.sleep(.01)
                        time.sleep(.15)
                        owner.assertIsNone(writer.poll())
                        with owner.assertRaisesRegex(ValueError, "workspace-effect-pending"):
                            owner.pair(verify, 20)
                        owner.free()
                    finally:
                        (home / "release").touch()
                    owner.assertEqual(writer.wait(timeout=6), 0)
                owner.assertTrue((home / "finished").exists())
                print("Installed workspace-run blocked capture through detached descendant write")
                owner.pair(verify, 20)
                owner.free()
                subprocess.run(workspace, check=True, timeout=10)
                # Real rollback after a forced Ansible read-back failure.
                os.environ["FIXTURE_FAULT"] = "true"
                with owner.assertRaises(subprocess.CalledProcessError):
                    install(prior)
                owner.assertEqual(json.loads(manifest.read_bytes())["revision"], PIN)
                owner.assertEqual(json.loads(marker.read_bytes()), row)
                pending, = directory.glob(".publication-pending-gway-agent-ops-*")
                failed = json.loads(pending.read_bytes())["nonce"]
                owner.assertTrue((journal / (failed + ".intent")).is_file())
                owner.assertFalse((journal / (failed + ".settled")).exists())
                with owner.assertRaises(ValueError):
                    owner.pair(verify, 20)
                owner.free()
        print("Remote installer, AgentOps activation, privileged return, contention and rollback passed")
    finally:
        owner.doCleanups()


if __name__ == "__main__":
    main()
