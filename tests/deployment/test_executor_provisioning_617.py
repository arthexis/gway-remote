"""Hermetic identity-contract tests for #617, without nodes or root writes."""
from tests.support.integration_mode import ci_integration
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch, Mock
import unittest
from tests.helpers.ansible_task_source import role_source

from gway_remote import wireguard_satellite as bootstrap


def account(name):
    mapping = {"alice": 1001, "bob": 1002, "gway-exec": 998, "gway-relay": 997}
    if name not in mapping:
        raise KeyError(name)
    return SimpleNamespace(pw_name=name, pw_uid=mapping[name], pw_dir="/home/" + name)


class ProvisioningIdentityTests(unittest.TestCase):
    def setUp(self):
        self.pwd = patch("pwd.getpwnam", side_effect=account)
        self.pwd.start()
        self.addCleanup(self.pwd.stop)

    def test_new_install_defaults_to_verified_nonroot_user(self):
        self.assertEqual(bootstrap.select_executor_user("alice"), "alice")
        self.assertEqual(bootstrap.select_executor_user("alice", "bob"), "bob")

    def test_existing_policy_and_legacy_ledger_never_migrate(self):
        self.assertEqual(bootstrap.select_executor_user("bob", existing="alice"), "alice")
        self.assertEqual(bootstrap.select_executor_user(None, existing="alice"), "alice")
        with self.assertRaises(PermissionError):
            bootstrap.select_executor_user("bob", "bob", existing="alice")
        self.assertEqual(bootstrap.select_executor_user("bob", legacy=True), "gway-exec")
        with self.assertRaises(PermissionError):
            bootstrap.select_executor_user("bob", "bob", legacy=True)

    def test_root_missing_malformed_unknown_and_ambiguous_users_fail(self):
        for installer in (None, "", "root", "gway-relay", "missing", "../alice", "ALICE"):
            with self.subTest(installer=installer), self.assertRaises(ValueError):
                bootstrap.select_executor_user(installer)
        for override in ("root", "gway-relay", "missing", "../bob", 123, False):
            with self.subTest(override=override), self.assertRaises(ValueError):
                bootstrap.select_executor_user("alice", override)
        with patch("pwd.getpwnam", return_value=SimpleNamespace(pw_name="alice", pw_uid=0)):
            with self.assertRaises(ValueError):
                bootstrap.select_executor_user("alice")

    def test_verified_sudo_origin_and_root_only_override(self):
        with patch("pwd.getpwuid", side_effect=lambda uid: account("alice") if uid == 1001 else account("bob")):
            self.assertEqual(bootstrap.sudo_install_user({"SUDO_USER": "alice", "SUDO_UID": "1001"}), "alice")
            with self.assertRaises(ValueError):
                bootstrap.sudo_install_user({"SUDO_USER": "alice", "SUDO_UID": "1002"})
        with self.assertRaises(ValueError):
            bootstrap.sudo_install_user({"SUDO_USER": "alice"})
        with self.assertRaises(ValueError):
            bootstrap.sudo_install_user({"SUDO_USER": "alice", "SUDO_UID": "root"})
        self.assertIsNone(bootstrap.sudo_install_user({}))
        self.assertEqual(bootstrap.select_executor_user(None, "bob"), "bob")

    def test_resolver_preserves_existing_and_legacy_before_installer(self):
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as d:
            root = Path(d)
            policy = root / "executor-identity.json"
            legacy = root / "legacy"
            relay = root / "relay"
            with patch.object(bootstrap, "read_executor_policy", return_value=None):
                self.assertEqual(bootstrap.resolve_executor_user("alice", policy=policy,
                                                                 legacy_state=legacy, legacy_relay=relay,
                                                                 legacy_sudo=root / "sudo", install_root=root,
                                                                 operator_state_parent=root), "alice")
                legacy.mkdir()
                self.assertEqual(bootstrap.resolve_executor_user("bob", policy=policy,
                                                                 legacy_state=legacy, legacy_relay=relay,
                                                                 legacy_sudo=root / "sudo", install_root=root,
                                                                 operator_state_parent=root), "gway-exec")
            with patch.object(bootstrap, "read_executor_policy", return_value="alice"):
                self.assertEqual(bootstrap.resolve_executor_user("bob", policy=policy,
                                                                 legacy_state=legacy, legacy_relay=relay,
                                                                 legacy_sudo=root / "sudo", install_root=root,
                                                                 operator_state_parent=root), "alice")

    def test_bootstrap_persists_identity_only_after_enrollment(self):
        events = []
        with (patch.object(bootstrap, "sudo_install_user", return_value="alice"),
              patch.object(bootstrap, "resolve_executor_user", side_effect=lambda *_: events.append("resolve") or "alice"),
              patch.object(bootstrap, "bootstrap", side_effect=lambda *_a, **_k: events.append("wire") or {"ok": True}),
              patch.object(bootstrap, "persist_executor_user", side_effect=lambda *_: events.append("persist")),
              patch.object(bootstrap, "legacy_executor_needed", return_value=True),
              patch.object(bootstrap, "prepare_dormant_executor", side_effect=lambda: events.append("prepare") or {"execution_enabled": False}),
              patch.object(bootstrap, "_key", return_value="x"),
              patch("sys.argv", ["client.py", "bootstrap", "--device", "gway-004", "--server-public-key", "x"]),
              patch("getpass.getpass", return_value="x" * 40),
              patch("builtins.print")):
            bootstrap.main()
        self.assertEqual(events, ["resolve", "wire", "persist", "prepare"])

    def test_clean_operator_bootstrap_binds_identity_without_dormant_account(self):
        events = []
        with (patch.object(bootstrap, "sudo_install_user", return_value="alice"),
              patch.object(bootstrap, "resolve_executor_user", side_effect=lambda *_: events.append("resolve") or "alice"),
              patch.object(bootstrap, "bootstrap", side_effect=lambda *_a, **_k: events.append("wire") or {"ok": True}),
              patch.object(bootstrap, "persist_executor_user", side_effect=lambda *_: events.append("persist")),
              patch.object(bootstrap, "legacy_executor_needed", return_value=False),
              patch.object(bootstrap, "prepare_dormant_executor") as prepare,
              patch.object(bootstrap, "_key", return_value="x"),
              patch("sys.argv", ["client.py", "bootstrap", "--device", "gway-004", "--server-public-key", "x"]),
              patch("getpass.getpass", return_value="x" * 40),
              patch("builtins.print") as output):
            bootstrap.main()
        self.assertEqual(events, ["resolve", "wire", "persist"])
        prepare.assert_not_called()
        result = json.loads(output.call_args.args[0])
        self.assertFalse(result["executor_prepared"])
        self.assertFalse(result["execution_enabled"])

    def test_ansible_uses_verified_account_primary_group_not_username(self):
        from pathlib import Path
        root = Path(__file__).resolve().parents[2]
        for path in ("node-exec-selected-prerequisites.yml", "node-mcp-deploy.yml"):
            source = (root / "ansible/roles/gway_remote/tasks" / path).read_text()
            self.assertIn('group: "{{ getent_passwd[gway_remote_exec_run_user][2] }}"', source)
            self.assertNotIn('group: "{{ gway_remote_exec_run_user }}"', source)

    def test_ansible_prepares_selected_user_manager_before_cutover(self):
        root = Path(__file__).resolve().parents[2]
        tasks = root / "ansible/roles/gway_remote/tasks"
        selection = (tasks / "node-exec-select.yml").read_text()
        self.assertIn("include_tasks: node-exec-selected-prerequisites.yml", selection)
        yml = role_source(tasks / "node-exec-selected-prerequisites.yml") + selection
        self.assertIn('loginctl, enable-linger, "{{ gway_remote_exec_run_user }}"', yml)
        self.assertIn('name: "user@{{ getent_passwd[gway_remote_exec_run_user][1] }}.service"', yml)
        self.assertIn("exec_selected_runtime.stat.mode in ['0700', '0750', '0770']", yml)
        self.assertIn("not (exec_selected_runtime.stat.islnk | default(false))", yml)
        self.assertIn("not (exec_selected_bus.stat.islnk | default(false))", yml)
        self.assertLess(yml.index("Enable linger for the selected non-root executor"),
                        yml.index("Install root-controlled selected executor identity"))
        self.assertLess(yml.index("Refuse unsafe or foreign-owned executor runtime"),
                        yml.index("Restrict existing WayVNC ACL without removing socket access"))
        self.assertIn('{{ gway_remote_exec_run_user }} ALL=(gway-exec)', yml)
        self.assertNotIn("gway_remote_exec_run_user == 'arthe'", yml)
        self.assertIn("(ansible_hostname | default('')) == 'gway-001'", yml)

    def test_wayvnc_acl_reconciliation_preserves_worker_security(self):
        root = Path(__file__).resolve().parents[2]
        yml = role_source(root / "ansible/roles/gway_remote/tasks/node-exec-selected-prerequisites.yml")
        launcher = (root / "ansible/roles/gway_remote/files/wayvnc-control.py").read_text()
        self.assertIn('u:vnc:rx', launcher)
        self.assertIn('u:vnc:rwx', launcher)
        self.assertIn("exec_runtime_reconciled.stat.mode in ['0700', '0750']", yml)
        self.assertEqual(0o750 & 0o022, 0)
        self.assertNotEqual(0o770 & 0o022, 0)

    def test_root_owned_policy_idempotence_and_symlink_fail_closed(self):
        import stat
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as temp:
            policy = Path(temp) / "identity.json"
            original_lstat = Path.lstat
            original_fstat = os.fstat

            def root_parent(path):
                info = original_lstat(path)
                if Path(path) == policy.parent:
                    return SimpleNamespace(st_mode=info.st_mode, st_uid=0)
                return info

            def root_file(fd):
                info = original_fstat(fd)
                return SimpleNamespace(st_mode=info.st_mode, st_uid=0)

            with (patch.object(bootstrap.os, "geteuid", return_value=0),
                  patch.object(Path, "lstat", autospec=True, side_effect=root_parent),
                  patch.object(bootstrap.os, "fstat", side_effect=root_file)):
                self.assertTrue(bootstrap.persist_executor_user("alice", policy=policy))
                self.assertEqual(json.loads(policy.read_text()), {"user": "alice"})
                self.assertFalse(bootstrap.persist_executor_user("alice", policy=policy))
                with self.assertRaises(PermissionError):
                    bootstrap.persist_executor_user("bob", policy=policy)
                self.assertEqual(bootstrap.read_executor_policy(policy), "alice")
                policy.unlink()
                policy.symlink_to(Path(temp) / "elsewhere")
                with self.assertRaises(OSError):
                    bootstrap.read_executor_policy(policy)

    def test_negative_scope_and_transport_not_modified_by_selector(self):
        from pathlib import Path
        root = Path(__file__).resolve().parents[2]
        role = role_source(root / "ansible/roles/gway_remote/tasks/main.yml")
        stage = (root / "gway_remote/bootstrap_script.py").read_text()
        self.assertIn("scripts/resolve-executor-user.py", role)
        self.assertIn('"$@"', stage)
        self.assertNotIn("node_exec_preview", (root / "scripts/resolve-executor-user.py").read_text())
        self.assertIn("gway_remote_resolved_executor_user", role)



class WayVNCDisplayTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        import runpy
        from unittest.mock import AsyncMock
        launcher = Path(__file__).resolve().parents[2] / "ansible/roles/gway_remote/files/wayvnc-control.py"
        self.ns = runpy.run_path(str(launcher))
        self.ns = self.ns["prepare_display_acl"].__globals__
        self.prepare = self.ns["prepare_display_acl"]
        import stat
        self.base = SimpleNamespace(st_uid=0, st_mode=stat.S_IFDIR | 0o755, st_dev=1, st_ino=10)
        self.runtime = SimpleNamespace(st_uid=1000, st_mode=stat.S_IFDIR | 0o750, st_dev=1, st_ino=11)
        self.socket = SimpleNamespace(st_uid=1000, st_mode=stat.S_IFSOCK | 0o700, st_dev=1, st_ino=12)
        self.fake_os = Mock(wraps=os)
        for name in ('O_PATH', 'O_NOFOLLOW', 'O_CLOEXEC', 'O_DIRECTORY'):
            setattr(self.fake_os, name, getattr(os, name))
        self.fake_os.open.side_effect = [10, 11, 12]
        self.fake_os.fstat.side_effect = lambda fd: {10: self.base, 11: self.runtime, 12: self.socket}[fd]
        self.fake_os.stat.side_effect = lambda name, **kw: self.runtime if name == "1000" else self.socket
        self.fake_os.close = Mock()
        self.ns["os"] = self.fake_os
        self.ns["pwd"] = Mock()
        self.proc = Mock()
        self.proc.wait = AsyncMock(return_value=0)
        self.spawn = AsyncMock(return_value=self.proc)
        self.ns["asyncio"] = SimpleNamespace(create_subprocess_exec=self.spawn)

    async def test_valid_display_uses_pinned_descriptors(self):
        await self.prepare("/run/user/1000/wayland-0")
        from unittest.mock import call
        self.assertEqual(self.spawn.await_args_list, [
            call("/usr/bin/setfacl", "-m", "u:vnc:rx", "--", "/proc/self/fd/11", pass_fds=(11,)),
            call("/usr/bin/setfacl", "-m", "u:vnc:rwx", "--", "/proc/self/fd/12", pass_fds=(12,)),
        ])
        self.assertEqual(self.fake_os.close.call_args_list, [call(12), call(11), call(10)])

    async def test_invalid_paths_never_open_or_modify(self):
        for path in ("/tmp/wayland-0", "/run/user/0/wayland-0",
                     "/run/user/1000/../wayland-0", "wayland-0",
                     "/run/user/1000/wayland-0/extra"):
            with self.subTest(path=path), self.assertRaises(RuntimeError):
                await self.prepare(path)
        self.fake_os.open.assert_not_called()
        self.spawn.assert_not_awaited()

    async def test_unknown_account_rejected(self):
        self.ns["pwd"].getpwuid.side_effect = KeyError(1000)
        with self.assertRaises(KeyError):
            await self.prepare("/run/user/1000/wayland-0")
        self.fake_os.open.assert_not_called()

    async def test_foreign_runtime_rejected(self):
        self.runtime.st_uid = 1001
        with self.assertRaises(RuntimeError):
            await self.prepare("/run/user/1000/wayland-0")
        self.spawn.assert_not_awaited()

    async def test_foreign_socket_rejected(self):
        self.socket.st_uid = 1001
        with self.assertRaises(RuntimeError):
            await self.prepare("/run/user/1000/wayland-0")
        self.spawn.assert_not_awaited()

    async def test_symlink_and_regular_file_rejected(self):
        import stat
        for mode in (stat.S_IFLNK, stat.S_IFREG):
            self.fake_os.open.side_effect = [10, 11, 12]
            self.socket.st_mode = mode | 0o700
            with self.subTest(mode=mode), self.assertRaises(RuntimeError):
                await self.prepare("/run/user/1000/wayland-0")
        self.spawn.assert_not_awaited()

    async def test_acl_failure_aborts_and_closes_descriptors(self):
        self.proc.wait.return_value = 1
        with self.assertRaises(RuntimeError):
            await self.prepare("/run/user/1000/wayland-0")
        self.assertEqual(self.spawn.await_count, 1)
        self.assertEqual(self.fake_os.close.call_count, 3)

    async def test_path_replacement_rejected(self):
        self.fake_os.stat.side_effect = [
            SimpleNamespace(st_dev=1, st_ino=99), self.runtime]
        with self.assertRaisesRegex(RuntimeError, "replaced"):
            await self.prepare("/run/user/1000/wayland-0")
        self.assertEqual(self.fake_os.close.call_count, 3)



    async def test_runtime_write_mask_after_acl_aborts_before_socket(self):
        import stat
        self.runtime.st_mode = stat.S_IFDIR | 0o770
        with self.assertRaisesRegex(RuntimeError, "Unsafe runtime ACL"):
            await self.prepare("/run/user/1000/wayland-0")
        self.assertEqual(self.spawn.await_count, 1)
        self.assertEqual(self.fake_os.close.call_count, 3)

    async def test_socket_acl_failure_closes_all_descriptors(self):
        self.proc.wait.side_effect = [0, 1]
        with self.assertRaisesRegex(RuntimeError, "ACL update failed"):
            await self.prepare("/run/user/1000/wayland-0")
        self.assertEqual(self.spawn.await_count, 2)
        self.assertEqual(self.fake_os.close.call_count, 3)


