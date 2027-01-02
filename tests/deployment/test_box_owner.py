"""No live service, policy, privilege, GitHub connection or device access."""
from tests.support.integration_mode import ci_integration
from contextlib import redirect_stdout
import importlib.util
import io
import json
import hashlib
import os
import stat
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]


def load(name):
    spec = importlib.util.spec_from_file_location("fixture", ROOT / "scripts" / name)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


owner = load("box-owner.py")


class OwnerTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.root = root
        for name, value in dict(STATE=root, AUTHORITY=root/"grant", DEST=root/"unit").items():
            obj = patch.object(owner, name, value)
            obj.start()
            self.addCleanup(obj.stop)
        trust = patch.object(owner, "protected")
        trust.start()
        self.addCleanup(trust.stop)

    def test_audit_reader_requires_an_exclusive_existing_group(self):
        account = SimpleNamespace(pw_name="arthe", pw_uid=812, pw_gid=813)
        group = SimpleNamespace(gr_gid=813, gr_mem=[])
        with patch.object(owner.pwd, "getpwnam", return_value=account), \
             patch.object(owner.pwd, "getpwall", return_value=[account]), \
             patch.object(owner.grp, "getgrgid", return_value=group):
            self.assertEqual(owner.audit_reader_group(), 813)
            group.gr_mem = ["unexpected-reader"]
            with self.assertRaises(ValueError):
                owner.audit_reader_group()
            group.gr_mem = []
            with patch.object(owner.pwd, "getpwall", return_value=[
                    account, SimpleNamespace(pw_name="other", pw_gid=813)]):
                with self.assertRaises(ValueError):
                    owner.audit_reader_group()

    def test_audit_report_permissions_and_no_symlink_follow(self):
        path = self.root / "audit"
        data = b"private plan metadata"
        owner.publish(path, data, 0o640, reader_gid=os.getgid())
        info = path.lstat()
        self.assertEqual((info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode), info.st_nlink),
                         (os.geteuid(), os.getgid(), 0o640, 1))
        self.assertEqual(hashlib.sha256(path.read_bytes()).digest(), hashlib.sha256(data).digest())
        other = self.root / "other"
        other.symlink_to(path)
        with self.assertRaises(FileExistsError):
            owner.publish(other, b"modified", 0o640, reader_gid=os.getgid())
        self.assertEqual(path.read_bytes(), data)
        (self.root / "new.owner-pending").symlink_to(path)
        with self.assertRaises(FileExistsError):
            owner.publish(self.root / "new", b"modified", 0o640, reader_gid=os.getgid())
        self.assertEqual(path.read_bytes(), data)

    def test_retired_inputs_never_reach_runtime(self):
        self.assertFalse((ROOT/".github/workflows/gway-box-owner.yml").exists())
        with patch.object(owner, "module") as loader:
            for action in ("42", "--prepare-local", "--accept-approved", "--enroll-local",
                           "provision-unit", "delegated-once", "--start-once --other"):
                with self.subTest(action=action), self.assertRaises(ValueError):
                    owner.accept(action)
            loader.assert_not_called()

    def test_admin_entrypoint_pins_release(self):
        from contextlib import nullcontext
        revision = "a"*40
        gate = Mock()
        gate.api.return_value = {"commit":{"sha":revision}}
        box = self.box()
        with patch.object(owner, "__file__", "/opt/gway-box-owner/"+revision+"/box-owner.py"), \
                patch.object(owner, "sys", flags=Mock(isolated=1), dont_write_bytecode=True), \
                patch.object(owner.os, "getresuid", return_value=(0,0,0)) as uid, \
                patch.object(owner.socket, "gethostname", return_value="gway-001"), \
                patch.object(owner, "stable_runtime", return_value=nullcontext()), \
                patch.object(owner, "runtime") as validate, patch.object(owner, "enabled"), \
                patch.object(owner, "module", side_effect=[gate,box,gate]), \
                patch.object(owner, "archive_once", return_value="checked") as action:
            self.assertEqual(owner.accept("--archive-check"), "checked")
            gate.verify_release.assert_called_once_with(owner.BOX,209)
            validate.assert_called_once_with(gate)
            action.assert_called_once_with(box,revision,"--archive-check")
            gate.api.return_value = {"commit":{"sha":"b"*40}}
            with self.assertRaises(ValueError):
                owner.accept("--start-once")
            uid.return_value = (1000,1000,1000)
            with self.assertRaises(ValueError):
                owner.accept("--start-once")
            action.assert_called_once()

    def test_dropin_denied(self):
        owner.DEST.write_bytes(owner.UNIT_BYTES)
        state = ("LoadState=loaded\nFragmentPath=" + str(owner.DEST) +
                 "\nDropInPaths=/other\nUnitFileState=static\nJob=0\nNeedDaemonReload=no\nActiveState=inactive")
        with patch.object(owner, "ctl", return_value=Mock(stdout=state)), self.assertRaises(ValueError):
            owner.unit_state()

    def box(self):
        box = Mock(AUTHORIZATION=owner.AUTHORITY, PILOT_STATE=self.root/"native", PILOT="test")
        box.selected.supervisor.canonical_json.side_effect = lambda v: json.dumps(v).encode()
        box._read.side_effect = lambda path, **kw: path.read_bytes()
        box._parse.side_effect = json.loads
        return box

    def test_authenticated_archive_submit_once(self):
        box = self.box()
        box.DISPATCH = self.root/"dispatch"
        box.OWNER_PROPOSAL = self.root/"proposal"
        box.POLICY = self.root/"policy"
        box.archive_grant.side_effect = lambda request: dict(request_id=request, single_use="test",
            schema_version=2, modes=["manual"], valid_from=1, valid_until=4102444800)
        with patch.object(owner, "unit_state", return_value="inactive"), \
                patch.object(owner, "enabled") as enabled, patch.object(owner, "ctl") as ctl, \
                patch.multiple(owner, REVIEW=self.root/"review", CANDIDATE=self.root/"candidate",
                               DELEGATION=self.root/"delegation"):
            def submit(op):
                return owner.archive_once(box, "a"*40, op)
            self.assertIn("activation=false", submit("--archive-check"))
            ctl.assert_not_called()
            self.assertFalse(owner.AUTHORITY.exists())
            with self.assertRaises(ValueError):
                submit("--start-once /dev/other")
            enabled.side_effect = PermissionError()
            with self.assertRaises(PermissionError):
                submit("--start-once")
            enabled.side_effect = None
            ctl.side_effect = TimeoutError()
            with self.assertRaises(TimeoutError):
                submit("--start-once")
            claim = json.loads((self.root/"owner-001-start.json").read_bytes())
            self.assertEqual(json.loads(owner.AUTHORITY.read_bytes())["request_id"], claim["request_id"])
            with self.assertRaises(ValueError):
                submit("--start-once")
            ctl.assert_called_once_with("--no-block", "start", owner.UNIT)

    def test_no_private_error_output(self):
        out = io.StringIO()
        with redirect_stdout(out), patch.object(owner, "accept", side_effect=ValueError("private")):
            self.assertEqual(owner.main(["42"]), 1)
        self.assertEqual(out.getvalue().strip(), "owner-operation-not-confirmed")

