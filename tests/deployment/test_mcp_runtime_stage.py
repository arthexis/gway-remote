"""Pinned standalone MCP runtime packaging, without root or service actions."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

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
            STAGE.transition(self.prefix,"begin",revision,token,previous=old)
            STAGE.transition(self.prefix,"activate",revision,token)
            STAGE.transition(self.prefix,"finish",revision,token,verified=True)
        self.assertFalse(frozen[0])
        self.assertFalse((self.prefix/STAGE.JOURNAL).exists())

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
            STAGE.transition(self.prefix,"begin",revision,token,previous=self.sha)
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
