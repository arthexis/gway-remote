"""Pinned standalone MCP runtime packaging, without root or service actions."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("mcp_stage", ROOT / "scripts/stage-mcp-runtime.py")
STAGE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(STAGE)


class MCPRuntimeStageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "source"
        self.source.mkdir()
        self.prefix = self.root / "installed"
        subprocess.run(["git", "init", "-q", str(self.source)], check=True)
        package = self.source / "gway_remote"
        package.mkdir()
        (package / "__init__.py").write_text("")
        for module in ("mcp_http", "mcp_bearer_gateway", "mcp_link_http", "periodic_execution_health", "agentops_coordination", "agentops_status_channel"):
            (package / (module + ".py")).write_text("print('pinned-runtime')\n")
        (package / "watchtower_exec_update_gate.py").write_text("# fixture\n")
        units = self.source / "deploy/mcp-bearer"
        units.mkdir(parents=True)
        (units / "test.service").write_text("[Service]\n")
        subprocess.run(["git", "-C", str(self.source), "add", "."], check=True)
        subprocess.run(["git", "-C", str(self.source), "-c", "user.name=Test", "-c",
                        "user.email=test@example.invalid", "commit", "-qm", "fixture"], check=True)
        self.sha = subprocess.check_output(["git", "-C", str(self.source), "rev-parse", "HEAD"], text=True).strip()

    def test_profile_mode_requires_both_immutable_release_declarations(self):
        previous = "a" * 40
        target = "b" * 40
        for rev in (previous, target):
            pkg = self.prefix / "releases" / rev / "gway_remote"
            pkg.mkdir(parents=True)
            (pkg / "node_exec_contract.py").write_text("PROFILE_PROTOCOL_VERSION = 2\n")
            (pkg / "watchtower_exec_transport.py").write_text("WATCHTOWER_PROFILE_LEDGER_VERSION = 2\n")
        record = {"previous": previous, "target": target, "token": "c"*32}
        self.assertTrue(STAGE.profile_transition(self.prefix, record))
        self.assertTrue(STAGE.transition_ready(self.prefix, record, {"profile_rollback_ready": True}))
        self.assertFalse(STAGE.transition_ready(self.prefix, record, {"legacy_rollback_ready": True}))
        with patch.object(STAGE.subprocess, "run", return_value=subprocess.CompletedProcess(
                [], 0, '{"profile_rollback_ready": true}', "")) as run:
            STAGE.gate_call(self.prefix, record, "freeze")
            self.assertIn("--profile-aware", run.call_args.args[0])
        (self.prefix / "releases" / previous / "gway_remote" /
            "watchtower_exec_transport.py").write_text("# legacy\n")
        self.assertFalse(STAGE.profile_transition(self.prefix, record))
        self.assertFalse(STAGE.transition_ready(self.prefix, record, {"profile_rollback_ready": True}))
        with patch.object(STAGE.subprocess, "run", return_value=subprocess.CompletedProcess(
                [], 0, '{"legacy_rollback_ready": true}', "")) as run:
            STAGE.gate_call(self.prefix, record, "freeze")
            self.assertNotIn("--profile-aware", run.call_args.args[0])

    def test_memory_epoch_upgrade_is_not_live_compatible_or_downgradable(self):
        previous, target = "a"*40, "b"*40
        for rev, version, epoch in ((previous,2,1),(target,3,2)):
            pkg = self.prefix / "releases" / rev / "gway_remote"
            pkg.mkdir(parents=True)
            (pkg/"__init__.py").write_text(f"LIVE_PACKAGE_COMPATIBILITY = {epoch}\n")
            (pkg/"node_exec_contract.py").write_text("PROFILE_PROTOCOL_VERSION = 2\n")
            (pkg/"watchtower_exec_transport.py").write_text(f"WATCHTOWER_PROFILE_LEDGER_VERSION = {version}\n")
        record = {"previous":previous,"target":target}
        self.assertTrue(STAGE.profile_transition(self.prefix,record))
        self.assertFalse(STAGE.compatible_transition(self.prefix,record))
        reverse = {"previous":target,"target":previous}
        self.assertFalse(STAGE.profile_transition(self.prefix,reverse))
        self.assertFalse(STAGE.compatible_transition(self.prefix,reverse))
        self.assertTrue(STAGE.memory_admission_transition(self.prefix, record))
        self.assertFalse(STAGE.memory_admission_transition(self.prefix, reverse))
        record.update(token="c"*32, auxiliary=[])
        self.assertFalse(STAGE.transition_ready(self.prefix, record, {"profile_rollback_ready": True}))
        self.assertTrue(STAGE.transition_ready(self.prefix, record, {"memory_forward_ready": True}))
        for operation in ("owner", "freeze", "status", "thaw"):
            with patch.object(STAGE.subprocess, "run", return_value=subprocess.CompletedProcess(
                    [], 0, '{"profile_rollback_ready": true}', "")) as run:
                STAGE.gate_call(self.prefix, record, operation)
                self.assertIn("--primary-only", run.call_args.args[0])
                self.assertEqual("--memory-forward" in run.call_args.args[0], operation != "owner")
        # An existing journal with acquired auxiliary membership is not
        # silently reinterpreted as a primary-only transition.
        record["auxiliary"] = ["coordination"]
        with patch.object(STAGE.subprocess, "run", return_value=subprocess.CompletedProcess(
                [], 0, '{"profile_rollback_ready": true}', "")) as run:
            STAGE.gate_call(self.prefix, record, "freeze")
            self.assertNotIn("--primary-only", run.call_args.args[0])


    def test_gate_call_renders_only_validated_failure_reports(self):
        token = "a" * 32
        record = {"target": self.sha, "token": token}
        report = dict(schema="watchtower-gate-failure/v1", reason="drain_blocked",
                      dispatching=1, profile_bindings=0, periodic_inflight=0)
        cases = (
            (78, json.dumps(report), "drain_blocked dispatching=1 profile_bindings=0 periodic_inflight=0"),
            (78, json.dumps({**report, "dispatching": True}), "invalid_failure_report"),
            (78, json.dumps({**report, "profile_bindings": 10**10}), "invalid_failure_report"),
            (78, json.dumps({**report, "token": token}), "invalid_failure_report"),
            (78, json.dumps({**report, "reason": [token]}), "invalid_failure_report"),
            (78, token * 40, "invalid_failure_report"),
            (1, token, "helper_exit_failed"),
            (0, json.dumps(report), "invalid_helper_output"),
        )
        for rc, output, detail in cases:
            with self.subTest(detail=detail, rc=rc):
                result = subprocess.CompletedProcess([token], rc, output, token)
                with patch.object(STAGE.subprocess, "run", return_value=result):
                    with self.assertRaises(STAGE.GateCallError) as failure:
                        STAGE.gate_call(self.prefix, record, "freeze")
                self.assertEqual(str(failure.exception), f"watchtower_gate freeze {detail}")
                self.assertNotIn(token, str(failure.exception))

    def test_gate_call_distinguishes_timeout_without_exposing_subprocess_data(self):
        token = "a" * 32
        error = subprocess.TimeoutExpired([token], 15, output=token, stderr=token)
        with patch.object(STAGE.subprocess, "run", side_effect=error):
            with self.assertRaisesRegex(STAGE.GateCallError, "^watchtower_gate owner helper_timeout$"):
                STAGE.gate_call(self.prefix, {"target": self.sha, "token": token}, "owner")

    def test_stages_exact_committed_package_and_importable_launcher(self):
        (self.source / "gway_remote/mcp_http.py").write_text("raise RuntimeError('dirty')\n")
        (self.source / "gway_remote/untracked.py").write_text("secret = True\n")
        release = STAGE.stage(self.source, self.sha, self.prefix)
        self.assertFalse((release / "gway_remote/untracked.py").exists())
        output = subprocess.check_output(["/usr/bin/python3", "-I", str(self.prefix / "current/run.py"), "mcp_http"], text=True)
        self.assertEqual(output.strip(), "pinned-runtime")
        manifest = json.loads((release / "manifest.json").read_text())
        self.assertEqual(manifest["revision"], self.sha)
        self.assertIn("gway_remote/mcp_http.py", manifest["sha256"])
        self.assertIn("gway_remote/agentops_coordination.py", manifest["sha256"])
        self.assertIn("gway_remote/agentops_status_channel.py", manifest["sha256"])
        output = subprocess.check_output(["/usr/bin/python3", "-I",
            str(self.prefix / "current/run.py"), "agentops_status_channel"], text=True)
        self.assertEqual(output.strip(), "pinned-runtime")
        self.assertEqual(release.stat().st_mode & 0o777, 0o755)
        self.assertEqual((release / "gway_remote").stat().st_mode & 0o777, 0o755)
        self.assertFalse((self.prefix / "previous").exists())

    def guarded_switch(self, old, revision):
        token="a"*32
        # Real files and journal; simulate only the private gateway helper.
        frozen=[False]
        def call(prefix,record,operation):
            self.assertEqual(record["token"],token)
            if operation=="freeze":
                frozen[0]=True
            elif operation=="thaw":
                self.assertTrue(frozen[0])
                frozen[0]=False
            elif operation=="owner":
                return {"frozen":frozen[0]}
            else:
                self.assertTrue(frozen[0])
            return {"legacy_rollback_ready":True}
        with patch.object(STAGE,"gate_call",side_effect=call):
            STAGE.transition(self.prefix,"begin",revision,token,previous=old,maintenance_transition=True)
            STAGE.transition(self.prefix,"activate",revision,token)
            STAGE.transition(self.prefix,"finish",revision,token,verified=True)
        self.assertFalse(frozen[0])
        self.assertFalse((self.prefix/STAGE.JOURNAL).exists())

    def test_profile_history_transition_requires_both_sealed_releases(self):
        from datetime import datetime, timezone, timedelta
        from gway_remote.watchtower_exec_transport import RequestLedger
        from gway_remote.watchtower_exec_update_gate import transition_all

        def commit(text):
            pkg = self.source/"gway_remote"
            (pkg/"watchtower_exec_update_gate.py").write_text(text)
            (pkg/"node_exec_contract.py").write_text("PROFILE_PROTOCOL_VERSION = 2\n")
            (pkg/"watchtower_exec_transport.py").write_text("WATCHTOWER_PROFILE_LEDGER_VERSION = 2\n")
            subprocess.run(["git","-C",str(self.source),"add","."],check=True)
            subprocess.run(["git","-C",str(self.source),"-c","user.name=Test",
                "-c","user.email=test@example.invalid","commit","-qam","capability"],check=True)
            return subprocess.check_output(["git","-C",str(self.source),"rev-parse","HEAD"],text=True).strip()

        legacy = STAGE.stage(self.source,self.sha,self.prefix)
        v2 = commit("PROFILE_TRANSITION_CAPABILITY = 2\n")
        STAGE.stage(self.source,v2,self.prefix,stage_only=True)
        v3 = commit("PROFILE_TRANSITION_CAPABILITY = 2\n# next release\n")
        STAGE.stage(self.source,v3,self.prefix,stage_only=True)
        ledger = RequestLedger(self.root/"requests.sqlite3")
        token = "a"*32
        key = "b"*32
        ledger.reserve(request_id=key,node="gway-001",command="true",
            principal="synthetic",host_key_sha256="c"*64,
            expires_at=(datetime.now(timezone.utc)+timedelta(seconds=120)).isoformat(),
            profile="extended")
        ledger.claim_dispatch(key,profile="extended")
        ledger.mark_dispatched(key,confirmed=True)
        ledger.record_result_state(key,"succeeded",profile="extended")
        before=ledger.get(key)
        def call(prefix,record,operation):
            return transition_all(ledger,{},operation,record["token"],
                profile_aware=STAGE.profile_transition(prefix,record))
        with patch.object(STAGE,"gate_call",side_effect=call):
            with self.assertRaisesRegex(RuntimeError,"evidence incomplete"):
                STAGE.transition(self.prefix,"begin",v2,token,previous=self.sha,maintenance_transition=True)
            self.assertEqual((self.prefix/"current").resolve(),legacy)
            self.assertFalse(ledger.transition_owner_status(token)["frozen"])
            # Untouched preparation can be aborted; use isolated fixture pointers
            # to model a pre-profile baseline already at v2.
            (self.prefix/STAGE.JOURNAL).unlink()
            STAGE.switch_pointer(self.prefix,v2)
            STAGE.transition(self.prefix,"begin",v3,token,previous=v2,maintenance_transition=True)
            STAGE.transition(self.prefix,"activate",v3,token)
            STAGE.transition(self.prefix,"rollback",v2,token)
            STAGE.transition(self.prefix,"finish",v2,token,verified=True)
            self.assertFalse(ledger.transition_owner_status(token)["frozen"])
            self.assertEqual(ledger.get(key),before)
            self.assertEqual(ledger.profile_binding(key),{"profile":"extended","seconds":900})
            self.assertFalse(ledger.claim_dispatch(key,profile="extended"))
            self.assertEqual(STAGE.current_revision(self.prefix),v2)
            self.assertIsNone(STAGE.read_journal(self.prefix))

    def test_unit_backup_survives_controller_loss_and_wrong_process_blocks_thaw(self):
        STAGE.stage(self.source,self.sha,self.prefix)
        unit_root=self.root/"units"
        unit_root.mkdir()
        originals={}
        for name in STAGE.UNIT_MODULES:
            originals[name]=("[Service]\n# "+name+"\n").encode()
            (unit_root/name).write_bytes(originals[name])
            (unit_root/name).chmod(0o644)
        token="a"*32
        frozen=[False]
        def call(prefix,record,operation):
            if operation=="freeze":
                frozen[0]=True
            elif operation=="owner":
                return {"frozen":frozen[0]}
            elif operation=="thaw":
                frozen[0]=False
            return {"legacy_rollback_ready":True}
        with patch.object(STAGE,"gate_call",side_effect=call):
            STAGE.transition(self.prefix,"begin",self.sha,token,previous=self.sha,unit_root=unit_root,maintenance_transition=True)
            for name in originals:
                (unit_root/name).write_bytes(b"changed")
            STAGE.transition(self.prefix,"rollback",self.sha,token,unit_root=unit_root)
            self.assertEqual({n:(unit_root/n).read_bytes() for n in originals},originals)
            # Wrong runtime unit bytes cannot be certified even with the
            # caller's attestation. The durable snapshot remains.
            with self.assertRaises((OSError,RuntimeError)):
                STAGE.transition(self.prefix,"finish",self.sha,token,verified=True,unit_root=unit_root)
            self.assertTrue(frozen[0])
            self.assertEqual(STAGE.read_journal(self.prefix)["phase"],"frozen")

    def test_service_launcher_reexec_pins_immutable_process_argv(self):
        # Run the tiny synthetic module, not an installed service.
        module=self.source/"gway_remote/mcp_bearer_gateway.py"
        module.write_text("from pathlib import Path\nif __name__=='__main__':\n print(Path('/proc/self/cmdline').read_bytes().split(bytes(1))[2].decode())\n")
        subprocess.run(["git","-C",str(self.source),"-c","user.name=Test","-c",
                        "user.email=test@example.invalid","commit","-qam","pinned argv"],check=True)
        rev=subprocess.check_output(["git","-C",str(self.source),"rev-parse","HEAD"],text=True).strip()
        release=STAGE.stage(self.source,rev,self.prefix)
        output=subprocess.check_output(["/usr/bin/python3","-I",str(self.prefix/"current/run.py"),
                                        "mcp_bearer_gateway"],text=True,timeout=5)
        self.assertEqual(output.strip(),str(release/"run.py"))

    def test_process_revision_checks_real_proc_identity(self):
        import select
        from types import SimpleNamespace
        for module in STAGE.UNIT_MODULES.values():
            (self.source/"gway_remote"/(module+".py")).write_text(
                "import time\nif __name__=='__main__':\n print('ready',flush=True)\n time.sleep(6)\n")
        subprocess.run(["git","-C",str(self.source),"-c","user.name=Test","-c",
                        "user.email=test@example.invalid","commit","-qam","live fixture"],check=True)
        rev=subprocess.check_output(["git","-C",str(self.source),"rev-parse","HEAD"],text=True).strip()
        STAGE.stage(self.source,rev,self.prefix)
        unit_root=self.root/"units"
        unit_root.mkdir()
        children={}
        try:
            for name,module in STAGE.UNIT_MODULES.items():
                (unit_root/name).write_text("[Service]\n")
                (unit_root/name).chmod(0o644)
                child=subprocess.Popen(["/usr/bin/python3","-I",str(self.prefix/"current/run.py"),
                                       module,"synthetic"],stdout=subprocess.PIPE,text=True)
                children[name]=child
                self.assertTrue(select.select([child.stdout],[],[],3)[0])
                self.assertEqual(child.stdout.readline().strip(),"ready")
            def show(argv,**kwargs):
                self.assertEqual(argv[:2],["/usr/bin/systemctl","show"])
                name=argv[2]
                return SimpleNamespace(stdout="MainPID="+str(children[name].pid)+
                    "\nActiveState=active\nFragmentPath="+str(unit_root/name)+"\n")
            # systemd and account lookups are synthetic; /proc PID, executable,
            # argv, starttime and actual immutable reexec are not mocked.
            with patch.object(STAGE.subprocess,"run",side_effect=show), \
                 patch("pwd.getpwnam",return_value=SimpleNamespace(pw_uid=os.geteuid())):
                STAGE.verify_processes(self.prefix,rev,unit_root)
                with self.assertRaisesRegex(RuntimeError,"revision not proven"):
                    STAGE.verify_processes(self.prefix,"f"*40,unit_root)
        finally:
            for child in children.values():
                child.terminate()
                child.wait(timeout=3)
                child.stdout.close()

    def test_local_convergence_preserves_immutable_releases_and_rollback(self):
        original = STAGE.stage(self.source, self.sha, self.prefix)
        (self.source / "gway_remote/mcp_http.py").write_text("print('candidate')\n")
        subprocess.run(["git", "-C", str(self.source), "-c", "user.name=Test",
                        "-c", "user.email=test@example.invalid", "commit", "-qam", "candidate"], check=True)
        target = subprocess.check_output(["git", "-C", str(self.source), "rev-parse", "HEAD"], text=True).strip()
        candidate = STAGE.stage(self.source, target, self.prefix, stage_only=True)
        actions = []
        def service(action):
            actions.append(action)
            if action == "show":
                inactive = actions[-2:-1] == ["stop"]
                return {"ActiveState": "inactive" if inactive else "active",
                        "MainPID": "0" if inactive else "123", "ControlPID": "0"}
        def verify(prefix, rev, *, legacy=False):
            self.assertEqual(STAGE.current_revision(prefix), rev)
            if rev == target:
                raise RuntimeError("candidate unhealthy")
        with patch.object(STAGE, "local_service", side_effect=service), \
             patch.object(STAGE, "verify_local", side_effect=verify), \
             patch.object(STAGE, "gate_call", side_effect=AssertionError("not a gateway")):
            with self.assertRaisesRegex(RuntimeError, "candidate unhealthy"):
                STAGE.local_converge(self.prefix, target)
        self.assertEqual((self.prefix / "current").resolve(), original)
        self.assertTrue(candidate.exists())
        self.assertIsNone(STAGE.read_journal(self.prefix))
        self.assertEqual(actions.count("stop"), 2)
        with patch.object(STAGE, "local_service", side_effect=service), \
             patch.object(STAGE, "verify_local"):
            STAGE.local_converge(self.prefix, target)
        self.assertEqual((self.prefix / "current").resolve(), candidate)
        self.assertEqual((self.prefix / "previous").resolve(), original)
        self.assertIsNone(STAGE.read_journal(self.prefix))

    def test_abort_prepared_requires_exact_unfrozen_original(self):
        STAGE.stage(self.source, self.sha, self.prefix)
        token = "a" * 32
        unit_root = self.root / "units"
        unit_root.mkdir()
        for name in STAGE.UNIT_MODULES:
            (unit_root / name).write_text("[Service]\n")
            (unit_root / name).chmod(0o644)
        def call(prefix, record, op):
            if op == "freeze":
                raise RuntimeError("blocked by legacy claims")
            return {"frozen": False, "auxiliary": []}
        with patch.object(STAGE, "gate_call", side_effect=call):
            with self.assertRaisesRegex(RuntimeError, "blocked"):
                STAGE.transition(self.prefix, "begin", self.sha, token, previous=self.sha, unit_root=unit_root,maintenance_transition=True)
            with self.assertRaisesRegex(RuntimeError, "untouched owned"):
                STAGE.abort_prepared(self.prefix, self.sha, "b" * 32, unit_root)
            with patch.object(STAGE, "gate_call", return_value={"frozen": True, "auxiliary": []}):
                with self.assertRaisesRegex(RuntimeError, "acquired"):
                    STAGE.abort_prepared(self.prefix, self.sha, token, unit_root)
            self.assertIsNotNone(STAGE.read_journal(self.prefix))
            STAGE.abort_prepared(self.prefix, self.sha, token, unit_root)
        self.assertIsNone(STAGE.read_journal(self.prefix))
        self.assertEqual(STAGE.current_revision(self.prefix), self.sha)

    def test_supersede_prepared_archives_only_proven_untouched_preparation(self):
        original = "a"*40
        failed = "b"*40
        replacement = "c"*40
        self.prefix.mkdir()
        (self.prefix / "current").symlink_to(Path("releases") / original)
        unit_root = self.root / "units"
        unit_root.mkdir()
        for name in STAGE.UNIT_MODULES:
            (unit_root / name).write_text("[Service]\n")
            (unit_root / name).chmod(0o644)
        record = dict(token="d"*32, previous=original, target=failed,
                      digests={original:"e"*64, failed:"e"*64}, phase="prepared",
                      selected=original, units=STAGE.snapshot_units(unit_root), auxiliary=[])
        STAGE.write_journal(self.prefix, record)
        pending = self.prefix / STAGE.JOURNAL
        before = pending.read_bytes()
        with patch.object(STAGE, "verify_release", return_value="e"*64), \
             patch.object(STAGE, "verify_processes") as processes, \
             patch.object(STAGE, "gate_call", return_value={"frozen":False,"auxiliary":[]}) as gate:
            with self.assertRaisesRegex(RuntimeError, "differ"):
                STAGE.supersede_prepared(self.prefix, failed, unit_root)
            gate.return_value = {"frozen":True,"auxiliary":[]}
            with self.assertRaisesRegex(RuntimeError, "acquired"):
                STAGE.supersede_prepared(self.prefix, replacement, unit_root)
            self.assertEqual(pending.read_bytes(), before)
            gate.return_value = {"frozen":False,"auxiliary":[]}
            processes.side_effect = RuntimeError("process mismatch")
            with self.assertRaisesRegex(RuntimeError, "process mismatch"):
                STAGE.supersede_prepared(self.prefix, replacement, unit_root)
            self.assertEqual(pending.read_bytes(), before)
            processes.side_effect = None
            STAGE.supersede_prepared(self.prefix, replacement, unit_root)
            STAGE.supersede_prepared(self.prefix, replacement, unit_root)
        self.assertFalse(pending.exists())
        history = list((self.prefix / ".runtime-preparation-receipts").iterdir())
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0].read_bytes(), before)
        self.assertEqual(history[0].stat().st_mode & 0o777, 0o600)
        self.assertEqual(STAGE.current_revision(self.prefix), original)

    def test_stage_only_retains_original_pointer(self):
        old=STAGE.stage(self.source,self.sha,self.prefix)
        (self.source/"gway_remote/mcp_http.py").write_text("print('new-runtime')\n")
        subprocess.run(["git","-C",str(self.source),"add","."],check=True)
        subprocess.run(["git","-C",str(self.source),"-c","user.name=Test","-c",
                        "user.email=test@example.invalid","commit","-qm","candidate"],check=True)
        sha=subprocess.check_output(["git","-C",str(self.source),"rev-parse","HEAD"],text=True).strip()
        staged=STAGE.stage(self.source,sha,self.prefix,stage_only=True)
        self.assertNotEqual(old,staged)
        self.assertEqual((self.prefix/"current").resolve(),old)
        self.assertFalse((self.prefix/"previous").exists())
        with self.assertRaisesRegex(RuntimeError,"guarded transition"):
            STAGE.stage(self.source,sha,self.prefix)
        self.guarded_switch(self.sha,sha)
        self.assertEqual((self.prefix/"current").resolve(),staged)

    def test_release_journal_recovery_rejects_wrong_token_revision_and_tampering(self):
        first=STAGE.stage(self.source,self.sha,self.prefix)
        (self.source/"gway_remote/mcp_http.py").write_text("print('candidate')\n")
        subprocess.run(["git","-C",str(self.source),"-c","user.name=Test","-c",
                        "user.email=test@example.invalid","commit","-qam","candidate"],check=True)
        revision=subprocess.check_output(["git","-C",str(self.source),"rev-parse","HEAD"],text=True).strip()
        second=STAGE.stage(self.source,revision,self.prefix,stage_only=True)
        token="b"*32
        frozen=[False]
        def call(prefix,record,op):
            if op=="freeze":
                frozen[0]=True
            elif op=="thaw":
                frozen[0]=False
            elif op=="owner":
                return {"frozen":frozen[0]}
            else:
                self.assertTrue(frozen[0])
            return {"legacy_rollback_ready":True}
        with patch.object(STAGE,"gate_call",side_effect=call):
            STAGE.transition(self.prefix,"begin",revision,token,previous=self.sha,maintenance_transition=True)
            self.assertEqual(STAGE.read_journal(self.prefix)["phase"],"frozen")
            with self.assertRaisesRegex(RuntimeError,"ownership mismatch"):
                STAGE.transition(self.prefix,"activate",revision,"c"*32)
            with self.assertRaisesRegex(RuntimeError,"revision mismatch"):
                STAGE.transition(self.prefix,"activate","d"*40,token)
            with self.assertRaisesRegex(RuntimeError,"pending runtime transition"):
                STAGE.stage(self.source,self.sha,self.prefix)
            STAGE.transition(self.prefix,"activate",revision,token)
            self.assertEqual((self.prefix/"current").resolve(),second)
            with self.assertRaisesRegex(RuntimeError,"verified current"):
                STAGE.transition(self.prefix,"finish",self.sha,token,verified=True)
            data=first/"gway_remote/mcp_http.py"
            original=data.read_bytes()
            data.write_bytes(b"modified")
            with self.assertRaisesRegex(ValueError,"digest mismatch"):
                STAGE.transition(self.prefix,"rollback",self.sha,token)
            self.assertTrue(frozen[0])
            data.write_bytes(original)
            STAGE.transition(self.prefix,"rollback",self.sha,token)
            self.assertEqual((self.prefix/"current").resolve(),first)
            # Simulate lost ACK after thaw. Verified journal persists and
            # cannot select a different release or reopen another owner's gate.
            def lost(prefix,record,op):
                result=call(prefix,record,op)
                if op=="thaw":
                    raise OSError("lost thaw acknowledgement")
                return result
            with patch.object(STAGE,"gate_call",side_effect=lost):
                with self.assertRaisesRegex(OSError,"lost thaw"):
                    STAGE.transition(self.prefix,"finish",self.sha,token,verified=True)
            self.assertEqual(STAGE.read_journal(self.prefix)["phase"],"verified")
            self.assertFalse(frozen[0])
            with self.assertRaisesRegex(RuntimeError,"not frozen"):
                STAGE.transition(self.prefix,"activate",revision,token)
            STAGE.transition(self.prefix,"finish",self.sha,token,verified=True)
            self.assertIsNone(STAGE.read_journal(self.prefix))

    def test_lost_freeze_ack_reopens_same_owned_gateway_ledger(self):
        from datetime import datetime,timezone,timedelta
        import sqlite3
        from gway_remote.watchtower_exec_transport import RequestLedger
        STAGE.stage(self.source,self.sha,self.prefix)
        state=self.root/"private-state"
        state.mkdir(mode=0o700)
        ledger=RequestLedger(state/"requests.sqlite3")
        token="e"*32
        key="f"*32
        ledger.reserve(request_id=key,node="gway-001",command="true",
            principal="synthetic",host_key_sha256="a"*64,
            expires_at=(datetime.now(timezone.utc)+timedelta(seconds=120)).isoformat())
        before=ledger.get(key)
        def call(prefix,record,op):
            reopened=RequestLedger(ledger.path)
            if op=="freeze":
                return reopened.freeze_for_legacy_transition(record["token"])
            if op=="status":
                return reopened.transition_status(record["token"])
            if op=="owner":
                return reopened.transition_owner_status(record["token"])
            if op=="thaw":
                reopened.thaw_admission(record["token"])
                return {"thawed":True}
            self.fail(op)
        def lost(prefix,record,op):
            result=call(prefix,record,op)
            if op=="freeze":
                raise OSError("lost freeze acknowledgement")
            return result
        with patch.object(STAGE,"gate_call",side_effect=lost):
            with self.assertRaisesRegex(OSError,"lost freeze"):
                STAGE.transition(self.prefix,"begin",self.sha,token,previous=self.sha,maintenance_transition=True)
        self.assertEqual(STAGE.read_journal(self.prefix)["phase"],"prepared")
        self.assertTrue(ledger.transition_owner_status(token)["frozen"])
        with self.assertRaisesRegex(sqlite3.IntegrityError,"dispatch closed"):
            ledger.claim_dispatch(key)
        with patch.object(STAGE,"gate_call",side_effect=call):
            STAGE.transition(self.prefix,"resume",self.sha,token)
            STAGE.transition(self.prefix,"activate",self.sha,token)
            STAGE.transition(self.prefix,"finish",self.sha,token,verified=True)
        self.assertFalse(ledger.transition_owner_status(token)["frozen"])
        self.assertEqual(ledger.get(key),before)
        self.assertTrue(ledger.claim_dispatch(key))

    def test_busy_auxiliary_refuses_preparation_before_primary_freeze(self):
        STAGE.stage(self.source,self.sha,self.prefix)
        token="e"*32
        with patch.object(STAGE,"gate_call",return_value={
                "frozen":False, "auxiliary":["coordination"],
                "auxiliary_not_ready":["coordination"]}) as call:
            with self.assertRaisesRegex(RuntimeError,"auxiliary preflight blocked: coordination"):
                STAGE.transition(self.prefix,"begin",self.sha,token,previous=self.sha,maintenance_transition=True)
        self.assertEqual(call.call_count,1)
        self.assertEqual(call.call_args.args[2],"owner")
        self.assertIsNone(STAGE.read_journal(self.prefix))
        self.assertEqual(STAGE.current_revision(self.prefix),self.sha)

    def test_confirmed_freeze_rejection_compensates_and_archives(self):
        STAGE.stage(self.source,self.sha,self.prefix)
        unit_root=self.root/"units"
        unit_root.mkdir()
        for name in STAGE.UNIT_MODULES:
            (unit_root/name).write_text("[Service]\n")
            (unit_root/name).chmod(0o644)
        token="e"*32
        names=["coordination","coordination_canary"]
        frozen=[False]
        before=[]
        def call(prefix,record,op):
            self.assertEqual(record["token"],token)
            if op=="owner":
                return {"frozen":frozen[0],"auxiliary":names}
            if op=="freeze":
                before.append((prefix/STAGE.JOURNAL).read_bytes())
                frozen[0]=True
                raise STAGE.GateCallError("watchtower_gate freeze auxiliary_freeze_failed")
            if op=="thaw":
                frozen[0]=False
                return {"thawed":True,"auxiliary":names}
            self.fail(op)
        with patch.object(STAGE,"gate_call",side_effect=call), \
             patch.object(STAGE,"verify_processes") as verify:
            with self.assertRaisesRegex(STAGE.GateCallError,"auxiliary_freeze_failed recovered"):
                STAGE.transition(self.prefix,"begin",self.sha,token,previous=self.sha,unit_root=unit_root,maintenance_transition=True)
            self.assertEqual(verify.call_count,2)
        self.assertFalse(frozen[0])
        self.assertIsNone(STAGE.read_journal(self.prefix))
        receipts=list((self.prefix/".runtime-preparation-receipts").iterdir())
        self.assertEqual(len(receipts),1)
        self.assertEqual(receipts[0].read_bytes(),before[0])
        self.assertEqual(STAGE.current_revision(self.prefix),self.sha)

    def test_unknown_freeze_outcome_or_failed_proof_retains_preparation(self):
        STAGE.stage(self.source,self.sha,self.prefix)
        unit_root=self.root/"units"
        unit_root.mkdir()
        for name in STAGE.UNIT_MODULES:
            (unit_root/name).write_text("[Service]\n")
            (unit_root/name).chmod(0o644)
        token="e"*32
        names=["coordination"]
        owner={"frozen":False,"auxiliary":names}
        with patch.object(STAGE,"gate_call",side_effect=[
                owner,owner,STAGE.GateCallError("watchtower_gate freeze helper_timeout")]) as call, \
             patch.object(STAGE,"verify_processes") as verify:
            with self.assertRaisesRegex(STAGE.GateCallError,"helper_timeout"):
                STAGE.transition(self.prefix,"begin",self.sha,token,previous=self.sha,unit_root=unit_root,maintenance_transition=True)
            self.assertEqual(call.call_count,3)
            verify.assert_not_called()
        pending=self.prefix/STAGE.JOURNAL
        before=pending.read_bytes()
        with patch.object(STAGE,"gate_call") as call, \
             patch.object(STAGE,"verify_processes",side_effect=RuntimeError("identity not proven")):
            with self.assertRaisesRegex(RuntimeError,"untouched owned"):
                STAGE.recover_prepared(self.prefix,self.sha,"a"*32,unit_root)
            with self.assertRaisesRegex(RuntimeError,"identity not proven"):
                STAGE.recover_prepared(self.prefix,self.sha,token,unit_root)
            call.assert_not_called()
        self.assertEqual(pending.read_bytes(),before)
        with patch.object(STAGE,"verify_processes"), \
             patch.object(STAGE,"gate_call",side_effect=[
                 {"frozen":True,"auxiliary":names},
                 STAGE.GateCallError("watchtower_gate thaw owner_mismatch")]):
            with self.assertRaisesRegex(STAGE.GateCallError,"owner_mismatch"):
                STAGE.recover_prepared(self.prefix,self.sha,token,unit_root)
        self.assertEqual(pending.read_bytes(),before)
        with patch.object(STAGE,"verify_processes"), \
             patch.object(STAGE,"gate_call",side_effect=[
                 {"frozen":True,"auxiliary":names},
                 {"thawed":True,"auxiliary":names},
                 owner]):
            STAGE.recover_prepared(self.prefix,self.sha,token,unit_root)
        self.assertIsNone(STAGE.read_journal(self.prefix))
        self.assertEqual(list((self.prefix/".runtime-preparation-receipts").iterdir())[0].read_bytes(),before)

    def test_watchdog_recovers_after_stager_dies_and_helper_exits(self):
        from datetime import datetime, timedelta, timezone
        import hashlib
        import socket
        import sqlite3
        import sys
        import threading
        from types import SimpleNamespace
        from urllib.request import urlopen

        from gway_remote.agentops_coordination import Ledger
        from gway_remote.mcp_bearer import BearerRegistry, BearerVerifier
        from gway_remote.mcp_bearer_gateway import make_server
        from gway_remote.watchtower_exec_auth import AuthorizedExecution
        from gway_remote.watchtower_exec_transport import DormantRelay, RequestLedger
        from gway_remote.watchtower_exec_update_gate import transition_all
        from tests.helpers.mcp_http import bearer_post, mcp_call

        state = self.root / "state"
        state.mkdir(mode=0o700)
        ledger = RequestLedger(state / "requests.sqlite3")
        auxiliary = Ledger(state / "coord.sqlite3", epoch="e"*32, members=["gway-001"])
        auxiliary.initialize(["a"*64])
        auxiliary.transition_gate("owner", "e"*32)
        historical = "1"*32
        expiry = (datetime.now(timezone.utc) + timedelta(seconds=120)).isoformat()
        ledger.reserve(request_id=historical, node="gway-001", command="true",
                       principal="synthetic", host_key_sha256="b"*64, expires_at=expiry)
        self.assertTrue(ledger.claim_dispatch(historical))
        ledger.mark_dispatched(historical, confirmed=True)
        ledger.record_result_state(historical, "succeeded")
        old_result = ledger.get(historical)
        with sqlite3.connect(auxiliary.path) as db:
            old_coordination = db.execute("SELECT * FROM reservations").fetchall()

        unit_root = self.root / "units"
        unit_root.mkdir()
        for name in STAGE.UNIT_MODULES:
            (unit_root / name).write_text("[Service]\n")
            (unit_root / name).chmod(0o644)
        deploy_lock = self.root / ".local/state/gway-remote/deploy.lock"
        deploy_lock.parent.mkdir(parents=True)
        deploy_lock.touch(mode=0o600)
        operator = SimpleNamespace(pw_dir=str(self.root), pw_uid=os.getuid())
        token = "e"*32

        # The helper holds the inherited runtime lock while its freeze
        # acknowledgement is deliberately withheld on the fixture socket.
        endpoint = self.root / "gate.sock"
        probe = self.root / "fixture_gate.py"
        probe.write_text(f"""