class ReceiverInstallTests(TestCase):
    def test_versioned_reinstall_scope_and_revocation(self):
        import os
        import shutil
        gate = load("deploy-gway-box-timer.py")
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            base = root / "gway-box-owner"
            release = (owner.BOX, 209)
            def plan(rev="a"*40, node="gway-001", box=release):
                return gate.receiver_plan(node, box, rev, ROOT / "scripts",
                                          root=root, uid=os.getuid(), gid=os.getgid())
            for args in (dict(node="gway-004"), dict(rev="../bad"), dict(box=(owner.BOX, 173))):
                with self.assertRaises(PermissionError):
                    plan(**args)
            dest, expected = plan()
            dest.mkdir(parents=True)
            for name in expected:
                shutil.copyfile(ROOT / "scripts" / name, dest / name)
                (dest / name).chmod(0o644)
            self.assertEqual(plan(), (dest, expected))
            self.assertNotEqual(plan("b"*40)[0], dest)
            self.assertEqual(set(expected), {"box-owner.py", "deploy-gway-box-timer.py"})
            owner.enabled(base)
            (base / "disabled").touch()
            for check in (plan, lambda: owner.enabled(base)):
                with self.assertRaises(PermissionError):
                    check()
            (base / "disabled").unlink()
            target = dest / "box-owner.py"
            target.write_text("wrong")
            with self.assertRaises(ValueError):
                plan()
            target.unlink()
            target.symlink_to(ROOT / "scripts" / "box-owner.py")
            with self.assertRaises(ValueError):
                plan()

    def test_install_only(self):
        play = (ROOT / "scripts/install-box-receiver.yml").read_text()
        self.assertEqual(play.count("ansible.builtin."), 14)
        self.assertEqual(play.count("ansible.builtin.assert:"), 3)
        self.assertEqual(play.count("ansible.builtin.debug:"), 1)
        self.assertIn("BOX_OWNER_PROPOSAL {{ (owner_proposal.stdout | from_json).status }}", play)
        self.assertNotIn("var: owner_proposal", play)
        for part in ("ansible.builtin.assert:", "ansible.builtin.file:",
                     "ansible.builtin.copy:", "force: false", "mode: '0644'"):
            self.assertIn(part, play)
        for part in ("sudo", "shell", "systemctl", "/dev/", "grant", "start-once", "/etc/"):
            self.assertNotIn(part, play)

    @ci_integration
    def test_local_play(self):
        import hashlib
        import os
        import re
        import shutil
        import subprocess
        if not shutil.which("ansible-playbook"):
            self.skipTest("run in Ansible Core CI")
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            play = root / "install.yml"
            source = (ROOT / "scripts/install-box-receiver.yml").read_text()
            self.assertEqual(source.count("/opt/gway-box-owner"), 3)
            package = b"synthetic .deb fixture"
            (root / "gway-box-sqlite-3-55-0_3.55.0-1_arm64.deb").write_bytes(package)
            dpkg = root / "verify-staged-package"
            dpkg.write_text("#!/usr/bin/python3\nimport pathlib, sys\n"
                            f"assert pathlib.Path(sys.argv[2]).read_bytes() == {package!r}\n")
            dpkg.chmod(0o755)
            opt = root / "opt"
            runtime = opt / "gway-box-sqlite/3.55.0/bin"
            runtime.mkdir(parents=True)
            engine = runtime / "python"
            engine.write_text("#!/bin/sh\nprintf 'fixture-source-id\\n0\\n'\n")
            engine.chmod(0o755)
            local_source = source.replace("/opt/gway-box-owner", str(root / "receiver"))
            local_source = local_source.replace("/opt/gway-box-sqlite", str(opt / "gway-box-sqlite"))
            local_source = local_source.replace("- /opt\n", f"- {opt}\n")
            local_source = local_source.replace("path: /run\n", f"path: {root}\n")
            local_source = local_source.replace("/usr/bin/dpkg", str(dpkg))
            local_source = local_source.replace("stat.uid != 0", f"stat.uid != {os.getuid()}")
            local_source = local_source.replace("stat.uid == 0", f"stat.uid == {os.getuid()}")
            play.write_text(re.sub(r"(?m)^ +(?:owner|group): root\n", "", local_source))
            files = load("deploy-gway-box-timer.py").RECEIVER_FILES
            for name in files:
                shutil.copyfile(ROOT / "scripts" / name, root / name)

            # Never call the production system manager from a play fixture.
            (root / "retire-box-proposal.py").write_text(
                "import sys, pathlib\n"
                "assert (pathlib.Path(__file__).parent/'receiver'/sys.argv[1]/'box-owner.py').is_file()\n"
                "print('unchanged')\n")
            first = root / "box.yml"

            def run(revision, status="unchanged", admitted=False):
                result = json.dumps(dict(status=status, admitted=admitted,
                                         activation_authorized=False, dispatch_created=False))
                first.write_text(json.dumps([dict(hosts="localhost", connection="local",
                    gather_facts=False, tasks=[{"ansible.builtin.command":
                        {"argv": ["/usr/bin/printf", "%s", result]}, "register": "owner_proposal"}])]))
                args = dict(box_timer_install=True, box_profile_tools=True,
                            box_receiver_revision=revision,
                            box_sqlite_package_sha256=hashlib.sha256(package).hexdigest(),
                            box_sqlite_source_id="fixture-source-id")
                return subprocess.run(["ansible-playbook", "-i", "localhost,", str(first), str(play),
                                       "--extra-vars", json.dumps(args)], cwd=root,
                                      stdout=subprocess.PIPE, text=True, timeout=90)
            self.assertNotEqual(run("../bad").returncode, 0)
            self.assertNotEqual(run("a"*40, "owner-review-drift").returncode, 0)
            self.assertNotEqual(run("a"*40, admitted=True).returncode, 0)
            self.assertFalse((root / "receiver").exists())
            for revision in ("a"*40, "a"*40, "b"*40):
                result = run(revision)
                self.assertEqual(result.returncode, 0, result.stdout)
                self.assertIn("BOX_OWNER_PROPOSAL unchanged", result.stdout)
                dest = root / "receiver" / revision
                self.assertEqual(set(p.name for p in dest.iterdir()), set(files))
                for name in files:
                    self.assertEqual((dest / name).read_bytes(), (root / name).read_bytes())
                    self.assertEqual((dest / name).stat().st_mode & 0o777, 0o644)


