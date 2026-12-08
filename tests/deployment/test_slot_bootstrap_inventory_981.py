"""Bootstrap and managed inventory acceptance on disposable roots."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS=Path(__file__).resolve().parents[2]/"scripts"
sys.path.insert(0,str(SCRIPTS))
def load(name,file):
    spec=importlib.util.spec_from_file_location(name,SCRIPTS/file)
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
try:
    c=load("slot_convergence","converge-release-slots.py")
    p=load("slot_inventory","provision-slot-consumers.py")
finally:
    sys.path.remove(str(SCRIPTS))


class Bootstrap981(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.source=self.root/"source"
        self.source.mkdir()
        pkg=self.source/"gway_remote"
        pkg.mkdir()
        for name in ("__init__","__main__","node_exec_worker","mcp_http",
                     "mcp_bearer_gateway","mcp_link_http","periodic_execution_health",
                     "agentops_coordination","agentops_status_channel"):
            (pkg/(name+".py")).write_text("value=1\n")
        units=self.source/"deploy/mcp-bearer"
        units.mkdir(parents=True)
        (units/"test.service").write_text("[Service]\n")
        subprocess.run(["git","init","-q",str(self.source)],check=True)
        subprocess.run(["git","-C",str(self.source),"add","."],check=True)
        subprocess.run(["git","-C",str(self.source),"-c","user.name=Test","-c",
                        "user.email=test@example.invalid","commit","-qm","fixture"],check=True)
        self.rev=subprocess.check_output(["git","-C",str(self.source),"rev-parse","HEAD"],text=True).strip()
        self.install=self.root/"install"
        self.install.mkdir()
        lock=self.install/c.m.ENTRY_LOCK
        lock.touch()
        lock.chmod(0o644)
        (self.install/c.m.INVENTORY).write_text(json.dumps({"version":1,"units":[],"entrypoints":[]}))
        for name,value in (("require_independent",None),("stop_consumers",True),
                           ("require_quiescence",True),("restore_consumers",None)):
            patcher=patch.object(c.m,name,return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_both_fresh_bootstraps_no_commit_dirs(self):
        for kind in ("node","watchtower"):
            with self.subTest(kind=kind):
                root=self.install/kind
                root.mkdir()
                for name in (c.m.ENTRY_LOCK,c.m.INVENTORY):
                    (root/name).write_bytes((self.install/name).read_bytes())
                    (root/name).chmod(0o644)
                report=c.converge(root,self.source,kind,self.rev)
                self.assertTrue(report["changed"])
                self.assertFalse((root/"current").is_symlink())
                self.assertEqual(c.s.inspect(root/"current")["revision"],self.rev)
                self.assertFalse((root/"previous").exists())
                self.assertFalse((root/"releases").exists())
                self.assertFalse((root/".package-releases").exists())
                self.assertFalse((root/c.BOOT).exists())
                self.assertFalse(c.converge(root,self.source,kind,self.rev)["changed"])
                if kind=="node":
                    self.assertEqual(os.readlink(root/"gway_remote"),"current/gway_remote")

    def test_bootstrap_lost_finish_ack_recovers(self):
        original=c.s.Slots.finish
        def lost(store,*args,**kwargs):
            original(store,*args,**kwargs)
            raise OSError("lost finalization")
        with patch.object(c.s.Slots,"finish",new=lost):
            with self.assertRaisesRegex(OSError,"lost finalization"):
                c.bootstrap(self.install,self.source,"node",self.rev)
        self.assertTrue((self.install/c.BOOT).exists())
        self.assertFalse((self.install/c.s.JOURNAL).exists())
        self.assertTrue(c.bootstrap(self.install,self.source,"node",self.rev)["changed"])
        self.assertFalse((self.install/c.BOOT).exists())

    def test_legacy_history_is_not_bootstrap(self):
        old=self.install/".package-releases"
        old.mkdir()
        (old/"retain").write_text("original")
        with self.assertRaisesRegex(RuntimeError,"not a fresh"):
            c.bootstrap(self.install,self.source,"node",self.rev)
        self.assertEqual((old/"retain").read_text(),"original")


class Inventory981(unittest.TestCase):
    def test_only_root_consumers_and_activation_edges(self):
        units={
            "gway-mcp-gateway.service":"LoadState=loaded\nExecStart=/usr/bin/python3 /opt/gway-mcp/current/run.py\n",
            "gway-mcp-health.timer":"LoadState=loaded\nTriggers=gway-mcp-gateway.service\n",
            "gway-agentops.service":"LoadState=loaded\nExecStart=/opt/gway-agent-ops/run\n",
        }
        def ctl(*args):
            if args[0] in ("list-units","list-unit-files"):
                return "\n".join(name+" enabled" for name in units)
            self.assertEqual(args[0],"show")
            return units[args[1]]
        with patch.object(p.m,"systemctl",side_effect=ctl):
            self.assertEqual(p.discover(Path("/opt/gway-mcp")),
                             ["gway-mcp-gateway.service","gway-mcp-health.timer"])

    def test_maintenance_playbook_is_one_complete_document(self):
        path=SCRIPTS.parent/"ansible/playbooks/release-slots-maintenance.yml"
        raw=path.read_text()
        self.assertEqual(raw.count("    - name:"),3)
        self.assertEqual(raw.count("  tasks:"),1)
        self.assertEqual(raw.count("{{"),raw.count("}}"))
        self.assertIn("match('^[0-9a-f]{40}$'))",raw)
        try:
            import yaml
            from jinja2 import Environment,StrictUndefined
        except ImportError:
            return  # actual syntax also runs in dedicated Ansible CI
        data=yaml.safe_load(path.read_text())
        self.assertEqual(len(data),1)
        tasks=data[0]["tasks"]
        self.assertEqual(len(tasks),3)
        env=Environment(undefined=StrictUndefined)
        rendered=env.from_string(tasks[1]["ansible.builtin.command"]["argv"]).render(
            slot_source="/reviewed",slot_kind="node",slot_operation="apply",
            slot_token="a"*32,slot_revision="b"*40)
        self.assertIn("--revision",rendered)
        self.assertIn("b"*40,rendered)
        self.assertIn("install-package-archive.py",rendered)
