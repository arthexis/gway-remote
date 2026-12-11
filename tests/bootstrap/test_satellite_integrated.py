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

def completed(ledger):
    issued,secret=issue(ledger)
    e=ledger.reserve(device="gway-003",public_key=WG,token=secret,occupied=[],ssh_host_key=HOST)
    ledger.advance(e.operation_id,"committed")
    ledger.complete_bootstrap(secret,"gway-003",WG)
    return issued["id"]

def test_grant_transaction_rejects_changed_session(ledger,monkeypatch):
    from gway_remote.watchtower_exec_eligibility import set_eligibility
    sid=completed(ledger)
    monkeypatch.setattr("os.geteuid",lambda:0)
    assert set_eligibility("gway-003",True,ledger=ledger.path,expected_host_key=HOST,expected_session=sid)["eligible"]
    set_eligibility("gway-003",False,ledger=ledger.path)
    with ledger._transaction() as db:
        db.execute("UPDATE operations SET token_hash=? WHERE device='gway-003'",("f"*64,))
    with pytest.raises(PermissionError,match="binding changed"):
        set_eligibility("gway-003",True,ledger=ledger.path,expected_host_key=HOST,expected_session=sid)
    with ledger._connect() as db:
        assert db.execute("SELECT enabled FROM execution_eligibility WHERE device='gway-003'").fetchone()[0]==0

@pytest.fixture
def local_files(tmp_path,monkeypatch):
    import os
    uid=os.geteuid()
    monkeypatch.setattr(local,"ROOT_UID",uid)
    monkeypatch.setattr(collector,"ROOT_UID",uid)
    monkeypatch.setattr(wt,"ROOT_UID",uid)
    root=tmp_path/"state";root.mkdir(mode=0o700)
    monkeypatch.setattr(local,"ROOT",root)
    return root

def test_collector_apply_recovery(ledger,tmp_path,monkeypatch,local_files):
    sid=completed(ledger)
    cfg=tmp_path/"collector.toml";old=b'[sources]\ngway-002 = "two"\ngway-005 = "five"\n\n'
    cfg.write_bytes(old);cfg.chmod(0o640)
    db=tmp_path/"warehouse.sqlite"
    with sqlite3.connect(db) as conn:
        conn.executescript("CREATE TABLE collector_cursors(source_id TEXT); CREATE TABLE collector_receipts(source_id TEXT); INSERT INTO collector_receipts VALUES ('gway-005')")
    monkeypatch.setattr(collector,"CONFIG",cfg)
    monkeypatch.setattr(collector,"WAREHOUSE",db)
    monkeypatch.setattr(collector,"ROOT",local_files)
    monkeypatch.setattr(collector.secrets,"token_urlsafe",lambda n:"x"*43)
    r=collector.transaction("stage",sid)
    assert cfg.read_bytes()==old
    with pytest.raises(ValueError):collector.transaction("stage","f"*32)
    assert not (local_files/("f"*32)).exists()
    assert collector.transaction("stage",sid)==r
    cfg.write_bytes(old+b'# concurrent configuration change\n')
    with pytest.raises(ValueError,match="config changed"):collector.transaction("apply",sid)
    cfg.write_bytes(old)
    real=collector.atomic
    def interrupt(path,data,**kw):
        if path.name=="apply.json":raise OSError("lost receipt")
        return real(path,data,**kw)
    monkeypatch.setattr(collector,"atomic",interrupt)
    with pytest.raises(OSError):collector.transaction("apply",sid)
    assert cfg.read_bytes().startswith(old)
    after=cfg.read_bytes()
    monkeypatch.setattr(collector,"atomic",real)
    assert collector.transaction("apply",sid)["phase"]=="apply"
    assert cfg.read_bytes()==after
    assert collector.sources(after)=={"gway-002":"two","gway-005":"five","gway-003":"x"*43}
    assert cfg.stat().st_mode&0o777==0o640

def test_reconciliation_preserves_old_receipt(local_files,monkeypatch):
    b={"session":"a"*32,"identity":{"machine":"test"}}
    state={"acknowledged":True,"steps":{"gway-remote":"running"}}
    evidence={"session":b["session"],"identity":b["identity"],"phase":"gway-remote","decision":"verified","evidence_sha256":"e"*64}
    p=local_files/"evidence";local.dump(p,evidence)
    monkeypatch.setattr("sys.stdin.isatty",lambda:True)
    monkeypatch.setattr("sys.stdout.isatty",lambda:True)
    monkeypatch.setattr("builtins.input",lambda _: "RECONCILE gway-003 gway-remote verified")
    local.reconcile(b,state,p)
    saved=json.loads((local_files/"state.json").read_text())
    assert saved["reconciliations"][0]["previous"]=="running"
    assert local.next_phase(saved)=="ocpp-csms"
    with pytest.raises(ValueError):local.reconcile(b,saved,p)