class RetirementTests(TestCase):
    def setUp(self):
        m = self.m = load("retire-box-proposal.py")
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = root = Path(tmp.name).resolve()
        self.source = ROOT / "scripts"
        self.rev = "d"*40
        self.base = base = root/"opt/gway-box-owner"
        current = base/self.rev
        current.mkdir(parents=True)
        for name in ("box-owner.py", "deploy-gway-box-timer.py"):
            (current/name).write_bytes((self.source/name).read_bytes())
        self.old = base/("e"*40)/"box-owner.py"
        self.old.parent.mkdir()
        self.old.write_bytes(b"legacy")
        m.RETIRED = {m.blob(b"legacy")}
        self.unit = root/"etc/systemd/system"/m.UNIT
        self.unit.parent.mkdir(parents=True)
        self.unit.write_bytes(m.FRAGMENT)
        self.adapter = root/"opt/gway-box-owner-review"/m.REV/"proposal.py"
        self.adapter.parent.mkdir(parents=True)
        self.adapter.write_bytes(b"adapter")
        self.marker = root/"etc/gway-box/owner-proposal-approval.json"
        self.marker.parent.mkdir()
        self.marker.write_text(json.dumps(dict(node="gway-001", revision=m.REV,
            operation="stage-001-owner-proposal-v1",
            adapter_sha256=m.hashlib.sha256(b"adapter").hexdigest())))
        self.loaded = True
        self.busy = False
        self.reloads = 0
        m.ctl = self.control

    def control(self, action, *args):
        if action == "daemon-reload":
            self.reloads += 1
            self.loaded = self.unit.exists()
            return ""
        self.assertEqual(action, "show")
        unit = args[-1]
        loaded = unit != self.m.UNIT or self.loaded
        return ("ActiveState=inactive\nDropInPaths=\nRequiredBy=\nWantedBy=\nTriggeredBy=\n"
                "UnitFileState=static\nJob=" + ("17" if self.busy else "") + "\n" +
                ("LoadState=loaded\nFragmentPath=/etc/systemd/system/" + unit
                 if loaded else "LoadState=not-found\nFragmentPath="))

    def migrate(self):
        return self.m.retire(self.root, self.rev, self.source)

    def test_reinstall_and_rollback_bytes(self):
        files = {p:p.read_bytes() for p in (self.unit, self.adapter, self.old)}
        marker = self.marker.read_bytes()
        self.assertTrue(self.migrate())
        self.assertFalse(self.migrate())
        self.assertEqual(self.reloads, 1)
        self.assertEqual(self.marker.read_bytes(), marker)
        for path, original in files.items():
            self.assertFalse(path.exists())
            self.assertEqual((path.parent/".retired"/(path.name+".saved")).read_bytes(), original)
        self.assertTrue((self.base/self.rev/"box-owner.py").exists())

    def test_interrupted_before_reload(self):
        self.m.save(self.root, self.unit)
        self.assertTrue(self.migrate())
        self.assertFalse(self.loaded)
        self.assertFalse(self.migrate())

    def test_conflict_or_busy_changes_nothing(self):
        self.busy = True
        with self.assertRaises(ValueError):
            self.migrate()
        self.busy = False
        self.unit.write_bytes(b"local override")
        with self.assertRaises(ValueError):
            self.migrate()
        self.unit.write_bytes(self.m.FRAGMENT)
        self.old.unlink()
        self.old.symlink_to(self.marker)
        with self.assertRaises(ValueError):
            self.migrate()
        self.assertTrue(self.unit.exists())
        self.assertTrue(self.adapter.exists())
        self.assertEqual(self.reloads, 0)



