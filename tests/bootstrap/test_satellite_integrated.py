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
PLAN={"schema":2,"node":"gway-003","source_id":"gway-003","site":"Audi San Pedro",
      "collector":"https://collector.gelectriic.com/api/replication","relay_public_key":RELAY,
      "revisions":{"gway-remote":"a"*40,"ocpp-csms":"b"*40,"ocpp-reports":"c"*40,"gway-agent-ops":"d"*40},
      "agentops_repositories":["arthexis/ocpp-csms","arthexis/gway-agent-ops"]}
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

def test_mandatory_agentops_plan():
    assert dict(local.phases(PLAN))["gway-agent-ops"]==["sh","./deploy.sh","--expected-sha","d"*40]
    steps={n:"succeeded" for n in local.REPOS[:-1]}
    assert local.next_phase({"steps":steps})=="gway-agent-ops"
    steps["gway-agent-ops"]="running"
    with pytest.raises(ValueError):local.next_phase({"steps":steps})
    steps["gway-agent-ops"]="succeeded"
    assert local.next_phase({"steps":steps}) is None
    for delta in ({"schema":1},{"agentops_repositories":[]},{"agentops_repositories":["arthexis/gway-ap-kiosk"]},
                  {"agentops_repositories":["arthexis/*"]},{"agentops_repositories":["arthexis/ocpp-csms"]*2},
                  {"revisions":{n:sha for n,sha in PLAN["revisions"].items() if n!="gway-agent-ops"}}):
        bad=dict(PLAN,**delta)
        with pytest.raises(ValueError):local.parse_plan(json.dumps(bad))
        with pytest.raises(ValueError):validate_plan("gway-003",bad)

def test_satellite_agentops_ingress(local_files,monkeypatch):
    from gway_remote import satellite_agentops_policy as gate
    from gway_remote.mcp_source_registry import SourceRegistration
    monkeypatch.setattr(gate.socket,"gethostname",lambda:"gway-003")
    root=local_files/"agentops";root.mkdir()
    release=root/"releases"/("d"*40)/"bin";release.mkdir(parents=True)
    exe=release/"agent-mcp";exe.write_text("fixture");exe.chmod(0o700)
    (root/"current").symlink_to(release.parent)
    stable=str(root/"current/bin/agent-mcp")
    reg=SourceRegistration("agentops","d"*40,stable,(stable,),"arthe",True)
    policy=local_files/"policy.json"
    monkeypatch.setattr(local,"AGENTOPS_POLICY",policy)
    monkeypatch.setattr(local,"AGENTOPS_ROOT",root)
    assert gate.permitted_tools(reg)=={"status"}
    gate.authorize(reg,"status",{},"read")
    args={"ref":"arthexis/ocpp-csms#1","at":"2026-12-11T00:00:00Z"}
    with pytest.raises(ValueError):gate.authorize(reg,"submit",args,"execute")
    import hashlib
    monkeypatch.setattr(local,"AGENTOPS_PROVIDER",local_files)
    runtime=local_files/"agentops.runtime.json"
    local.dump(runtime,{"workspace":"fixture"})
    data={"session":"a"*32,"revision":"d"*40,"repositories":["arthexis/ocpp-csms"],"evidence_sha256":"f"*64,"enabled":True,
          "runtime_sha256":hashlib.sha256(runtime.read_bytes()).hexdigest()}
    local.dump(policy,data)
    gate.authorize(reg,"submit",args,"execute")
    assert "submit" in gate.permitted_tools(reg)
    for tool,params,scope in (("submit",args,"read"),("submit",dict(args,ref="arthexis/ocpp-reports#1"),"execute"),
                              ("submit",dict(args,ref="arthexis/ocpp-csms#0"),"execute"),("schedule",args,"execute"),
                              ("task_start",{},"execute"),("workspace_session_open",{},"execute"),("assignment_candidates",{},"read")):
        with pytest.raises(ValueError):gate.authorize(reg,tool,params,scope)
    local.dump(runtime,{"workspace":"changed"})
    with pytest.raises(ValueError):gate.authorize(reg,"submit",args,"execute")
    local.dump(policy,dict(data,revision="e"*40))
    with pytest.raises(ValueError):gate.authorize(reg,"submit",args,"execute")
    for node in ("gway-001","gway-002","gway-005"):
        monkeypatch.setattr(gate.socket,"gethostname",lambda:node)
        assert gate.permitted_tools(reg) is None
        gate.authorize(reg,"submit",args,"execute")