class WayVNCProvisioningTests(unittest.TestCase):
    def setUp(self):
        import yaml
        from jinja2 import Environment, StrictUndefined
        source = role_source(Path(__file__).resolve().parents[2] /
                  "ansible/roles/gway_remote/tasks/node-exec-selected-prerequisites.yml")
        self.tasks = {task["name"]: task for task in yaml.safe_load(source)}
        self.env = Environment(undefined=StrictUndefined)
        import base64
        import re
        self.env.filters["b64decode"] = lambda value: base64.b64decode(value).decode()
        self.env.tests["match"] = lambda value, pattern: re.match(pattern, value) is not None

    def enabled(self, name, **context):
        conditions = self.tasks[name]["when"]
        if isinstance(conditions, str):
            conditions = [conditions]
        return all(self.env.compile_expression(expr)(**context) for expr in conditions)

    def test_legacy_and_wayvnc_acl_paths_are_distinct(self):
        legacy = "Restore legacy runtime mode without a named WayVNC ACL"
        wayvnc = "Restrict existing WayVNC ACL without removing socket access"
        for mode, acl, expected in (
            ("0770", ["group::rwx"], (True, False)),
            ("0770", ["user:vnc:rwx"], (False, True)),
            ("0750", ["user:vnc:r-x"], (False, False)),
            ("0700", [], (False, False)),
        ):
            with self.subTest(mode=mode, acl=acl):
                ctx = dict(exec_selected_runtime={"stat": {"mode": mode}},
                           exec_runtime_acl={"stdout_lines": acl})
                self.assertEqual((self.enabled(legacy, **ctx),
                                  self.enabled(wayvnc, **ctx)), expected)
        self.assertEqual(self.tasks[legacy]["ansible.builtin.file"]["mode"], "0700")

    def test_activation_retry_does_not_depend_on_changed_files(self):
        import base64
        def encoded(value):
            return base64.b64encode(value.encode()).decode()
        task = self.tasks["Determine whether WayVNC activation is required"]
        expression = task["ansible.builtin.set_fact"]["exec_wayvnc_activation_required"].strip()[2:-2].strip()
        required = self.env.compile_expression(expression)
        ctx = dict(exec_wayvnc_pending={"stat": {"exists": False}},
                   exec_wayvnc_pid={"stdout": "123"},
                   exec_wayvnc_launcher={"changed": False},
                   exec_wayvnc_override={"changed": False},
                   exec_wayvnc_cmdline={"content": encoded("/usr/local/lib/gway-remote/wayvnc-control.py")},
                   exec_wayvnc_desired_generation="new",
                   exec_wayvnc_receipt={"content": encoded("old")})
        self.assertTrue(required(**ctx))
        ctx["exec_wayvnc_receipt"] = {"content": encoded("new")}
        self.assertFalse(required(**ctx))
        ctx["exec_wayvnc_pid"] = {"stdout": "0"}
        self.assertFalse(required(**ctx))
        ctx["exec_wayvnc_pending"] = {"stat": {"exists": True}}
        self.assertTrue(required(**ctx))

    def test_lifecycle_order_and_generation_inputs(self):
        names = list(self.tasks)
        ordered = ["Persist WayVNC activation intent before restart",
                   "Restart WayVNC controller or recover pending activation",
                   "Verify restarted WayVNC controller is active",
                   "Record successfully activated controller generation",
                   "Clear completed WayVNC activation intent",
                   "Refresh selected executor runtime after controller activation",
                   "Inspect named runtime ACL"]
        self.assertEqual(sorted(ordered, key=names.index), ordered)
        generation = self.tasks["Compute complete WayVNC controller generation"]["ansible.builtin.set_fact"]["exec_wayvnc_desired_generation"]
        for name in ("exec_wayvnc_checksum", "exec_wayvnc_vendor_checksum", "exec_wayvnc_override_checksum"):
            self.assertIn(name + ".stat.checksum", generation)

    def test_reload_reconciles_changes_and_stale_manager(self):
        for task, changed, probe, exists in (
            ("Reload systemd for managed WayVNC override", "exec_wayvnc_override", "exec_wayvnc_install_reload", True),
            ("Reload systemd after removing absent vendor integration", "exec_wayvnc_removed_override", "exec_wayvnc_removal_reload", False),
        ):
            for dirty, stale in ((False, False), (True, False), (False, True)):
                ctx = {"exec_wayvnc_controller": {"stat": {"exists": exists}},
                       changed: {"changed": dirty}, probe: {"stdout": "yes" if stale else "no"},
                       "exec_wayvnc_effective_start": {"stdout": "argv[]=/usr/bin/python3 /usr/local/lib/gway-remote/wayvnc-control.py ;"}}
                self.assertEqual(self.enabled(task, **ctx), dirty or stale)

    def test_interrupted_override_installation_requires_reload(self):
        ctx = dict(exec_wayvnc_controller={"stat": {"exists": True}},
                   exec_wayvnc_override={"changed": False},
                   exec_wayvnc_install_reload={"stdout": "no"},
                   exec_wayvnc_effective_start={"stdout": "argv[]=/usr/sbin/wayvnc-control.py ;"})
        self.assertTrue(self.enabled("Reload systemd for managed WayVNC override", **ctx))
        ctx["exec_wayvnc_effective_start"]["stdout"] = "argv[]=/usr/bin/python3 /usr/local/lib/gway-remote/wayvnc-control.py ;"
        self.assertFalse(self.enabled("Reload systemd for managed WayVNC override", **ctx))

    def test_restarted_process_identity_required_before_receipt(self):
        import base64
        names = list(self.tasks)
        verify = "Verify restarted WayVNC controller runs managed launcher"
        ordered = ["Verify restarted WayVNC controller is active",
                   "Inspect restarted WayVNC controller MainPID",
                   "Read restarted WayVNC controller command line",
                   verify,
                   "Record successfully activated controller generation",
                   "Clear completed WayVNC activation intent"]
        self.assertEqual(sorted(ordered, key=names.index), ordered)
        expression = self.tasks[verify]["ansible.builtin.assert"]["that"][0]
        predicate = self.env.compile_expression(expression)
        for argv, expected in (
            (["/usr/bin/python3", "/usr/local/lib/gway-remote/wayvnc-control.py"], True),
            (["/usr/bin/python3", "/usr/sbin/wayvnc-control.py"], False),
            (["/usr/bin/python3", "/tmp/wrapper", "/usr/local/lib/gway-remote/wayvnc-control.py"], False),
            ([], False),
        ):
            content = base64.b64encode(("\0".join(argv) + "\0").encode()).decode()
            self.assertEqual(predicate(exec_wayvnc_restarted_cmdline={"content": content}), expected)

    def test_generation_receipt_follows_successful_status_check(self):
        names = list(self.tasks)
        verify = "Verify restarted WayVNC controller is active"
        receipt = "Record successfully activated controller generation"
        self.assertLess(names.index(verify), names.index(receipt))
        self.assertFalse(self.tasks[verify].get("ignore_errors", False))
        self.assertEqual(self.tasks[receipt]["ansible.builtin.copy"]["mode"], "0600")
        self.assertFalse(self.enabled(receipt, exec_wayvnc_restart={"changed": False}))
        self.assertTrue(self.enabled(receipt, exec_wayvnc_restart={"changed": True}))