class CustodyPreflightTests(TestCase):
    def test_custody_only_passes_through_read_only_provider(self):
        from contextlib import nullcontext
        box = Mock()
        box.PILOT_STATE = Path("/fixture")
        box._archive_inputs.return_value = ({}, b"policy", {}, {}, {})
        box._archive_pins.return_value = dict(operational_policy_sha256="policy",
            selection_sha256="selection", erase_enrollment_sha256="media")
        box._archive_layout.return_value = (
            {"plan":{"base_capture":{"native_sqlite":[]}}, "custody":{"target_projection":{}}},
            [], {"codex_homes":["/srv/session"]})
        provider, power, held = Mock(), Mock(), Mock()
        custody = Mock(return_value=nullcontext(held))
        provider.return_value = {"hold_custody": custody}
        box._archive_components.return_value = provider, power
        box.coordinator.system.hold_debian_packages.return_value = nullcontext({})
        box.coordinator._initial_budget.return_value = dict(initial_budget_verified=True,
            resource_pressure_clear=True, private_staging_storage_verified=True)
        box.coordinator.assembly.base_capture.verify_source_closure.return_value = True
        box.coordinator.assembly.base_capture.prepare_archive_source.return_value = (({}, {"bytes": 16, "entries": 4}, {
            "socket": 4, "fifo": 1, "runtime-fifo": 5, "codex-links": 1}), set())
        box.archive_base_spec.return_value = {"native_sqlite":["/db.sqlite"]}
        box.systemd.verify_legacy_inactive.return_value = True
        box._parse.return_value = {}
        box._read.return_value = b"policy"
        with patch.object(owner, "unit_state", return_value="inactive"), \
             patch.object(owner, "protected"), patch.object(owner.os.path, "lexists", return_value=False), \
             patch.object(owner, "publish") as publish, patch.object(owner, "ctl") as ctl:
            self.assertEqual(owner.archive_custody_check(box, Path("/fixture")),
                             "archive-custody-verified read_only=true activation=false sockets=4 fifos=1 runtime_fifos=5"
                             " codex_runtime_roots_excluded=1 codex_links_with_omitted_targets=1 selected_sqlite=1 discovered_sqlite=0 retained_root_bytes=16")
        box.archive_base_spec.assert_called_once_with({}, exclusions=[], codex_homes=["/srv/session"],
                                                     max_bytes=2**30+16, max_inodes=65536+4)
        self.assertEqual(provider.call_args.args[0]["custody"]["target_projection"]["root"],
                         {"bytes": 16, "entries": 4})
        box.coordinator.assembly.base_capture.prepare_archive_source.assert_called_once()
        custody.assert_called_once()
        held.recheck.assert_called_once()
        custody.reset_mock()
        provider.reset_mock()
        with patch.object(owner, "unit_state", return_value="inactive"), \
             patch.object(owner, "audit_reader_group", return_value=813), \
             patch.object(owner, "publish_source_audit", return_value="report") as report:
            self.assertEqual(owner.archive_custody_check(box, Path("/fixture"), source_only=True), "report")
        report.assert_called_once()
        self.assertEqual(report.call_args.kwargs, {"reader_gid": 813})
        provider.assert_not_called()
        custody.assert_not_called()
        box.archive_grant.assert_not_called()
        box._archive_transfer.assert_not_called()
        publish.assert_not_called()
        ctl.assert_not_called()