import json
import socket
import sys
sys.path.insert(0, {str(ROOT)!r})
from gway_remote.agentops_coordination import Ledger
from gway_remote.watchtower_exec_transport import RequestLedger
from gway_remote.watchtower_exec_update_gate import transition_all
op, token = sys.argv[1], sys.stdin.read()
primary = RequestLedger({str(ledger.path)!r})
coordination = Ledger({str(auxiliary.path)!r}, epoch="e"*32, members=["gway-001"])
report = transition_all(primary, {{"coordination": coordination}}, op, token)
if op == "freeze":
    with socket.socket(socket.AF_UNIX) as control:
        control.connect({str(endpoint)!r})
        control.sendall(b"frozen")
        control.recv(1)
print(json.dumps(report))
""")
        gate = self.source / "gway_remote/watchtower_exec_update_gate.py"
        gate.write_text("# distinct fixture target\n")
        subprocess.run(["git", "add", "."], cwd=self.source, check=True)
        subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                        "commit", "-qm", "test gate"], cwd=self.source, check=True)
        target = subprocess.check_output(["git", "rev-parse", "HEAD"],
                                         cwd=self.source, text=True).strip()
        STAGE.stage(self.source, self.sha, self.prefix)
        STAGE.stage(self.source, target, self.prefix, stage_only=True)

        driver = f"""
