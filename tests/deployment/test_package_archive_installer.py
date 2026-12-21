"""B2 archive installer: content-addressed, no-op and failure recovery."""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from tests.helpers.ansible_task_source import role_source
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/install-package-archive.py"
spec = importlib.util.spec_from_file_location("gway_package_installer", SCRIPT)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class ArchiveInstallerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.repo = self.base / "repo"
        self.repo.mkdir()
        pkg = self.repo / "gway_remote"
        pkg.mkdir()
        (pkg / "__init__.py").write_text("")
        (pkg / "__main__.py").write_text("answer = 1\n")
        (pkg / "node_exec_worker.py").write_text("worker = True\n")
        subprocess.run(["git", "-C", str(self.repo), "init", "-q"], check=True)
        self.commit()
        self.root = self.base / "opt"
        self.root.mkdir()
        self.uid = os.getuid()

    def commit(self):
        subprocess.run(["git", "-C", str(self.repo), "add", "gway_remote"], check=True)
        subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=test",
                        "-c", "user.email=test@example.invalid",
                        "commit", "-qm", "package"], check=True)

    def install(self, **kwargs):
        return module.install(self.repo, self.root,
                              expected_uid=self.uid, **kwargs)

    def test_maintenance_reuses_existing_root_transaction_lock(self):
        lock = self.root / ".package-install.lock"
        with self.assertRaises(FileNotFoundError):
            with module.package_installation_lock(self.root, expected_uid=self.uid,
                                                  existing_only=True):
                self.fail("created missing lock")
        self.assertFalse(lock.exists())
        with module.package_installation_lock(self.root, expected_uid=self.uid):
            inode = lock.stat().st_ino
            with self.assertRaises(BlockingIOError):
                with module.package_installation_lock(self.root, expected_uid=self.uid,
                                                      existing_only=True):
                    self.fail("maintenance raced installer")
        with module.package_installation_lock(self.root, expected_uid=self.uid,
                                              existing_only=True):
            with self.assertRaises(BlockingIOError):
                with module.package_installation_lock(self.root, expected_uid=self.uid):
                    self.fail("installer raced maintenance")
        self.assertEqual(lock.stat().st_ino, inode)

    def test_maintenance_rejects_alias_and_unsafe_mode(self):
        lock = self.root / ".package-install.lock"
        lock.touch(mode=0o600)
        alias = self.root / "alias"
        os.link(lock, alias)
        with self.assertRaises(PermissionError):
            with module.package_installation_lock(self.root, expected_uid=self.uid,
                                                  existing_only=True):
                self.fail("hardlinked lock accepted")
        alias.unlink()
        lock.chmod(0o644)
        with self.assertRaises(PermissionError):
            with module.package_installation_lock(self.root, expected_uid=self.uid,
                                                  existing_only=True):
                self.fail("public lock accepted")

    def test_guarded_fresh_install_under_private_umask(self):
        from gway_remote import node_exec_worker as w
        package = self.repo / "gway_remote"
        (package / "node_exec_update_gate.py").write_text("fixture = True\n")
        (package / "nested").mkdir()
        (package / "nested" / "__init__.py").write_text("")
        self.commit()
        state = self.base / "selected-ledger"
        state.mkdir(mode=0o700)
        ledger = w.Jobs(state / "jobs.sqlite3", max_active=3)
        gate = self.guarded_gate(ledger)
        original = gate.call
        def call(operation, **kwargs):
            # The helper runs as a distinct UID on the appliance; every
            # published ancestor must be traversable even under umask 077.
            for directory in (self.root / ".package-releases", gate.helper,
                              gate.helper / "gway_remote",
                              gate.helper / "gway_remote/nested"):
                self.assertEqual(directory.stat().st_mode & 0o777, 0o755)
            return original(operation, **kwargs)
        gate.call = call
        old = os.umask(0o077)
        try:
            self.assertTrue(self.install(gate=gate)["changed"])
            self.assertFalse(self.install(gate=gate)["changed"])
        finally:
            os.umask(old)
        self.assertFalse(gate.journal.exists())
        self.assertFalse(original("status")["frozen"])

    def test_gate_failure_does_not_disclose_transaction_token_or_stderr(self):
        gate = object.__new__(module.ExecutorGate)
        gate.helper = self.root
        gate.token = "secret-token"
        with patch.object(gate, "_run", side_effect=subprocess.CalledProcessError(
                1, ["secret-token"], stderr="Traceback\nPermissionError: secret-path")):
            with self.assertRaisesRegex(RuntimeError, "gate status: PermissionError") as exc:
                gate.call("status")
        self.assertNotIn("secret", str(exc.exception))
        self.assertTrue(exc.exception.__suppress_context__)

    def test_bound_executor_prerequisites_precede_guard_without_cutover(self):
        tasks = role_source(ROOT / "ansible/roles/gway_remote/tasks/main.yml")
        prep = (ROOT / "ansible/roles/gway_remote/tasks/node-exec-selected-prerequisites.yml").read_text()
        self.assertLess(tasks.index("Prepare already selected executor before guarded package activation"),
                        tasks.index("Install committed application package"))
        self.assertIn("--ordinary-bind", tasks)
        self.assertIn("--expected-executor", tasks)
        self.assertEqual(tasks.count("include_tasks: node-exec-selected-prerequisites.yml"), 1)
        self.assertIn("node-exec-selected-prerequisites.yml", tasks)
        self.assertIn("Start selected executor user manager", prep)
        self.assertIn("/var/lib/gway-remote-exec-", prep)
        self.assertIn("Refuse foreign or unsafe pre-existing selected storage", prep)
        self.assertNotIn("sudoers", prep)
        self.assertNotIn("executor-identity.json", prep)

    def test_first_install_and_repeat_are_idempotent(self):
        initial = self.install()
        self.assertTrue(initial["changed"])
        link = self.root / "gway_remote"
        self.assertTrue(link.is_symlink())
        self.assertEqual((link / "__main__.py").read_text(), "answer = 1\n")
        self.assertFalse(self.install()["changed"])
        self.assertEqual(self.install()["sha256"], initial["sha256"])

    def test_existing_release_drift_rejected_and_legacy_manifest_backfilled(self):
        installed = self.install()
        package = self.root / ".package-releases" / installed["sha256"] / "gway_remote"
        manifest = package.parent / "SOURCE.json"
        original = manifest.read_bytes()
        manifest.unlink()
        self.assertTrue(self.install()["changed"])
        self.assertEqual(manifest.read_bytes(), original)
        self.assertFalse(self.install()["changed"])
        cache = package / "__pycache__"
        cache.mkdir(mode=0o755)
        cache.chmod(0o755)  # fixture must not depend on the runner umask
        bytecode = cache / "__main__.cpython-311.pyc"
        bytecode.write_bytes(b"protected cache")
        bytecode.chmod(0o644)
        self.assertFalse(self.install()["changed"])
        main = package / "__main__.py"
        main.write_text("changed = True\n")
        with self.assertRaisesRegex(ValueError, "differs from committed source"):
            self.install()
        self.assertEqual(main.read_text(), "changed = True\n")
        self.assertEqual(os.readlink(self.root / "gway_remote"),
                         f".package-releases/{installed['sha256']}/gway_remote")

    def test_existing_inactive_release_drift_refuses_pointer_switch(self):
        old = self.install()
        original = self.repo / "gway_remote/__main__.py"
        original.write_text("answer = 2\n")
        self.commit()
        new = self.install()
        old_file = self.root / ".package-releases" / old["sha256"] / "gway_remote/__main__.py"
        old_file.write_text("unreviewed = True\n")
        subprocess.run(["git", "-C", str(self.repo), "checkout", "--detach", "HEAD^"],
                       check=True, capture_output=True)
        with self.assertRaisesRegex(ValueError, "differs from committed source"):
            self.install()
        self.assertEqual(os.readlink(self.root / "gway_remote"),
                         f".package-releases/{new['sha256']}/gway_remote")

    def test_new_release_is_world_traversable_without_write_permissions(self):
        installed = self.install()
        target = self.root / ".package-releases" / installed["sha256"]
        self.assertEqual(target.stat().st_mode & 0o777, 0o755)
        self.assertEqual((target / "gway_remote").stat().st_mode & 0o777, 0o755)

    def test_existing_private_release_is_repaired_on_same_digest(self):
        installed = self.install()
        target = self.root / ".package-releases" / installed["sha256"]
        target.chmod(0o700)
        (target / "gway_remote").chmod(0o700)
        repair = self.install()
        self.assertEqual(repair["sha256"], installed["sha256"])
        self.assertTrue(repair["changed"])
        self.assertEqual(target.stat().st_mode & 0o777, 0o755)
        self.assertEqual((target / "gway_remote").stat().st_mode & 0o777, 0o755)
        self.assertFalse(self.install()["changed"])

    def test_deploy_checks_real_executor_import_not_only_cli_status(self):
        tasks = role_source(ROOT / "ansible/roles/gway_remote/tasks/main.yml")
        self.assertIn("node-exec-converge.yml", tasks)
        converge = (ROOT / "ansible/roles/gway_remote/tasks/node-exec-converge.yml").read_text()
        task = converge.split("- name: Verify selected executor can import the installed worker", 1)[1].split("- name:", 1)[0]
        self.assertIn("require_account()", task)
        self.assertIn("gway_remote_exec_run_user", task)
        self.assertIn("gway_remote.node_exec_worker", task)
        self.assertIn("PYTHONPATH={{ gway_remote_install_root }}", task)
        self.assertIn("changed_when: false", task)

    def test_executor_selection_uses_configured_roles_not_hostname(self):
        tasks = (ROOT / "ansible/roles/gway_remote/tasks/node-exec-selected-prerequisites.yml").read_text()
        selection = tasks.split("- name: Look up selected existing executor account", 1)[0]
        self.assertIn("gway_remote_exec_run_user == gway_remote_resolved_executor_user", selection)
        self.assertIn("gway_remote_exec_run_user != 'root'", selection)
        self.assertIn("gway_remote_exec_run_user != 'root'", selection)
        self.assertNotIn("ansible_hostname", selection)
        self.assertNotIn("getent_passwd[\'arthe\'][4]", tasks)
        self.assertNotIn("in ['gway-exec', 'arthe']", selection)

    def test_fast_path_uses_root_owned_identity_and_no_hardcoded_exec_user(self):
        script = (ROOT / "deploy.sh").read_text()
        helper = (ROOT / "gway_remote/deploy_entrypoint.py").read_text()
        identity = (ROOT / "gway_remote/node_exec_identity.py").read_text()
        explicit = identity.split("def required_selected_user", 1)[1].split("def state_dir", 1)[0]
        self.assertIn('deploy_helper can-skip "$revision"', script)
        self.assertIn("and verify_node_worker_import()", helper)
        self.assertIn("selected = required_selected_user()", helper)
        self.assertIn("os.O_NOFOLLOW", explicit)
        self.assertIn("info.st_uid != 0 or info.st_mode & 0o022", explicit)
        self.assertIn('set(payload) != {"user"}', explicit)
        self.assertIn('validated_account(payload["user"])', explicit)
        self.assertIn("account.pw_uid == 0", identity)
        self.assertNotIn("return DEFAULT_USER", explicit)
        self.assertNotIn('node == "gway-001"', helper)
        self.assertIn("if selected != operator:", helper)
        self.assertIn('["sudo", "-n", "-u", selected, *command]', helper)
        self.assertNotIn('["sudo", "-n", "-u", "gway-exec"', helper)
        self.assertIn("Missing policy", explicit)

    def test_dormant_executor_installs_account_scoped_polkit_deny(self):
        tasks = (ROOT / "ansible/roles/gway_remote/tasks/node-exec-prepare.yml").read_text()
        main = role_source(ROOT / "ansible/roles/gway_remote/tasks/main.yml")
        self.assertIn("include_tasks: node-exec-prepare.yml", main)
        self.assertIn("gway-[0-9]+", main)
        self.assertIn("/etc/polkit-1/rules.d/00-gway-exec-deny.rules", tasks)
        self.assertIn("owner: root", tasks)
        self.assertIn('mode: "0644"', tasks)
        self.assertIn('subject.user === "gway-exec"', tasks)
        self.assertIn("return polkit.Result.NO;", tasks)
        rule = tasks.split("polkit.addRule(function(action, subject) {", 1)[1]
        self.assertNotIn("polkit.Result.YES", rule)

    def test_polkit_directory_is_not_repermissioned_when_existing(self):
        """Regression #348: only create missing directory, never converge existing metadata."""
        tasks = (ROOT / "ansible/roles/gway_remote/tasks/node-exec-prepare.yml").read_text()
        inspect = tasks.split(
            "- name: Inspect existing polkit rules directory without following symlinks", 1
        )[1].split("- name: Reject unsafe existing polkit rules directory", 1)[0]
        self.assertIn("follow: false", inspect)
        self.assertIn("register: gway_exec_polkit_rules_dir", inspect)

        guard = tasks.split(
            "- name: Reject unsafe existing polkit rules directory", 1
        )[1].split("- name: Create polkit rules directory only if missing", 1)[0]
        self.assertIn("not (gway_exec_polkit_rules_dir.stat.islnk", guard)
        self.assertIn("when: gway_exec_polkit_rules_dir.stat.exists", guard)

        create = tasks.split(
            "- name: Create polkit rules directory only if missing", 1
        )[1].split("- name: Deny all privileged polkit actions", 1)[0]
        self.assertIn("path: /etc/polkit-1/rules.d", create)
        self.assertIn("when: not gway_exec_polkit_rules_dir.stat.exists", create)
        self.assertIn("owner: root", create)
        self.assertIn('mode: "0755"', create)

        rule = tasks.split(
            "- name: Deny all privileged polkit actions", 1
        )[1]
        self.assertIn("dest: /etc/polkit-1/rules.d/00-gway-exec-deny.rules", rule)
        self.assertIn('mode: "0644"', rule)
        self.assertIn('subject.user === "gway-exec"', rule)

    def test_untracked_pycache_does_not_enter_archive_or_change_digest(self):
        initial = self.install()
        cache = self.repo / "gway_remote/__pycache__"
        cache.mkdir()
        (cache / "node_exec_worker.cpython-311.pyc").write_bytes(b"nonsense")
        (self.repo / "gway_remote/private.txt").write_text("untracked")
        # The former `git archive HEAD:gway_remote` used current wall-clock
        # time for tree archives, changing the digest across seconds even
        # when tracked package bytes were identical.
        time.sleep(1.2)
        again = self.install()
        self.assertFalse(again["changed"])
        self.assertEqual(again["sha256"], initial["sha256"])
        self.assertFalse((self.root / "gway_remote/__pycache__").exists())
        self.assertFalse((self.root / "gway_remote/private.txt").exists())

    def test_changed_package_switches_pointer_after_validation(self):
        old = self.install()
        (self.repo / "gway_remote/__main__.py").write_text("answer = 2\n")
        self.commit()
        new = self.install()
        self.assertTrue(new["changed"])
        self.assertNotEqual(new["sha256"], old["sha256"])
        self.assertEqual((self.root / "gway_remote/__main__.py").read_text(),
                         "answer = 2\n")
        self.assertEqual((self.root / ".package-releases" / old["sha256"] /
                          "gway_remote/__main__.py").read_text(), "answer = 1\n")

    def test_pre_activation_failure_keeps_current_release(self):
        old = self.install()
        (self.repo / "gway_remote/__main__.py").write_text("answer = 2\n")
        self.commit()
        def failed():
            raise RuntimeError("simulated failure before activation")
        with self.assertRaisesRegex(RuntimeError, "simulated"):
            self.install(before_activate=failed)
        self.assertEqual((self.root / "gway_remote/__main__.py").read_text(),
                         "answer = 1\n")
        self.assertEqual(os.readlink(self.root / "gway_remote"),
                         ".package-releases/" + old["sha256"] + "/gway_remote")

    def guarded_gate(self, ledger):
        # Exercise the actual installer/journal and SQLite transitions, with
        # only sudo/systemd/real installed-import verification mocked.
        from gway_remote import node_exec_worker as w
        gate = object.__new__(module.ExecutorGate)
        gate.user = "synthetic"
        gate.expected_uid = os.getuid()
        gate.root = self.root
        gate.token = "a" * 32
        gate.helper = None
        def call(operation, **kwargs):
            if operation == "status":
                with ledger.connection() as db:
                    return {"frozen": db.execute("SELECT 1 FROM job_admission_gate").fetchone() is not None}
            if operation == "freeze":
                ledger.freeze_admission(gate.token)
                return {"ok": True}
            if operation == "drain":
                return ledger.drain_step(gate.token)
            if operation == "profile-status":
                return ledger.profile_transition_status(gate.token)
            if operation == "thaw":
                ledger.thaw_admission(gate.token)
                return {"ok": True}
            raise AssertionError(operation)
        gate.call = call
        gate.verify = lambda package: self.assertEqual(
            (self.root / "gway_remote").resolve(), package.resolve())
        return gate

    def guarded_fixture(self):
        from gway_remote import node_exec_worker as w
        state = self.base / "ledger"
        state.mkdir(mode=0o700)
        ledger = w.Jobs(state / "jobs.sqlite3", max_active=3)
        old = self.install()
        (self.repo / "gway_remote/node_exec_update_gate.py").write_text("fixture = True\n")
        (self.repo / "gway_remote/__main__.py").write_text("answer = 2\n")
        self.commit()
        return ledger, old, self.guarded_gate(ledger)

    def test_guarded_activation_freezes_until_verified(self):
        ledger, old, gate = self.guarded_fixture()
        original = gate.verify
        def verify(package):
            self.assertTrue(gate.call("status")["frozen"])
            self.assertTrue(ledger.rollback_ready()["ready"])
            original(package)
        gate.verify = verify
        self.assertTrue(self.install(gate=gate, maintenance_transition=True)["changed"])
        self.assertFalse(gate.call("status")["frozen"])
        self.assertFalse(gate.journal.exists())
        self.assertEqual((self.root / "gway_remote/__main__.py").read_text(), "answer = 2\n")

    def test_unmarked_update_requires_explicit_maintenance(self):
        ledger, old, gate = self.guarded_fixture()
        with self.assertRaisesRegex(RuntimeError, "explicit maintenance transition"):
            self.install(gate=gate)
        self.assertFalse(gate.journal.exists())
        self.assertFalse(gate.call("status")["frozen"])
        self.assertEqual(os.readlink(self.root / "gway_remote"),
                         ".package-releases/" + old["sha256"] + "/gway_remote")

    def test_compatible_release_switch_and_rollback_preserve_active_jobs(self):
        from gway_remote import node_exec_worker as w
        ledger, _, gate = self.guarded_fixture()
        package = self.repo / "gway_remote"
        (package / "__init__.py").write_text("LIVE_PACKAGE_COMPATIBILITY = 1\n")
        self.commit()
        first = self.install(gate=gate, maintenance_transition=True)
        key = "8" * 32
        with ledger.connection() as db:
            db.execute("INSERT INTO jobs(id,node,command,status,created_at) VALUES (?,?,?,?,?)",
                       (key, "gway-001", "true", "queued", w.utcnow()))
        before = dict(ledger.row(key))
        (package / "__main__.py").write_text("answer = 3\n")
        self.commit()
        # No freeze, drain, thaw or journal on either compatible switch.
        for reverse in (False, True):
            if reverse:
                subprocess.run(["git", "-C", str(self.repo), "checkout", "--detach", "HEAD^"],
                               capture_output=True, check=True)
            ordinary = self.guarded_gate(ledger)
            original = ordinary.call
            def call(operation, **kwargs):
                self.assertEqual(operation, "status")
                return original(operation, **kwargs)
            ordinary.call = call
            result = self.install(gate=ordinary)
            self.assertTrue(result["changed"])
            self.assertFalse(ordinary.journal.exists())
            self.assertEqual(dict(ledger.row(key)), before)
            self.assertFalse(original("status")["frozen"])
        self.assertEqual(result["sha256"], first["sha256"])
        self.assertTrue((self.root / ".package-releases" / first["sha256"]).is_dir())

    def test_forward_memory_adoption_uses_existing_local_gate_without_manual_flag(self):
        ledger, _, gate = self.guarded_fixture()
        package = self.repo / "gway_remote"
        (package / "__init__.py").write_text("LIVE_PACKAGE_COMPATIBILITY = 1\n")
        helper = package / "node_exec_update_gate.py"
        helper.write_text("GATE_CAPABILITY_VERSION = 3\nGATE_RUNTIME_BUDGETS = (60,300,900)\n")
        self.commit()
        self.install(gate=gate, maintenance_transition=True)
        (package / "__init__.py").write_text("LIVE_PACKAGE_COMPATIBILITY = 2\n")
        helper.write_text("GATE_CAPABILITY_VERSION = 4\nGATE_RUNTIME_BUDGETS = (60,300,900)\n")
        self.commit()
        ordinary = self.guarded_gate(ledger)
        self.assertTrue(self.install(gate=ordinary)["changed"])
        self.assertFalse(ordinary.journal.exists())
        self.assertFalse(ordinary.call("status")["frozen"])
        subprocess.run(["git", "-C", str(self.repo), "checkout", "--detach", "HEAD^"],
                       capture_output=True, check=True)
        with self.assertRaisesRegex(RuntimeError, "explicit maintenance transition"):
            self.install(gate=self.guarded_gate(ledger))

    def test_compatible_update_does_not_clear_existing_freeze(self):
        ledger, _, gate = self.guarded_fixture()
        (self.repo / "gway_remote/__init__.py").write_text("LIVE_PACKAGE_COMPATIBILITY = 1\n")
        self.commit()
        first = self.install(gate=gate, maintenance_transition=True)
        (self.repo / "gway_remote/__main__.py").write_text("answer = 3\n")
        self.commit()
        ledger.freeze_admission("c"*32)
        with self.assertRaisesRegex(RuntimeError, "admission frozen"):
            self.install(gate=self.guarded_gate(ledger))
        self.assertEqual(os.readlink(self.root / "gway_remote"),
                         ".package-releases/" + first["sha256"] + "/gway_remote")
        self.assertTrue(gate.call("status")["frozen"])

    def test_gate_helper_prefers_installed_capability_over_older_target(self):
        ledger, old, gate = self.guarded_fixture()
        helper = self.repo/"gway_remote/node_exec_update_gate.py"
        helper.write_text("GATE_CAPABILITY_VERSION = 3\nGATE_RUNTIME_BUDGETS = (60,300,900)\n")
        self.commit()
        installed=self.install(gate=gate, maintenance_transition=True)
        live=self.root/".package-releases"/installed["sha256"]
        helper.write_text("fixture = True\n")
        self.commit()
        downgrade=self.guarded_gate(ledger)
        original=downgrade.verify
        def verify(package):
            self.assertEqual(downgrade.helper,live)
            original(package)
        downgrade.verify=verify
        self.assertTrue(self.install(gate=downgrade, maintenance_transition=True)["changed"])
        self.assertFalse(downgrade.call("status")["frozen"])

    def test_capability_two_empty_profile_history_allows_legacy(self):
        ledger, old, gate = self.guarded_fixture()
        helper = self.repo/"gway_remote/node_exec_update_gate.py"
        helper.write_text("GATE_CAPABILITY_VERSION = 2\nGATE_RUNTIME_BUDGETS = (60,300,900)\n")
        self.commit()
        def snapshot(*args, **kwargs):
            return json.dumps(ledger.identity_transition_status(args[-1]))
        gate._run = snapshot
        self.install(gate=gate, maintenance_transition=True)
        helper.write_text("fixture = True\n")
        self.commit()
        downgrade = self.guarded_gate(ledger)
        downgrade._run = snapshot
        self.assertTrue(self.install(gate=downgrade, maintenance_transition=True)["changed"])
        self.assertFalse(downgrade.call("status")["frozen"])

    def test_profile_receipts_block_legacy_downgrade_and_survive_recovery(self):
        from gway_remote import node_exec_worker as w
        ledger, old, gate = self.guarded_fixture()
        helper = self.repo/"gway_remote/node_exec_update_gate.py"
        helper.write_text("GATE_CAPABILITY_VERSION = 3\nGATE_RUNTIME_BUDGETS = (60,300,900)\n")
        self.commit()
        self.install(gate=gate, maintenance_transition=True)
        current = os.readlink(self.root/"gway_remote")
        keys = ["1"*32,"2"*32]
        with ledger.connection() as db:
            db.execute("INSERT INTO jobs(id,node,command,status,created_at,finished_at,output) VALUES (?,?,?,?,?,?,?)",
                       (keys[0],"gway-001","true","unknown",w.utcnow(),w.utcnow(),b"preserved"))
            db.execute("INSERT INTO job_tombstones VALUES (?,?,?,?)",
                       (keys[1],"gway-001","a"*64,"timed_out"))
            db.executemany("INSERT INTO job_runtime_profile(id,seconds) VALUES (?,?)",
                           [(keys[0],300),(keys[1],900)])
        before = [ledger.result(k) for k in keys]
        helper.write_text("fixture = True\n")
        self.commit()
        downgrade = self.guarded_gate(ledger)
        with self.assertRaisesRegex(RuntimeError,"retained profile history"):
            self.install(gate=downgrade, maintenance_transition=True)
        self.assertEqual(os.readlink(self.root/"gway_remote"),current)
        self.assertTrue(downgrade.journal.exists())
        self.assertTrue(downgrade.call("status")["frozen"])
        self.guarded_gate(ledger).recover(current)
        self.assertFalse(downgrade.call("status")["frozen"])
        self.assertEqual([ledger.result(k) for k in keys],before)
        self.assertEqual([ledger.runtime_profile_binding(k) for k in keys],[300,900])
        # A compatible update is allowed and preserves the compacted receipt.
        helper.write_text("GATE_CAPABILITY_VERSION = 3\nGATE_RUNTIME_BUDGETS = (60,300,900)\n# next\n")
        self.commit()
        self.assertTrue(self.install(gate=self.guarded_gate(ledger), maintenance_transition=True)["changed"])
        self.assertEqual([ledger.result(k) for k in keys],before)

    def test_memory_receipt_prevents_downgrade_to_time_only_helper(self):
        from gway_remote import node_exec_worker as w
        ledger, _, gate = self.guarded_fixture()
        helper = self.repo/"gway_remote/node_exec_update_gate.py"
        helper.write_text("GATE_CAPABILITY_VERSION = 4\nGATE_RUNTIME_BUDGETS = (60,300,900)\n")
        self.commit()
        self.install(gate=gate, maintenance_transition=True)
        key = "6"*32
        with ledger.connection() as db:
            db.execute("INSERT INTO jobs(id,node,command,status,created_at,finished_at) VALUES (?,?,?,?,?,?)",
                       (key,"gway-001","true","succeeded",w.utcnow(),w.utcnow()))
            db.execute("INSERT INTO job_runtime_profile(id,seconds,memory_max_bytes) VALUES (?,?,?)",
                       (key,900,2**30))
        before = ledger.result(key)
        current = os.readlink(self.root/"gway_remote")
        helper.write_text("GATE_CAPABILITY_VERSION = 3\nGATE_RUNTIME_BUDGETS = (60,300,900)\n")
        self.commit()
        with self.assertRaisesRegex(RuntimeError,"retained memory profile history"):
            self.install(gate=self.guarded_gate(ledger), maintenance_transition=True)
        self.assertEqual(os.readlink(self.root/"gway_remote"),current)
        self.assertEqual(ledger.result(key),before)
        self.assertEqual(ledger.runtime_memory_binding(key),2**30)
        self.guarded_gate(ledger).recover(current)

    def test_explicit_downgrade_uses_retained_gate_aware_release(self):
        ledger, old, gate = self.guarded_fixture()
        installed = self.install(gate=gate, maintenance_transition=True)
        from gway_remote import node_exec_worker as w
        key = "9"*32
        with ledger.connection() as db:
            db.execute("INSERT INTO jobs(id,node,command,status,created_at,finished_at,output) "
                       "VALUES (?,?,?,?,?,?,?)",
                       (key,"gway-001","true","succeeded",w.utcnow(),w.utcnow(),b"preserved"))
        before = ledger.result(key)
        # The old source contains no gate module. The new installer must
        # retain the currently installed immutable helper throughout rollback.
        subprocess.run(["git","-C",str(self.repo),"checkout","--detach","HEAD^"],
                       capture_output=True,check=True)
        downgrade = self.guarded_gate(ledger)
        old_helper = self.root / ".package-releases" / installed["sha256"]
        original = downgrade.verify
        def verify(package):
            self.assertEqual(downgrade.helper,old_helper)
            self.assertTrue(downgrade.call("status")["frozen"])
            self.assertEqual(ledger.result(key),before)
            original(package)
        downgrade.verify = verify
        self.assertEqual(self.install(gate=downgrade, maintenance_transition=True)["sha256"],old["sha256"])
        self.assertFalse(downgrade.call("status")["frozen"])
        self.assertFalse(downgrade.journal.exists())
        self.assertEqual(ledger.result(key),before)
        self.assertTrue((old_helper/"gway_remote/node_exec_update_gate.py").is_file())

    def test_failed_activation_restores_old_pointer_before_thaw(self):
        ledger, old, gate = self.guarded_fixture()
        previous = ".package-releases/" + old["sha256"] + "/gway_remote"
        def verify(package):
            self.assertTrue(gate.call("status")["frozen"])
            if os.readlink(self.root / "gway_remote") != previous:
                raise RuntimeError("candidate verification failed")
        gate.verify = verify
        with self.assertRaisesRegex(RuntimeError, "candidate verification failed"):
            self.install(gate=gate, maintenance_transition=True)
        self.assertEqual(os.readlink(self.root / "gway_remote"), previous)
        self.assertFalse(gate.call("status")["frozen"])
        self.assertFalse(gate.journal.exists())

    def test_failed_rollback_keeps_journal_and_freeze_until_explicit_recovery(self):
        from gway_remote import node_exec_worker as w
        ledger, old, gate = self.guarded_fixture()
        previous = ".package-releases/" + old["sha256"] + "/gway_remote"
        def failed(package):
            raise RuntimeError("verification failed")
        gate.verify = failed
        with self.assertRaisesRegex(RuntimeError, "verification failed"):
            self.install(gate=gate, maintenance_transition=True)
        self.assertTrue(gate.journal.exists())
        self.assertTrue(gate.call("status")["frozen"])
        self.assertEqual(os.readlink(self.root / "gway_remote"), previous)
        reopened = self.guarded_gate(w.Jobs(ledger.path, max_active=3))
        reopened.token = "b" * 32
        with self.assertRaisesRegex(RuntimeError, "explicit recovery required"):
            self.install(gate=reopened)
        with self.assertRaisesRegex(RuntimeError, "explicitly selected"):
            reopened.recover("wrong")
        self.assertTrue(reopened.call("status")["frozen"])
        reopened.recover(previous)
        self.assertFalse(reopened.call("status")["frozen"])
        self.assertFalse(reopened.journal.exists())

    def test_failed_pointer_rollback_never_thaws(self):
        ledger, old, gate = self.guarded_fixture()
        original_replace = os.replace
        previous = ".package-releases/" + old["sha256"] + "/gway_remote"
        replacements = 0
        def replace(src, dst):
            nonlocal replacements
            replacements += 1
            if replacements == 2:
                raise OSError("rollback pointer switch failed")
            return original_replace(src, dst)
        def verify(package):
            raise RuntimeError("candidate verification failed")
        gate.verify = verify
        with patch.object(module.os, "replace", side_effect=replace):
            with self.assertRaisesRegex(OSError, "rollback pointer switch failed"):
                self.install(gate=gate, maintenance_transition=True)
        self.assertTrue(gate.journal.exists())
        self.assertTrue(gate.call("status")["frozen"])
        self.assertTrue((self.root / ".gway_remote.next").is_symlink())
        active = os.readlink(self.root / "gway_remote")
        self.assertNotEqual(active, previous)
        recovery = self.guarded_gate(ledger)
        with self.assertRaisesRegex(RuntimeError, "explicitly selected"):
            recovery.recover(previous)
        recovery.recover(active)
        self.assertFalse(gate.call("status")["frozen"])
        self.assertFalse(gate.journal.exists())
        self.assertFalse((self.root / ".gway_remote.next").is_symlink())

    def test_drain_uses_frozen_runtime_budget_without_extending_it(self):
        from unittest.mock import Mock
        for budget in (100, 340, 940):
            with self.subTest(budget=budget):
                gate = object.__new__(module.ExecutorGate)
                clock = [0.0]
                def sleep(seconds):
                    clock[0] += seconds
                def call(operation, *, timeout):
                    self.assertEqual(operation, "drain")
                    self.assertGreater(timeout, 0)
                    self.assertLessEqual(timeout, 15)
                    clock[0] += min(timeout, 10)
                    return {"ready": False, "budget_seconds":
                            budget if clock[0] == 10 else 940}
                gate.call = Mock(side_effect=call)
                with patch.object(module.time, "monotonic", side_effect=lambda: clock[0]), \
                     patch.object(module.time, "sleep", side_effect=sleep):
                    with self.assertRaisesRegex(RuntimeError, "admission remains frozen"):
                        gate.drain()
                self.assertAlmostEqual(clock[0], budget)
                self.assertGreater(gate.call.call_count, 1)

    def test_invalid_python_cannot_be_activated(self):
        self.install()
        (self.repo / "gway_remote/__main__.py").write_text("def broken(:\n")
        self.commit()
        with self.assertRaises(SyntaxError):
            self.install()
        self.assertEqual((self.root / "gway_remote/__main__.py").read_text(),
                         "answer = 1\n")

    def test_legacy_directory_is_preserved_during_migration(self):
        legacy = self.root / "gway_remote"
        legacy.mkdir()
        (legacy / "local").write_text("old content")
        self.assertTrue(self.install()["changed"])
        self.assertEqual((self.root / ".gway_remote.legacy-before-archive" /
                          "local").read_text(), "old content")
        self.assertTrue(legacy.is_symlink())

    def test_unmanaged_symlink_is_rejected(self):
        (self.root / "gway_remote").symlink_to("/etc")
        with self.assertRaisesRegex(ValueError, "unmanaged"):
            self.install()

    def test_role_uses_one_archive_install_and_preserves_cli_gate(self):
        tasks = role_source(ROOT / "ansible/roles/gway_remote/tasks/main.yml")
        self.assertIn("scripts/install-package-archive.py", tasks)
        self.assertIn("changed_when: gway_remote_source.rc == 0 and ((gway_remote_source.stdout | from_json).changed | bool)", tasks)
        self.assertNotIn('src: "{{ playbook_dir }}/../gway_remote/"', tasks)
        self.assertIn("gway_remote_source.changed or gway_remote_installer.changed", tasks)


if __name__ == "__main__":
    unittest.main()