def test_pin_publication_and_lost_receipt(ledger,tmp_path,monkeypatch,local_files):
    import os
    from gway_remote import watchtower_relay_public_key as relay
    from gway_remote import node_registry_inventory as inv
    sid=completed(ledger)
    cfg=tmp_path/"execute.json"
    identity=tmp_path/"relay";identity.write_text("fixture");identity.chmod(0o600)
    source={"node":"gway-001","address":"10.90.0.200","ssh_host_alias":"gway-001","known_hosts":str(tmp_path/"known_hosts"),"identity_file":str(identity),"host_key_sha256":"f"*64,"remote_user":"gway-relay"}
    entries=[source,dict(source,node="gway-002",address="10.90.0.201",ssh_host_alias="gway-002"),dict(source,node="gway-005",address="10.90.0.202",ssh_host_alias="gway-005")]
    old=json.dumps({"enabled":True,"nodes":entries}).encode()
    cfg.write_bytes(old);cfg.chmod(0o640)
    uid=os.geteuid()
    monkeypatch.setattr(relay,"ROOT_UID",uid)
    monkeypatch.setattr(wt,"CONFIG",cfg)
    monkeypatch.setattr(wt,"STAGING_ROOT",local_files)
    monkeypatch.setattr(inv,"LEDGER",ledger.path)
    monkeypatch.setattr(wt,"export_public_key",lambda *a,**kw:{"public_key":RELAY})
    monkeypatch.setattr(wt,"trusted_parents",lambda *a:None)
    monkeypatch.setattr("os.geteuid",lambda:0)
    monkeypatch.setattr("sys.stdin.isatty",lambda:True)
    monkeypatch.setattr("sys.stdout.isatty",lambda:True)
    monkeypatch.setattr("builtins.input",lambda _: "STAGE PIN gway-003")
    stage=local_files/("satellite-"+sid)
    wt.stage_pin(ledger,sid,stage)
    assert cfg.read_bytes()==old
    monkeypatch.setattr("builtins.input",lambda _: "APPLY PIN gway-003")
    cfg.write_bytes(old+b" ")
    with pytest.raises(ValueError,match="configuration changed"):wt.apply_pin(ledger,sid)
    assert not (tmp_path/"known_hosts.gway-003").exists()
    cfg.write_bytes(old)
    real=local.atomic
    def interrupt(path,data,**kw):
        if path.name=="pin-applied.json":raise OSError("lost receipt")
        return real(path,data,**kw)
    monkeypatch.setattr(local,"atomic",interrupt)
    with pytest.raises(OSError):wt.apply_pin(ledger,sid)
    after=cfg.read_bytes()
    assert json.loads(after)["nodes"][:3]==entries
    assert (stage/"execute.before.json").read_bytes()==old
    monkeypatch.setattr(local,"atomic",real)
    monkeypatch.setattr("builtins.input",lambda _: "GRANT gway-003")
    with pytest.raises(FileNotFoundError):wt.grant(ledger,sid)
    monkeypatch.setattr("builtins.input",lambda _: "APPLY PIN gway-003")
    assert wt.apply_pin(ledger,sid)["pin_published"]
    assert cfg.read_bytes()==after
    assert cfg.stat().st_mode&0o777==0o640
    monkeypatch.setattr("builtins.input",lambda _: "GRANT gway-003")
    assert wt.grant(ledger,sid)["eligible"]
    with ledger._connect() as db:
        assert [tuple(r) for r in db.execute("SELECT device,enabled FROM execution_eligibility")]==[("gway-003",1)]