class TerminalArchiveTests(TestCase):
    def test_only_matching_terminal_attempt_is_moved(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            grant = root / "authority.json"
            claim = root / "claim.json"
            state = root / "pilot"
            state.mkdir()
            terminal = state / "terminal.json"
            consumed = state / "consumed.json"
            request = "a"*32
            grant.write_text(json.dumps(dict(request_id=request, schema_version=2, modes=["manual"], single_use="pilot",
                                                   valid_from=1, valid_until=100)))
            claim.write_text(json.dumps(dict(request_id=request)))
            good = dict(request_id=request, status="incomplete", restore_verified=False)
            terminal.write_text(json.dumps(good))
            box = Mock(PILOT="pilot", PILOT_STATE=state)
            box._parse.side_effect = json.loads
            box._read.side_effect = lambda path, **kwargs: path.read_bytes()
            with patch.object(owner, "STATE", root), patch.object(owner, "AUTHORITY", grant), \
                 patch.object(owner, "protected"), patch.object(owner, "unit_state", return_value="inactive"):
                consumed.touch()
                with self.assertRaises(ValueError):
                    owner.archive_previous(box, claim)
                consumed.write_text(json.dumps(dict(request_id=request, operation="pilot", started=5)))
                with self.assertRaises(ValueError):
                    owner.archive_previous(box, claim, "b"*32)
                terminal.write_text(json.dumps(dict(good, request_id="b"*32)))
                with self.assertRaises(ValueError):
                    owner.archive_previous(box, claim, request)
                terminal.write_text(json.dumps(good))
                before = [path.read_bytes() for path in (grant, claim, terminal, consumed)]
                owner.archive_previous(box, claim, request)
                archive = root / "terminal-attempts" / request
                self.assertEqual([path.read_bytes() for path in
                                  (archive/grant.name, archive/claim.name, archive/state.name/terminal.name,
                                   archive/state.name/consumed.name)], before)
                self.assertFalse(any(path.exists() for path in (grant, claim, state)))
                owner.archive_previous(box, claim)



class ConsumedRetryEntryTests(TestCase):
    def test_requires_exact_incomplete_request(self):
        with patch.object(owner, "accept", return_value="accepted") as accept, redirect_stdout(io.StringIO()):
            request = "a"*32
            self.assertEqual(owner.main(["--start-once","--after-incomplete",request]), 0)
            accept.assert_called_once_with("--start-once", request)
            for invalid in (request+"a", request.upper(), "bad"):
                self.assertEqual(owner.main(["--start-once","--after-incomplete",invalid]), 1)
            self.assertEqual(owner.main(["--archive-custody-check","--after-incomplete",request]), 1)
            accept.assert_called_once()
