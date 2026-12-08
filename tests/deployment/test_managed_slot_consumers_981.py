"""Managed systemd scope and durable start gate tests, no host unit changes."""
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS=Path(__file__).resolve().parents[2]/"scripts"
sys.path.insert(0,str(SCRIPTS))
try:
    import release_slot_maintenance as m
finally:
    sys.path.remove(str(SCRIPTS))


class ManagedConsumerLifecycle981(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.units=self.root/"units"
        self.units.mkdir()
        self.names=["gway-mcp-gateway.service","gway-mcp-link.service","gway-mcp-probe.timer","gway-remote-health.service"]
        self.states={name:"active" for name in self.names}
        self.states["gway-remote-health.service"]="inactive"
        (self.root/m.INVENTORY).write_text(json.dumps({"version":1,"units":self.names,"entrypoints":[]}))
        (self.root/m.ENTRY_LOCK).touch()
        (self.root/m.ENTRY_LOCK).chmod(0o644)
        self.calls=[]
        def ctl(*args):
            self.calls.append(args)
            if args[0]=="daemon-reload":
                return ""
            name=args[1]
            if name not in self.states:
                self.fail("unrelated unit touched")
            if args[0]=="show":
                if "--property=DropInPaths" in args:
                    return str(self.units/(name+".d")/"90-gway-slot-maintenance.conf")
                active=self.states[name]
                return ("LoadState=loaded\nActiveState="+active+"\nMainPID="+
                        ("123" if active=="active" else "0")+"\nControlGroup=\nFragmentPath="+
                        str(self.units/name)+"\nJob=\n")
            self.states[name]="active" if args[0]=="start" else "inactive"
            return ""
        p=patch.object(m,"systemctl",side_effect=ctl)
        p.start()
        self.addCleanup(p.stop)

    def test_scope_stop_and_restore_preserve_state(self):
        original=dict(self.states)
        record=m.snapshot(self.root)
        self.assertTrue(m.stop_consumers(self.root,record,unit_root=self.units))
        self.assertTrue(all(v=="inactive" for v in self.states.values()))
        stops=[a[1] for a in self.calls if a[0]=="stop"]
        self.assertEqual(stops[0],"gway-mcp-probe.timer")
        self.assertTrue((self.root/m.BLOCK).exists())
        m.restore_consumers(self.root,record,verification=True)
        self.assertTrue((self.root/m.BLOCK).exists())
        self.assertFalse((self.root/m.VERIFY_BLOCK).exists())
        self.assertEqual(self.states["gway-mcp-probe.timer"],"inactive")
        m.stop_consumers(self.root,record,unit_root=self.units)
        m.restore_consumers(self.root,record)
        self.assertEqual(self.states,original)
        self.assertFalse((self.root/m.BLOCK).exists())

    def test_originally_inactive_watchtower_pair_is_not_started(self):
        self.states["gway-mcp-gateway.service"]="inactive"
        self.states["gway-mcp-link.service"]="inactive"
        original=dict(self.states)
        record=m.snapshot(self.root)
        m.stop_consumers(self.root,record,unit_root=self.units)
        for name in self.names:
            dropin=self.units/(name+".d")/"90-gway-slot-maintenance.conf"
            raw=dropin.read_text()
            self.assertEqual(raw.splitlines()[0],"[Unit]")
            self.assertEqual(len(raw.splitlines()),2)
            self.assertIn("ConditionPathExists=!",raw.splitlines()[1])
        m.restore_consumers(self.root,record,verification=True)
        self.assertTrue((self.root/m.BLOCK).exists())
        self.assertFalse(any(a[0]=="start" and a[1] in m.VERIFY_UNITS for a in self.calls))
        m.stop_consumers(self.root,record,unit_root=self.units)
        m.restore_consumers(self.root,record)
        self.assertEqual(self.states,original)

    def test_inventory_changed_or_active_consumer_prevents_exchange(self):
        record=m.snapshot(self.root)
        m.stop_consumers(self.root,record,unit_root=self.units)
        self.states[self.names[0]]="active"
        with self.assertRaisesRegex(RuntimeError,"not stopped"):
            m.require_quiescence(self.root,record,unit_root=self.units)
        (self.root/m.INVENTORY).write_text(json.dumps({"version":1,"units":[],"entrypoints":[]}))
        with self.assertRaisesRegex(RuntimeError,"inventory changed"):
            m.require_quiescence(self.root,record,unit_root=self.units)

    def test_shared_entry_lock_blocks_updater_without_global_process_scan(self):
        import fcntl
        path=self.root/m.ENTRY_LOCK
        path.touch()
        with path.open("rb") as stream:
            fcntl.flock(stream,fcntl.LOCK_SH|fcntl.LOCK_NB)
            with self.assertRaises(BlockingIOError):
                m.entry_lock(self.root)
        fd=m.entry_lock(self.root)
        os.close(fd)

    def test_explicit_user_units_do_not_stop_user_manager(self):
        from types import SimpleNamespace
        data=json.loads((self.root/m.INVENTORY).read_text())
        data["user_units"]={"synthetic":["gway-remote-user.timer"]}
        (self.root/m.INVENTORY).write_text(json.dumps(data))
        name="gway-remote-user.timer"
        self.states[name]="active"
        user_root=self.root/"user-units"
        user_root.mkdir()
        real=m.systemctl
        calls=[]
        def scoped(*args):
            calls.append(args)
            if args[:2]==("--user","--machine=synthetic@.host"):
                if args[2]=="daemon-reload":
                    return ""
                if args[2]=="show" and "--property=DropInPaths" in args:
                    return str(user_root/(name+".d")/"90-gway-slot-maintenance.conf")
                return real(*args[2:])
            return real(*args)
        with patch("pwd.getpwnam",return_value=SimpleNamespace(pw_uid=1000)), \
             patch.object(m,"systemctl",side_effect=scoped):
            record=m.snapshot(self.root)
            m.stop_consumers(self.root,record,unit_root=self.units,user_unit_root=user_root)
            m.restore_consumers(self.root,record)
        self.assertIn(("--user","--machine=synthetic@.host","stop",name),calls)
        self.assertIn(("--user","--machine=synthetic@.host","start",name),calls)
        self.assertFalse(any("user@1000.service" in args for args in calls))
