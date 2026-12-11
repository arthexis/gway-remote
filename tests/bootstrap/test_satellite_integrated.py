"""No real credentials, production paths, services or network changes."""
import base64
import json
import sqlite3
import subprocess
import pytest
from gway_remote import satellite_provision as local, satellite_watchtower as wt, satellite_collector as collector
from gway_remote.bootstrap_script import render_bootstrap_script
from gway_remote.watchtower_enrollment_ledger import EnrollmentRejected
from gway_remote.satellite_plan import validate_plan
from tests.bootstrap.test_host_identity_end_to_end import HOST, WG, HEADER

RELAY="ssh-ed25519 "+base64.b64encode(HEADER+bytes(range(1,33))).decode()
PLAN={"schema":1,"node":"gway-003","source_id":"gway-003","site":"Audi San Pedro",
      "collector":"https://collector.gelectriic.com/api/replication","relay_public_key":RELAY,
      "revisions":{"gway-remote":"a"*40,"ocpp-csms":"b"*40,"ocpp-reports":"c"*40}}
ORIGIN="https://register.gelectriic.com"

def issue(ledger):
    issued=ledger.register("gway-003",public_url=ORIGIN,satellite_plan=PLAN)
    return issued,issued["url"].rsplit("/",1)[-1]

def test_plan_and_url(ledger,tmp_path):
    issued,secret=issue(ledger)
    s=ledger.bootstrap_session(secret)
    assert s["satellite_plan"]==PLAN
    script=render_bootstrap_script(secret,"gway-003",WG,satellite_plan=PLAN,session_id=s["id"])
    assert b"satellite-bootstrap/runner.py resume" in script
    assert script.index(b" prepare ") < script.index(b"/complete")
    p=tmp_path/"script";p.write_bytes(script)
    subprocess.run(["sh","-n",str(p)],check=True)
    assert b"satellite-bootstrap" not in render_bootstrap_script(secret,"gway-002",WG)
    assert secret not in json.dumps(wt.status(ledger,issued["id"]))
    for node in ("gway-002","gway-005","gway-001"):
        with pytest.raises(ValueError):ledger.register(node,public_url=ORIGIN,satellite_plan=PLAN)
    with pytest.raises(ValueError):ledger.register("gway-003",public_url=ORIGIN,satellite_plan=PLAN,repair_host_identity=True)

def test_attested_session_and_pin(ledger,tmp_path,monkeypatch):
    issued,secret=issue(ledger);sid=issued["id"]
    with pytest.raises(EnrollmentRejected):
        ledger.reserve(device="gway-003",public_key=WG,token=secret,occupied=[])
    e=ledger.reserve(device="gway-003",public_key=WG,token=secret,occupied=[],ssh_host_key=HOST)
    ledger.advance(e.operation_id,"committed")
    assert not wt.status(ledger,sid)["attested_enrollment"]
    assert ledger.complete_bootstrap(secret,"gway-003",WG)
    assert wt.status(ledger,sid)["attested_enrollment"]
    with pytest.raises(EnrollmentRejected):ledger.bootstrap_session(secret)
    with pytest.raises(ValueError):issue(ledger)
    source={"node":"gway-001","address":"10.90.0.200","ssh_host_alias":"gway-001","known_hosts":str(tmp_path/"known_hosts"),"identity_file":str(tmp_path/"relay"),"host_key_sha256":"f"*64,"remote_user":"gway-relay"}
    entries=[source,dict(source,node="gway-002",address="10.90.0.201",ssh_host_alias="gway-002"),dict(source,node="gway-005",address="10.90.0.202",ssh_host_alias="gway-005")]
    cfg=tmp_path/"execute.json";cfg.write_text(json.dumps({"enabled":True,"nodes":entries}))
    monkeypatch.setattr(wt,"export_public_key",lambda *a,**k:{"public_key":RELAY})
    monkeypatch.setattr(wt,"_config_nodes",lambda *a:entries)
    p=wt.pin_preview(ledger,sid,config=cfg)
    assert p["execute_config"]["nodes"][:3]==entries
    assert p["known_hosts_line"]=="gway-003 "+HOST+"\n"
    assert not p["activation_authorized"]
    ledger.revoke_host_identity("gway-003")
    with pytest.raises(PermissionError):wt.pin_preview(ledger,sid,config=cfg)

def test_phase_order_and_readiness():
    assert local.parse_plan(json.dumps(PLAN))==PLAN
    assert local.next_phase({"steps":{}})=="gway-remote"
    assert local.next_phase({"steps":{"gway-remote":"succeeded"}})=="ocpp-csms"
    for steps in ({"gway-remote":"running"},{"gway-remote":"failed"},{"ocpp-csms":"succeeded"}):
        with pytest.raises(ValueError):local.next_phase({"steps":steps})
    commands=dict(local.phases(PLAN))
    assert json.loads(commands["gway-remote"][-1])["gway_exec_transport_prepare"] is True
    assert json.loads(commands["ocpp-csms"][-1])["ocpp_discover_dhcp_enabled"] is False
    assert commands["ocpp-reports"]==["./deploy.sh","--satellite"]
    result={"ready":True,"source_id":"gway-003","tls_verified":True,"collector_cursor":0}
    local.validate_readiness(json.dumps(result))
    for delta in ({"collector_cursor":5},{"source_id":"gway-005"},{"tls_verified":False},{"ready":False}):
        with pytest.raises(ValueError):local.validate_readiness(json.dumps(dict(result,**delta)))

def test_collector_preservation_and_history(tmp_path):
    old=b'[sources]\ngway-002 = "old-two"\ngway-005 = "old-five"\n'
    new=collector.candidate(old,"x"*43)
    assert collector.sources(new)=={"gway-002":"old-two","gway-005":"old-five","gway-003":"x"*43}
    assert new.startswith(old)
    with pytest.raises(ValueError):collector.candidate(new,"y"*43)
    db=tmp_path/"warehouse.sqlite"
    with sqlite3.connect(db) as conn:
        conn.executescript("CREATE TABLE collector_cursors(source_id TEXT); CREATE TABLE collector_receipts(source_id TEXT); INSERT INTO collector_receipts VALUES ('gway-002')")
    collector.no_history(db)
    with sqlite3.connect(db) as conn:conn.execute("INSERT INTO collector_receipts VALUES ('gway-003')")
    with pytest.raises(ValueError):collector.no_history(db)