import fcntl
import importlib.util
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
spec = importlib.util.spec_from_file_location("stage", {str(ROOT / 'scripts/stage-mcp-runtime.py')!r})
stage = importlib.util.module_from_spec(spec)
spec.loader.exec_module(stage)
run = subprocess.run

def fixture_identity(argv, **kwargs):
    # Keep the setpriv exec and inherited lock with the synthetic ledger
    # and the test runner's identity.
    assert argv[0] == "/usr/bin/setpriv"
    assert kwargs["input"] and kwargs["input"] not in argv
    result = run([argv[0], "--no-new-privs", *argv[5:8], {str(probe)!r}, *argv[11:]], **kwargs)
    if result.returncode:
        raise AssertionError(result.stderr)
    return result

with open({str(deploy_lock)!r}, "rb") as deploy:
    fcntl.flock(deploy, fcntl.LOCK_EX)
    with patch.object(stage.pwd, "getpwnam", return_value=SimpleNamespace(pw_uid=1000, pw_gid=1000)), \
         patch.object(stage.subprocess, "run", side_effect=fixture_identity):
        stage.transition(Path({str(self.prefix)!r}), "begin", {target!r}, {token!r},
                         previous={self.sha!r}, unit_root=Path({str(unit_root)!r}),
                         maintenance_transition=True)