class WayVNCIntegrationTests(unittest.TestCase):
    @ci_integration
    def test_real_descriptor_acl_on_directory_and_socket(self):
        import shutil
        import socket
        import subprocess
        import tempfile
        import stat
        if not hasattr(os, "O_PATH") or not shutil.which("setfacl") or not shutil.which("getfacl"):
            self.skipTest("Linux O_PATH and ACL utilities required")
        with tempfile.TemporaryDirectory() as temp, socket.socket(socket.AF_UNIX) as sock:
            runtime = Path(temp)
            display = runtime / "wayland-0"
            sock.bind(str(display))
            uid = 65534 if os.getuid() != 65534 else 65533
            for path, acl in ((runtime, "rx"), (display, "rwx")):
                fd = os.open(path, os.O_PATH | os.O_NOFOLLOW)
                try:
                    for _ in range(2):
                        subprocess.run(["setfacl", "-m", f"u:{uid}:{acl}", "--",
                                        f"/proc/self/fd/{fd}"], pass_fds=(fd,), check=True)
                    result = subprocess.check_output(["getfacl", "-cpn", str(path)], text=True)
                    expected = "r-x" if acl == "rx" else "rwx"
                    self.assertIn(f"user:{uid}:{expected}", result)
                finally:
                    os.close(fd)
            self.assertEqual(stat.S_IMODE(runtime.stat().st_mode), 0o750)

    def test_vendor_transformation_accepts_known_and_rejects_unknown(self):
        import runpy
        import textwrap
        from unittest.mock import patch
        launcher = Path(__file__).resolve().parents[2] / "ansible/roles/gway_remote/files/wayvnc-control.py"
        main = runpy.run_path(str(launcher))["main"]
        fixture = textwrap.dedent("""\
            class Controller:
                async def attach(self, display):
                    proc = await asyncio.create_subprocess_shell('setfacl -m "u:vnc:rwx" {} {}'.format(Path(display).parent, display))
                    await proc.wait()
                    return await self.send_command('attach', {'display': display})
            """)
        import stat
        info = SimpleNamespace(st_mode=stat.S_IFREG | 0o644, st_uid=0)
        for vendor, accepted in ((fixture, True),
                                 (fixture.replace("await proc.wait()", "pass"), False),
                                 (fixture.replace("create_subprocess_shell", "other"), False),
                                 (fixture + fixture, False)):
            with self.subTest(accepted=accepted), patch.object(Path, "lstat", return_value=info), \
                    patch.object(Path, "read_text", return_value=vendor), \
                    patch("sys.argv", ["launcher", "--check"]):
                if accepted:
                    with self.assertRaises(SystemExit) as result:
                        main()
                    self.assertEqual(result.exception.code, 0)
                else:
                    with self.assertRaisesRegex(RuntimeError, "Unsupported WayVNC"):
                        main()


if __name__ == "__main__":
    unittest.main()
