"""Real physical directory exchanges, journal recovery, both archive adapters.

No installed root, service, gate, or ledger is touched. The gate callbacks
are synthetic; actual process quiescence must be implemented by the callers.
"""
import importlib.util
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS=Path(__file__).resolve().parents[2]/"scripts"
def load(name,file):
    spec=importlib.util.spec_from_file_location(name,SCRIPTS/file)
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

slots=load("release_slots","release_slots.py")
node=load("node_installer","install-package-archive.py")
watch=load("watchtower_stager","stage-mcp-runtime.py")


class PhysicalSlots981(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.store=slots.Slots(self.root)
        self.frozen=True

    def stage(self,digit):
        return self.store.stage(digit*40,lambda p:(p/"code").write_text(digit))

    def select(self,token,candidate=True):
        return self.store.select(token,candidate=candidate,quiescent=lambda t:self.frozen)

    def finish(self,token,revision):
        return self.store.finish(token,verified=lambda r:r["revision"]==revision,
                                 retired_unused=lambda t:self.frozen)

    def update(self,digit):
        self.stage(digit)
        token=digit*32
        self.store.prepare(token)
        self.select(token)
        self.finish(token,digit*40)

    def assert_layout(self,current,previous=None):
        self.assertEqual((self.root/"current/code").read_text(),current)
        self.assertFalse((self.root/"current").is_symlink())
        if previous is None:
            self.assertFalse((self.root/"previous").exists())
        else:
            self.assertEqual((self.root/"previous/code").read_text(),previous)
            self.assertFalse((self.root/"previous").is_symlink())
        self.assertFalse((self.root/slots.STAGING).exists())
        self.assertFalse((self.root/slots.JOURNAL).exists())
        self.assertEqual({p.name for p in self.root.iterdir() if p.is_dir()},
                         {"current"}|({"previous"} if previous is not None else set()))

    def test_three_updates_and_explicit_rollback_leave_two_directories(self):
        self.update("1")
        self.assert_layout("1")
        self.update("2")
        self.assert_layout("2","1")
        self.update("3")
        self.assert_layout("3","2")
        token="4"*32
        self.store.prepare(token,rollback=True)
        self.select(token)
        self.finish(token,"2"*40)
        self.assert_layout("2","3")

    def test_failed_candidate_preserves_both_original_slots(self):
        self.update("1")
        self.update("2")
        self.stage("3")
        token="3"*32
        self.store.prepare(token)
        self.select(token)
        self.assertEqual((self.root/"previous/code").read_text(),"1")
        with self.assertRaisesRegex(RuntimeError,"not verified"):
            self.finish(token,"2"*40)
        self.select(token,False)
        self.finish(token,"2"*40)
        self.assert_layout("2","1")

    def test_wrong_token_and_missing_gate_cannot_exchange(self):
        self.update("1")
        self.stage("2")
        self.store.prepare("2"*32)
        with self.assertRaisesRegex(RuntimeError,"ownership"):
            self.select("3"*32)
        self.frozen=False
        with self.assertRaisesRegex(RuntimeError,"quiescence"):
            self.select("2"*32)
        self.assertEqual((self.root/"current/code").read_text(),"1")

    def test_tampered_candidate_and_legacy_symlink_refused(self):
        self.update("1")
        self.stage("2")
        self.store.prepare("2"*32)
        (self.root/slots.STAGING/"code").write_text("tampered")
        with self.assertRaisesRegex(ValueError,"manifest mismatch"):
            self.select("2"*32)
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            (root/"releases").mkdir()
            (root/"current").symlink_to("releases")
            with self.assertRaises(PermissionError):
                slots.Slots(root).stage("1"*40,lambda p:None)
            self.assertTrue((root/"current").is_symlink())

    def test_lost_exchange_ack_recovers_by_manifest_not_blind_swap(self):
        self.update("1")
        self.update("2")
        self.stage("3")
        token="3"*32
        self.store.prepare(token)
        real=slots.exchange
        def lost(a,b):
            real(a,b)
            raise OSError("lost exchange acknowledgement")
        with patch.object(slots,"exchange",side_effect=lost):
            with self.assertRaisesRegex(OSError,"lost exchange"):
                self.select(token)
        self.assertEqual((self.root/"current/code").read_text(),"3")
        self.store=slots.Slots(self.root)
        self.select(token)
        self.finish(token,"3"*40)
        self.assert_layout("3","2")

    def test_interrupted_retired_cleanup_resumes_without_touching_slots(self):
        self.update("1")
        self.update("2")
        self.stage("3")
        token="3"*32
        self.store.prepare(token)
        self.select(token)
        def partial(path):
            (path/"code").unlink()
            raise OSError("interrupted cleanup")
        with patch.object(slots.shutil,"rmtree",side_effect=partial):
            with self.assertRaisesRegex(OSError,"interrupted cleanup"):
                self.finish(token,"3"*40)
        self.assertEqual(self.store.journal()["phase"],"committed")
        self.store=slots.Slots(self.root)
        self.finish(token,"3"*40)
        self.assert_layout("3","2")

    def test_real_sigkill_after_exchange_preserves_recoverable_layout(self):
        self.update("1")
        self.stage("2")
        token="2"*32
        self.store.prepare(token)
        script="""
import sys,os,signal,importlib.util
from pathlib import Path
spec=importlib.util.spec_from_file_location('slots',sys.argv[1])
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
real=m.exchange
def interrupted(a,b):
    real(a,b)
    os.kill(os.getpid(),signal.SIGKILL)
m.exchange=interrupted
m.Slots(Path(sys.argv[2])).select(sys.argv[3],candidate=True,quiescent=lambda t:True)
"""
        child=subprocess.run([sys.executable,"-c",script,str(SCRIPTS/"release_slots.py"),
                              str(self.root),token],timeout=5)
        self.assertEqual(child.returncode,-signal.SIGKILL)
        self.store=slots.Slots(self.root)
        self.select(token)
        self.finish(token,"2"*40)
        self.assert_layout("2","1")

    def test_sqlite_fences_survive_real_slot_swap(self):
        import sqlite3
        from gway_remote.node_exec_worker import Jobs
        from gway_remote.watchtower_exec_transport import RequestLedger
        state=self.root/"state"
        state.mkdir(mode=0o700)
        jobs=Jobs(state/"jobs.sqlite3",max_active=1)
        gateway=RequestLedger(state/"requests.sqlite3")
        self.update("1")
        self.stage("2")
        token="2"*32
        self.store.prepare(token)
        jobs.freeze_admission(token)
        gateway.freeze_for_legacy_transition(token)
        def gated(t):
            return (jobs.identity_transition_status(t)["empty_identity_ledger"]
                    and gateway.transition_status(t)["legacy_rollback_ready"])
        self.store.select(token,candidate=True,quiescent=gated)
        with jobs.connection() as db:
            with self.assertRaisesRegex(sqlite3.IntegrityError,"admission closed"):
                db.execute("INSERT INTO jobs(id,node,command,status,created_at) VALUES ('x','gway-001','true','queued','now')")
        with gateway.connection() as db:
            with self.assertRaisesRegex(sqlite3.IntegrityError,"gateway admission closed"):
                db.execute("INSERT INTO requests(request_id) VALUES (?)",("f"*32,))
        self.store.finish(token,verified=lambda r:r["revision"]=="2"*40,retired_unused=gated)
        self.assertTrue(gated(token))
        jobs.thaw_admission(token)
        gateway.thaw_admission(token)
        self.assertEqual((self.root/"current/code").read_text(),"2")
        self.assertEqual((self.root/"previous/code").read_text(),"1")
        self.assertTrue((state/"jobs.sqlite3").exists())
        self.assertTrue((state/"requests.sqlite3").exists())

    def test_both_archive_adapters_stage_and_rotate_without_commit_dirs(self):
        source=self.root/"source"
        source.mkdir()
        package=source/"gway_remote"
        package.mkdir()
        for name in ("__init__","__main__","node_exec_worker","mcp_http",
                     "mcp_bearer_gateway","mcp_link_http","periodic_execution_health",
                     "agentops_coordination","agentops_status_channel"):
            (package/(name+".py")).write_text("value=1\n")
        units=source/"deploy/mcp-bearer"
        units.mkdir(parents=True)
        (units/"test.service").write_text("[Service]\n")
        subprocess.run(["git","init","-q",str(source)],check=True)
        roots={name:self.root/name for name in ("node","watch")}
        for root in roots.values():
            root.mkdir()
        for digit in ("1","2","3"):
            (package/"__main__.py").write_text("value="+digit+"\n")
            subprocess.run(["git","-C",str(source),"add","."],check=True)
            subprocess.run(["git","-C",str(source),"-c","user.name=Test","-c",
                "user.email=test@example.invalid","commit","-qm",digit],check=True)
            revision=subprocess.check_output(["git","-C",str(source),"rev-parse","HEAD"],text=True).strip()
            for name,root in roots.items():
                identity=node.stage_slot_candidate(source,root) if name=="node" else watch.stage_slot_candidate(source,revision,root)
                self.assertEqual(identity["revision"],revision)
                store=slots.Slots(root)
                token=digit*32
                store.prepare(token)
                store.select(token,candidate=True,quiescent=lambda t:True)
                store.finish(token,verified=lambda r:r==identity,retired_unused=lambda t:True)
                self.assertEqual({p.name for p in root.iterdir() if p.is_dir()},
                                 {"current"}|({"previous"} if digit!="1" else set()))
                self.assertEqual((root/"current/gway_remote/__main__.py").read_text(),"value="+digit+"\n")
        # Physical Watchtower launcher carries an exact revision argument,
        # independent of the fixed current path, in real /proc cmdline.
        runtime=roots["watch"]
        module=package/"mcp_bearer_gateway.py"
        module.write_text("from pathlib import Path\nif __name__=='__main__':\n print(Path('/proc/self/cmdline').read_bytes().split(bytes(1))[3:5])\n")
        subprocess.run(["git","-C",str(source),"add","."],check=True)
        subprocess.run(["git","-C",str(source),"-c","user.name=Test","-c",
            "user.email=test@example.invalid","commit","-qm","marker"],check=True)
        revision=subprocess.check_output(["git","-C",str(source),"rev-parse","HEAD"],text=True).strip()
        identity=watch.stage_slot_candidate(source,revision,runtime)
        store=slots.Slots(runtime)
        store.prepare("5"*32)
        store.select("5"*32,candidate=True,quiescent=lambda t:True)
        output=subprocess.check_output(["/usr/bin/python3","-I",str(runtime/"current/run.py"),
                                      "mcp_bearer_gateway"],text=True,timeout=5)
        self.assertIn("--gway-release",output)
        self.assertIn(revision,output)
        store.finish("5"*32,verified=lambda r:r==identity,retired_unused=lambda t:True)
        # New and old activation paths must never accidentally mix.
        with self.assertRaisesRegex(RuntimeError,"slot-aware activation"):
            node.install(source,roots["node"],expected_uid=os.geteuid())
        with self.assertRaisesRegex(RuntimeError,"slot-aware activation"):
            watch.stage(source,revision,roots["watch"])
        legacy=self.root/"legacy"
        legacy.mkdir()
        (legacy/".package-releases").mkdir()
        (legacy/".package-releases/keep").write_text("preserve")
        with self.assertRaisesRegex(RuntimeError,"authorized migration"):
            node.stage_slot_candidate(source,legacy)
        self.assertEqual((legacy/".package-releases/keep").read_text(),"preserve")