"""
        with socket.socket(socket.AF_UNIX) as control:
            control.bind(str(endpoint))
            control.listen()
            control.settimeout(20)
            with subprocess.Popen([sys.executable, "-c", driver], stdout=subprocess.DEVNULL,
                                  stderr=subprocess.PIPE, text=True) as stager:
                try:
                    try:
                        helper, _ = control.accept()
                    except TimeoutError:
                        stager.kill()
                        _, diagnostic = stager.communicate(timeout=5)
                        self.fail(diagnostic or "fixture helper did not acquire its fences")
                    with helper:
                        helper.settimeout(5)
                        self.assertEqual(helper.recv(6), b"frozen")
                        pending = self.prefix / STAGE.JOURNAL
                        journal = pending.read_bytes()
                        with self.assertRaises(BlockingIOError):
                            STAGE.watchdog_recover_prepared(self.prefix, unit_root, operator)
                        stager.kill()
                        stager.wait(timeout=5)
                        with self.assertRaises(BlockingIOError):
                            STAGE.watchdog_recover_prepared(self.prefix, unit_root, operator)
                        self.assertEqual(pending.read_bytes(), journal)
                        with self.assertRaisesRegex(sqlite3.IntegrityError, "admission closed"):
                            ledger.reserve(request_id="2"*32, node="gway-001", command="true",
                                           principal="synthetic", host_key_sha256="b"*64, expires_at=expiry)
                        helper.sendall(b"x")
                finally:
                    if stager.poll() is None:
                        stager.kill()
                    stager.wait(timeout=5)
            # Wait for the orphaned helper to release its inherited lock.
            subprocess.run(["flock", "-x", str(self.prefix / STAGE.LOCK), "true"],
                           check=True, timeout=5)

        def gate_call(prefix, record, operation):
            return transition_all(ledger, {"coordination": auxiliary}, operation, record["token"])

        with patch.object(STAGE, "verify_processes", side_effect=RuntimeError("wrong process")), \
             patch.object(STAGE, "gate_call", side_effect=gate_call) as gate:
            with self.assertRaisesRegex(RuntimeError, "wrong process"):
                STAGE.watchdog_recover_prepared(self.prefix, unit_root, operator)
            gate.assert_not_called()
        self.assertEqual(pending.read_bytes(), journal)
        with patch.object(STAGE, "verify_processes"), patch.object(STAGE, "gate_call", side_effect=gate_call):
            self.assertTrue(STAGE.watchdog_recover_prepared(self.prefix, unit_root, operator))
            self.assertFalse(STAGE.watchdog_recover_prepared(self.prefix, unit_root, operator))
        self.assertEqual(STAGE.current_revision(self.prefix), self.sha)
        self.assertFalse(pending.exists())
        digest = hashlib.sha256(journal).hexdigest()
        self.assertEqual((self.prefix / ".runtime-preparation-receipts" / (digest + ".json")).read_bytes(), journal)
        self.assertFalse(gate_call(self.prefix, {"token": token}, "owner")["frozen"])
        self.assertEqual(ledger.get(historical), old_result)
        with sqlite3.connect(auxiliary.path) as db:
            self.assertEqual(db.execute("SELECT * FROM reservations").fetchall(), old_coordination)

        results = {}

        def invoke(request):
            self.assertEqual(request["node"], "gway-001")
            request_id = request["request_id"]
            if request["operation"] == "submit":
                self.assertEqual(request["command"], "/usr/bin/true")
                results[request_id] = subprocess.run(["/usr/bin/true"], check=True, timeout=5)
                return {"status": "accepted"}
            self.assertEqual(request["operation"], "result")
            return {"status": "succeeded", "exit_code": results[request_id].returncode,
                    "request_id": request_id, "node": request["node"]}

        transport = SimpleNamespace(node=SimpleNamespace(node="gway-001", host_key_sha256="b"*64,
                                    wireguard_address="192.0.2.1"), invoke=invoke)
        inventory = {"nodes": [dict(node="gway-001", registered=True, identity_verified=True,
                                   execute_eligible=True, reachable="reachable", address="192.0.2.1")]}
        execution = AuthorizedExecution(ledger, None, DormantRelay(ledger, transport, enabled=True), enabled=True)
        registry = BearerRegistry(state / "credentials.sqlite3")
        parent = registry.issue(scope="gway:execute", operator_approved=True)
        bearer = registry.issue(scope="gway:execute", parent_id=parent.split("_", 2)[1])
        with patch("gway_remote.watchtower_exec_auth.node_registry_inventory.load", return_value=inventory), \
             make_server(("127.0.0.1", 0), BearerVerifier(registry.path),
                         "http://127.0.0.1:19011/mcp", "fixture", execution=execution) as gateway:
            thread = threading.Thread(target=gateway.serve_forever, daemon=True)
            thread.start()
            try:
                request_id = "3"*32
                request = bearer_post(f"http://127.0.0.1:{gateway.server_port}/mcp",
                                      mcp_call("node_exec", {"node": "gway-001", "command": "/usr/bin/true",
                                                            "request_id": request_id}), bearer)
                with urlopen(request, timeout=5) as response:
                    result = json.load(response)
                receipt = json.loads(result["result"]["content"][0]["text"])
                self.assertEqual(receipt["status"], "succeeded")
                self.assertEqual(receipt["exit_code"], 0)
                self.assertEqual(ledger.get(request_id)["state"], "succeeded")
            finally:
                gateway.shutdown()
                thread.join(timeout=5)

    def test_partial_freeze_cannot_omit_original_auxiliary_ledger(self):
        STAGE.stage(self.source,self.sha,self.prefix)
        token="e"*32
        names=["coordination"]
        frozen=[False]
        def call(prefix,record,op):
            if op=="owner":
                return {"frozen":frozen[0],"auxiliary":names[:]}
            if op=="freeze":
                frozen[0]=True
                raise OSError("lost auxiliary freeze")
            self.fail(op)
        with patch.object(STAGE,"gate_call",side_effect=call):
            with self.assertRaisesRegex(OSError,"lost auxiliary freeze"):
                STAGE.transition(self.prefix,"begin",self.sha,token,previous=self.sha,maintenance_transition=True)
            self.assertEqual(STAGE.read_journal(self.prefix)["auxiliary"],names)
            names.clear()
            with self.assertRaisesRegex(RuntimeError,"membership changed"):
                STAGE.transition(self.prefix,"resume",self.sha,token)
        self.assertTrue(frozen[0])

    def test_missing_pointer_with_previous_history_refuses_bootstrap(self):
        release=STAGE.stage(self.source,self.sha,self.prefix)
        (self.prefix/"previous").symlink_to(Path("releases")/self.sha)
        (self.prefix/"current").unlink()
        with self.assertRaisesRegex(RuntimeError,"retained history"):
            STAGE.stage(self.source,self.sha,self.prefix)
        self.assertEqual((self.prefix/"previous").resolve(),release)
        self.assertFalse((self.prefix/"current").exists())

    def test_repeated_stage_preserves_release_and_rejects_tampering(self):
        release = STAGE.stage(self.source, self.sha, self.prefix)
        STAGE.stage(self.source, self.sha, self.prefix)
        self.assertFalse((self.prefix / "previous").exists())
        (release / "gway_remote/mcp_http.py").write_text("tampered\n")
        with self.assertRaisesRegex(ValueError, "immutable release differs"):
            STAGE.stage(self.source, self.sha, self.prefix)
        self.assertEqual((self.prefix / "current").resolve(), release)

    def test_rejects_writable_existing_code_without_switching_release(self):
        release = STAGE.stage(self.source, self.sha, self.prefix)
        (release / "gway_remote/mcp_http.py").chmod(0o666)
        with self.assertRaisesRegex(ValueError, "immutable release differs"):
            STAGE.stage(self.source, self.sha, self.prefix)
        self.assertEqual((self.prefix / "current").resolve(), release)

    def test_rejects_unsafe_existing_root_without_changing_permissions(self):
        self.prefix.mkdir(mode=0o755)
        self.prefix.chmod(0o777)
        with self.assertRaisesRegex(ValueError, "not group/world writable"):
            STAGE.stage(self.source, self.sha, self.prefix)
        self.assertEqual(self.prefix.stat().st_mode & 0o777, 0o777)
        self.assertFalse((self.prefix / "current").exists())

    def test_rejects_root_owned_by_another_identity(self):
        self.prefix.mkdir(mode=0o755)
        with patch.object(STAGE.os, "geteuid", return_value=os.geteuid() + 1):
            with self.assertRaisesRegex(ValueError, "owned by the installer"):
                STAGE.stage(self.source, self.sha, self.prefix)
        self.assertFalse((self.prefix / "releases").exists())

    def test_rejects_symlink_ancestor_without_writing_target(self):
        real = self.root / "real"
        real.mkdir()
        alias = self.root / "alias"
        alias.symlink_to(real, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "ancestors must not be symlinks"):
            STAGE.stage(self.source, self.sha, alias / "mcp")
        self.assertFalse((real / "mcp").exists())

    def test_requires_exact_commit_before_creating_destination(self):
        for revision in ("main", "HEAD", self.sha[:12], "--help"):
            with self.subTest(revision=revision), self.assertRaises(ValueError):
                STAGE.stage(self.source, revision, self.prefix)
        self.assertFalse(self.prefix.exists())

    def test_second_release_retains_previous_for_rollback(self):
        first = STAGE.stage(self.source, self.sha, self.prefix)
        (self.source / "gway_remote/mcp_http.py").write_text("print('second')\n")
        subprocess.run(["git", "-C", str(self.source), "-c", "user.name=Test", "-c",
                        "user.email=test@example.invalid", "commit", "-qam", "second"], check=True)
        second_sha = subprocess.check_output(["git", "-C", str(self.source), "rev-parse", "HEAD"], text=True).strip()
        second = STAGE.stage(self.source, second_sha, self.prefix,stage_only=True)
        self.guarded_switch(self.sha,second_sha)
        self.assertEqual((self.prefix / "current").resolve(), second)
        self.assertEqual((self.prefix / "previous").resolve(), first)
        STAGE.stage(self.source, second_sha, self.prefix)
        self.assertEqual((self.prefix / "previous").resolve(), first)


class LocalMCPStartupTests(unittest.TestCase):
    revision = "a" * 40
    prefix = Path("/opt/gway-mcp")
    alias = b"/opt/gway-mcp/current/run.py"
    expected = b"/opt/gway-mcp/releases/" + b"a" * 40 + b"/run.py"
    wrong = b"/opt/gway-mcp/releases/" + b"b" * 40 + b"/run.py"

    def setUp(self):
        from types import SimpleNamespace
        from urllib.error import HTTPError

        self.now = 0.0
        self.proc = Mock()
        self.proc.stat.return_value.st_uid = 1234
        self.cmdline = Mock()
        self.procstat = Mock()
        self.procstat.read_text.return_value = "(python) " + " ".join(["0"] * 20)
        self.proc.__truediv__ = Mock(side_effect={"stat": self.procstat,
                                                 "cmdline": self.cmdline}.__getitem__)
        root = Mock()
        root.__truediv__ = Mock(return_value=self.proc)
        self.opener = Mock()
        self.opener.open.side_effect = HTTPError(
            "http://127.0.0.1:8770/mcp", 401, "Unauthorized", {}, None)
        for p in (
            patch.object(STAGE, "Path", return_value=root),
            patch.object(STAGE, "local_service", return_value={"ActiveState": "active", "MainPID": "42"}),
            patch.object(STAGE, "current_revision", return_value=self.revision),
            patch("pwd.getpwnam", return_value=SimpleNamespace(pw_uid=1234)),
            patch("urllib.request.build_opener", return_value=self.opener),
            patch("time.monotonic", side_effect=lambda: self.now),
            patch("time.sleep", side_effect=self.advance),
        ):
            p.start()
            self.addCleanup(p.stop)

    def advance(self, seconds):
        self.now += seconds

    @staticmethod
    def argv(launcher):
        return b"\0".join((b"/usr/bin/python3", b"-I", launcher, b"mcp_http")) + b"\0"

    def test_waits_only_until_the_same_process_pins_the_release(self):
        self.cmdline.read_bytes.side_effect = [self.argv(self.alias), self.argv(self.expected)]
        STAGE.verify_local(self.prefix, self.revision)
        self.assertAlmostEqual(self.now, 0.05)
        self.opener.open.assert_called_once_with("http://127.0.0.1:8770/mcp", timeout=2)

    def test_waits_for_command_line_before_first_exec_and_alias_pin(self):
        self.cmdline.read_bytes.side_effect = [
            b"", b"(systemd)\0", self.argv(self.alias), self.argv(self.expected),
        ]
        STAGE.verify_local(self.prefix, self.revision)
        self.assertAlmostEqual(self.now, 0.15)
        self.opener.open.assert_called_once()

    def test_persistent_unrecognized_command_line_times_out(self):
        self.cmdline.read_bytes.return_value = b"(systemd)\0"
        with self.assertRaisesRegex(RuntimeError, "did not pin"):
            STAGE.verify_local(self.prefix, self.revision)
        self.assertAlmostEqual(self.now, 3.0)
        self.opener.open.assert_not_called()

    def test_wrong_owner_is_rejected_immediately_even_while_starting(self):
        self.proc.stat.return_value.st_uid = 5678
        self.cmdline.read_bytes.return_value = b""
        with self.assertRaisesRegex(RuntimeError, "owner does not match"):
            STAGE.verify_local(self.prefix, self.revision)
        self.assertEqual(self.now, 0)
        self.opener.open.assert_not_called()

    def test_pinned_launcher_needs_no_wait(self):
        self.cmdline.read_bytes.return_value = self.argv(self.expected)
        STAGE.verify_local(self.prefix, self.revision)
        self.assertEqual(self.now, 0)
        self.opener.open.assert_called_once()

    def test_unpinned_alias_times_out_without_http_acceptance(self):
        self.cmdline.read_bytes.return_value = self.argv(self.alias)
        with self.assertRaisesRegex(RuntimeError, "did not pin"):
            STAGE.verify_local(self.prefix, self.revision)
        self.assertAlmostEqual(self.now, 3.0)
        self.opener.open.assert_not_called()

    def test_wrong_revision_fails_immediately(self):
        self.cmdline.read_bytes.return_value = self.argv(self.wrong)
        with self.assertRaisesRegex(RuntimeError, "revision not proven"):
            STAGE.verify_local(self.prefix, self.revision)
        self.assertEqual(self.now, 0)
        self.opener.open.assert_not_called()

    def test_reused_pid_cannot_satisfy_startup_proof(self):
        self.cmdline.read_bytes.side_effect = [self.argv(self.alias), self.argv(self.expected)]
        self.procstat.read_text.side_effect = ["(python) " + "0 " * 20] * 2 + [
            "(python) " + "0 " * 19 + "1"]
        with self.assertRaisesRegex(RuntimeError, "process changed"):
            STAGE.verify_local(self.prefix, self.revision)
        self.opener.open.assert_not_called()

    def test_legacy_rollback_keeps_existing_alias_behavior(self):
        self.cmdline.read_bytes.return_value = self.argv(self.alias)
        STAGE.verify_local(self.prefix, self.revision, legacy=True)
        self.assertEqual(self.now, 0)
        self.opener.open.assert_called_once()