def test_agentops_publication_explicit_and_recoverable(local_files,monkeypatch):
    import os
    from types import SimpleNamespace
    root=local_files/"agentops";root.mkdir(mode=0o700)
    provider=local_files/"provider";provider.mkdir(mode=0o700)
    policy=local_files/"agentops-policy.json"
    monkeypatch.setattr(local,"AGENTOPS_ROOT",root)
    monkeypatch.setattr(local,"AGENTOPS_PROVIDER",provider)
    monkeypatch.setattr(local,"AGENTOPS_POLICY",policy)
    uid=os.geteuid()
    monkeypatch.setattr(local.pwd,"getpwnam",lambda _:SimpleNamespace(pw_uid=uid,pw_name="arthe",pw_dir="/home/arthe"))
    monkeypatch.setattr(local,"verify_agentops_install",lambda account,sha:None)
    original=local.protected_policy
    monkeypatch.setattr(local,"protected_policy",lambda p:b'{"user":"arthe"}' if str(p)=="/etc/gway-remote/executor-identity.json" else original(p))
    monkeypatch.setattr("sys.stdin.isatty",lambda:True)
    monkeypatch.setattr("sys.stdout.isatty",lambda:True)
    for name in ("workspaces","codex-home"):
        (root/name).mkdir(mode=0o700)
    for name in ("auth.json","config.toml"):
        local.atomic(root/"codex-home"/name,b"fixture")
    codex=local_files/"codex";codex.write_text("fixture");codex.chmod(0o700)
    b={"session":"a"*32,"uid":uid,"user":"arthe","plan":PLAN}
    state={"acknowledged":True,"steps":{n:"succeeded" for n in local.REPOS}}
    e=local_files/"evidence"
    evidence={"session":b["session"],"repositories":PLAN["agentops_repositories"],
              "credential_scope_verified":True,"evidence_sha256":"a"*64,"codex_executable":str(codex)}
    local.dump(e,dict(evidence,credential_scope_verified=False))
    with pytest.raises(ValueError):local.authorize_agentops(b,state,e)
    assert not policy.exists()
    local.dump(e,evidence)
    monkeypatch.setattr("builtins.input",lambda _:"NO")
    with pytest.raises(ValueError):local.authorize_agentops(b,state,e)
    assert not policy.exists()
    monkeypatch.setattr("builtins.input",lambda _:"AUTHORIZE AGENTOPS gway-003")
    real=local.dump
    def interrupted(path,obj):
        if path.name=="state.json":raise OSError("lost receipt")
        real(path,obj)
    monkeypatch.setattr(local,"dump",interrupted)
    with pytest.raises(OSError):local.authorize_agentops(b,state,e)
    assert policy.exists()
    before=policy.read_bytes()
    monkeypatch.setattr(local,"dump",real)
    local.authorize_agentops(b,state,e)
    assert policy.read_bytes()==before
    assert json.loads((local_files/"state.json").read_bytes())["agentops_authorization"]==json.loads(before)
    local.dump(e,dict(evidence,evidence_sha256="b"*64))
    with pytest.raises(ValueError):local.authorize_agentops(b,state,e)
    assert policy.read_bytes()==before

def test_agentops_stdio_does_not_dispatch_stale_catalog(local_files,monkeypatch):
    import hashlib
    from gway_remote import satellite_agentops_policy as gate,mcp_source_stdio as stdio
    from gway_remote.mcp_source_registry import SourceRegistration
    monkeypatch.setattr(gate.socket,"gethostname",lambda:"gway-003")
    root=local_files/"agentops";root.mkdir()
    exe=root/"releases"/("d"*40)/"bin"/"agent-mcp"
    exe.parent.mkdir(parents=True);exe.write_text("fixture");exe.chmod(0o700)
    reg=SourceRegistration("agentops","d"*40,str(exe),(str(exe),),"arthe",True)
    policy=local_files/"policy.json"
    monkeypatch.setattr(local,"AGENTOPS_ROOT",root)
    monkeypatch.setattr(local,"AGENTOPS_POLICY",policy)
    monkeypatch.setattr(local,"AGENTOPS_PROVIDER",local_files)
    runtime=local_files/"agentops.runtime.json";local.dump(runtime,{"workspace":"fixture"})
    data={"session":"a"*32,"revision":"d"*40,"repositories":["arthexis/ocpp-csms"],
          "evidence_sha256":"f"*64,"enabled":True,"runtime_sha256":hashlib.sha256(runtime.read_bytes()).hexdigest()}
    decl={"name":"submit","inputSchema":{"type":"object"},"annotations":{"readOnlyHint":False}}
    status={"name":"status","inputSchema":{"type":"object"},"annotations":{"readOnlyHint":True}}
    calls=[];stale=[False]
    class Session:
        def __init__(self,*a,**k):calls.append("open")
        def __enter__(self):return self
        def __exit__(self,*a):pass
        def initialize(self):pass
        def request(self,rid,method,params):
            calls.append(method)
            if method=="tools/list":
                if stale[0]:policy.unlink()
                return {"tools":[status,decl]}
            return {"content":[]}
    monkeypatch.setattr(stdio,"_Session",Session)
    args={"ref":"arthexis/ocpp-csms#1","at":"2026-12-11T00:00:00Z"}
    assert stdio.list_source_tools(reg)==[status]
    calls.clear()
    with pytest.raises(stdio.SourceProtocolError):stdio.call_source_tool(reg,"submit",args,decl,authorized_scope="execute")
    assert not calls
    local.dump(policy,data)
    assert stdio.list_source_tools(reg)==[status,decl]
    assert stdio.call_source_tool(reg,"submit",args,decl,authorized_scope="execute")=={"content":[]}
    calls.clear();stale[0]=True
    with pytest.raises(stdio.SourceProtocolError):stdio.call_source_tool(reg,"submit",args,decl,authorized_scope="execute")
    assert calls==["open","tools/list"]