def test_https_session_enrollment(ledger,tmp_path,monkeypatch):
    """Actual TLS socket and canonical enrollment HTTP, no live services."""
    import ssl
    import threading
    from http.client import HTTPSConnection
    from http.server import ThreadingHTTPServer
    from gway_remote import watchtower_enrollment as enrollment
    from tests.bootstrap.fakes import MemoryWireGuard
    key=tmp_path/"key.pem";cert=tmp_path/"cert.pem"
    subprocess.run(["openssl","req","-x509","-newkey","ec","-pkeyopt","ec_paramgen_curve:P-256",
                    "-nodes","-days","1","-subj","/CN=localhost","-addext","subjectAltName=DNS:localhost",
                    "-keyout",str(key),"-out",str(cert)],check=True,capture_output=True)
    server_key=base64.b64encode(bytes(range(1,33))).decode()
    monkeypatch.setattr(enrollment.subprocess,"run",lambda args,**kwargs:subprocess.CompletedProcess(args,0,server_key+"\n",""))
    cfg=tmp_path/"hub.conf";cfg.write_text("[Interface]\nAddress = 10.90.0.1/24\n")
    provisioner=enrollment.Provisioner(ledger,cfg,tmp_path/"backups",MemoryWireGuard(refuse_removal=True))
    issued,secret=issue(ledger);prefix="/v1/bootstrap/"+secret
    handler=enrollment.make_handler(provisioner,public_url=ORIGIN,wireguard_endpoint="register.gelectriic.com:51820")
    server=ThreadingHTTPServer(("127.0.0.1",0),handler)
    server_tls=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER);server_tls.load_cert_chain(cert,key)
    server.socket=server_tls.wrap_socket(server.socket,server_side=True)
    worker=threading.Thread(target=server.serve_forever,daemon=True);worker.start()
    client=ssl.create_default_context(cafile=str(cert))
    def request(method,path,data=None):
        conn=HTTPSConnection("localhost",server.server_address[1],context=client,timeout=12)
        try:
            conn.request(method,path,body=json.dumps(data) if data else None,headers={"Content-Type":"application/json"})
            r=conn.getresponse();return r.status,r.read()
        finally:conn.close()
    try:
        code,script=request("GET",prefix)
        assert code==200 and b' precheck ' in script and b'runner.py resume' in script
        payload={"device":"gway-003","public_key":WG,"token":secret,"ssh_host_key":HOST}
        assert request("POST","/v1/enroll",dict(payload,device="gway-002"))[0]==403
        assert request("POST","/v1/enroll",payload)[0]==200
        assert request("POST",prefix+"/complete",{"device":"gway-003","public_key":WG})[0]==200
        assert request("GET",prefix)[0]==404
        assert request("POST","/v1/enroll",payload)[0]==403
        assert wt.status(ledger,issued["id"])["attested_enrollment"]
    finally:
        server.shutdown();server.server_close();worker.join(timeout=3)

def test_installer_interruption_does_not_replay(local_files,monkeypatch,tmp_path):
    import builtins
    import io
    from pathlib import Path
    from types import SimpleNamespace
    b={"session":"a"*32,"identity":{"machine":"test"},"plan":PLAN,"uid":123,"user":"fixture"}
    state={"acknowledged":True,"steps":{}}
    monkeypatch.setattr(local.pwd,"getpwnam",lambda _:SimpleNamespace(pw_uid=123,pw_dir=str(tmp_path),pw_name="fixture"))
    monkeypatch.setattr(local,"identity",lambda:b["identity"])
    monkeypatch.setattr(local,"output",lambda argv:"[]")
    real_read=Path.read_text
    monkeypatch.setattr(Path,"read_text",lambda p,*a,**kw:"0" if str(p)=="/sys/class/net/eth0/carrier" else real_read(p,*a,**kw))
    real_lexists=local.os.path.lexists
    monkeypatch.setattr(local.os.path,"lexists",lambda p:False if str(p)=="/etc/ocpp-reports/forwarder.toml" else real_lexists(p))
    real_open=builtins.open
    monkeypatch.setattr(builtins,"open",lambda p,*a,**kw:io.StringIO() if str(p)=="/dev/tty" else real_open(p,*a,**kw))
    calls=[]
    def fake(account,argv,**kw):
        if argv[0]=="./deploy.sh":
            calls.append(argv)
            assert json.loads((local_files/"state.json").read_text())["steps"]["gway-remote"]=="running"
            raise KeyboardInterrupt
        if "rev-parse" in argv:return SimpleNamespace(stdout=PLAN["revisions"]["gway-remote"])
        return SimpleNamespace(stdout="")
    monkeypatch.setattr(local,"operator_run",fake)
    with pytest.raises(KeyboardInterrupt):local.install(b,state)
    state=json.loads((local_files/"state.json").read_text())
    with pytest.raises(ValueError,match="unresolved"):local.install(b,state)
    assert len(calls)==1

def test_exact_canonical_source_identity():
    local.validate_source_identity("gway-003",None)
    local.validate_source_identity("gway-003",b'[node]\nid = "gway-003"\n')
    for host,config in (("gway-003.local",None),("gway-002",None),
                        ("gway-003",b'[node]\nid = "gway-005"\n'),
                        ("gway-003",b'[node]\nid = "gway-003"\nextra = true\n')):
        with pytest.raises(ValueError):local.validate_source_identity(host,config)
