"""Standalone local bootstrap continuation. No enrollment bearer is retained."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import socket
import stat
import subprocess
import sys
import tempfile

NODE = "gway-003"
ROOT_UID = 0
ROOT = Path("/var/lib/gway-satellite-bootstrap")
REPOS = ("gway-remote", "ocpp-csms", "ocpp-reports", "gway-agent-ops")

AGENTOPS_ROOT = Path("/home/arthe/.local/share/gway-agent-ops")
AGENTOPS_POLICY = Path("/etc/gway-remote/satellite-agentops.json")
AGENTOPS_PROVIDER = Path("/etc/gway-mcp-providers")
MAX_AGENTOPS_REPOS = tuple("arthexis/"+name for name in REPOS)

def validate_agentops_repositories(repos):
    require(type(repos) is list and bool(repos) and all(type(r) is str and r in MAX_AGENTOPS_REPOS for r in repos)
            and len(set(repos))==len(repos), "invalid satellite AgentOps repository restriction")

def require(ok, message):
    if not ok:
        raise ValueError(message)

def read_private(path):
    st = path.lstat()
    require(stat.S_ISREG(st.st_mode) and st.st_uid == ROOT_UID and not st.st_mode & 0o077 and st.st_nlink == 1, "unsafe state")
    return path.read_bytes()

def atomic(path, content, *, metadata=None, mode=0o600):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(content)
            f.flush()
            if metadata is not None:
                os.fchown(f.fileno(),metadata.st_uid,metadata.st_gid)
                os.fchmod(f.fileno(),stat.S_IMODE(metadata.st_mode))
            else:
                os.fchmod(f.fileno(),mode)
            os.fsync(f.fileno())
            os.replace(tmp, path)
            fd = os.open(path.parent, os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            tmp.unlink(missing_ok=True)

def dump(path, value):
    atomic(path, json.dumps(value, sort_keys=True).encode())

def output(args):
    return subprocess.check_output(args, text=True, timeout=15).strip()

def validate_source_identity(hostname, config):
    require(hostname == NODE, "exact satellite hostname required")
    if config is not None:
        import tomllib
        require(tomllib.loads(config.decode()) == {"node":{"id":NODE}}, "foreign CSMS source identity")

def host_guard():
    require(os.geteuid() == 0, "root required")
    config=Path("/etc/ocpp-csms/node.toml")
    raw=None
    if os.path.lexists(config):
        st=config.lstat()
        require(stat.S_ISREG(st.st_mode) and st.st_uid==ROOT_UID and st.st_nlink==1
                and not st.st_mode&0o022 and st.st_size<=4096, "unsafe CSMS identity configuration")
        raw=config.read_bytes()
    validate_source_identity(socket.gethostname(),raw)
    for path in ("/etc/gway-remote/watchtower.json", "/etc/systemd/system/gway-remote-watchtower.service",
                 "/etc/gway-remote/experimental-runtime-profiles.json", "/opt/gway-remote/.executor-update.json",
                 "/etc/ocpp-reports/collector.toml"):
        require(not os.path.lexists(path), "incompatible host state")

def identity():
    host_guard()
    return {"machine": Path("/etc/machine-id").read_text().strip(),
            "wireguard": output(["wg","show","gway","public-key"]),
            "host": " ".join(Path("/etc/ssh/ssh_host_ed25519_key.pub").read_text().split()[:2])}

def parse_plan(raw):
    p = json.loads(raw)
    require(set(p) == {"schema","node","site","source_id","collector","revisions","relay_public_key", "agentops_repositories"}
            and type(p["schema"]) is int and p["schema"] == 2 and p["node"] == p["source_id"] == NODE
            and p["site"] == "Audi San Pedro"
            and p["collector"] == "https://collector.gelectriic.com/api/replication", "wrong plan")
    require(set(p["revisions"]) == set(REPOS)
            and all(re.fullmatch("[a-f0-9]{40}", v) for v in p["revisions"].values()), "wrong revisions")
    require(re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/=]+", p["relay_public_key"]), "wrong relay key")
    validate_agentops_repositories(p["agentops_repositories"])
    return p

def phases(plan):
    return [
        ("gway-remote", ["./deploy.sh", "-e", json.dumps({"gway_exec_transport_prepare":True,
            "gway_exec_relay_public_key":plan["relay_public_key"]})]),
        ("ocpp-csms", ["./deploy.sh","--no-private-diag-probe","--","-e",json.dumps({
            "ocpp_discover_dhcp_enabled":False,"ocpp_discover_direct_pair":[],
            "ocpp_discover_duplicate_recovery":[],"ocpp_csms_mcp_enabled":False,"ocpp_csms_mcp_execute":False})]),
        ("ocpp-reports", ["./deploy.sh","--satellite"]),
        ("gway-agent-ops", ["sh","./deploy.sh","--expected-sha",plan["revisions"]["gway-agent-ops"]])]
def next_phase(state):
    steps = state["steps"]
    require(set(steps) <= set(REPOS), "unknown phase")
    for i, name in enumerate(REPOS):
        if name not in steps:
            require(not any(n in steps for n in REPOS[i+1:]), "invalid phase order")
            return name
        require(steps[name] == "succeeded", "unresolved installer receipt; reconcile before continuing")
    return None

def fresh_guard(user):
    host_guard()
    require(not os.path.lexists("/etc/ocpp-reports/forwarder.toml"),"existing forwarding config")
    require(not os.path.lexists("/opt/ocpp-reports/current") and not os.path.lexists("/opt/gway-remote/gway_remote"),"existing installation needs separate reconciliation")
    account=pwd.getpwnam(user)
    require(user=="arthe" and account.pw_dir=="/home/arthe", "canonical AgentOps owner required")
    for path in (AGENTOPS_ROOT, AGENTOPS_POLICY, AGENTOPS_PROVIDER/"agentops.json",
                 AGENTOPS_PROVIDER/"agentops.runtime.json", AGENTOPS_PROVIDER/"agentops.repositories",
                 Path(account.pw_dir)/".config/gway-agent-ops", Path(account.pw_dir)/".local/bin/agent"):
        require(not os.path.lexists(path), "existing AgentOps state needs reconciliation")
    require(account.pw_uid!=0 and user not in ("gway-relay","gway-exec"),"nonroot operator required")
    require(not (Path(account.pw_dir)/"ocpp-csms-data").exists() and not os.path.lexists("/var/lib/ocpp-reports/warehouse.sqlite")
            and not os.path.lexists("/var/lib/ocpp-reports/forwarder.sqlite"),"historical evidence requires reconciliation")
    require(Path("/sys/class/net/eth0/carrier").read_text().strip()=="0","disconnect charger before enrollment")
    for family in ("-4","-6"):
        routes=json.loads(output(["ip","-j",family,"route","show","default"]))
        require(all(r.get("dev")!="eth0" for r in routes),"charger interface carries default route")
    return account

def prepare(plan_path, session, user):
    raw = Path(plan_path).read_bytes()
    parse_plan(raw)
    require(re.fullmatch("[a-f0-9]{32}",session), "invalid session")
    account=fresh_guard(user)
    expected = {"plan":json.loads(raw),"session":session,"user":user,"uid":account.pw_uid,"identity":identity(),
                "runner_sha256":hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}
    if os.path.lexists(ROOT/"binding.json"):
        require(json.loads(read_private(ROOT/"binding.json")) == expected, "existing bootstrap differs")
        require(read_private(ROOT/"runner.py") == Path(__file__).read_bytes(), "runner mismatch")
        read_private(ROOT/"state.json")
        return
    require(not any((ROOT/n).exists() for n in ("runner.py","state.json")), "partial preparation; reconcile")
    atomic(ROOT/"runner.py",Path(__file__).read_bytes())
    dump(ROOT/"binding.json", expected)
    dump(ROOT/"state.json", {"acknowledged":False,"steps":{}})

def bound():
    b = json.loads(read_private(ROOT/"binding.json"))
    require(identity() == b["identity"], "local identity changed")
    require(hashlib.sha256(Path(__file__).read_bytes()).hexdigest() == b["runner_sha256"], "runner mismatch")
    parse_plan(json.dumps(b["plan"]))
    state=json.loads(read_private(ROOT/"state.json"))
    require(type(state.get("acknowledged")) is bool and type(state.get("steps")) is dict,"invalid receipt")
    return b,state

def operator_run(account, argv, *, cwd=None, tty=None, capture=False):
    # No caller-provided environment or root execution of checkout code.
    cmd = ["/usr/bin/sudo","-H","-u",account.pw_name,"--","/usr/bin/env","-i",
           "HOME="+account.pw_dir,"USER="+account.pw_name,"LOGNAME="+account.pw_name,
           "PATH=/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",*argv]
    return subprocess.run(cmd,cwd=cwd,stdin=tty,check=True,text=True,capture_output=capture)

def protected_policy_directory(path):
    st=path.lstat()
    require(stat.S_ISDIR(st.st_mode) and st.st_uid==ROOT_UID and not st.st_mode&0o022,
            "unsafe AgentOps policy directory")

def protected_policy(path):
    protected_policy_directory(path.parent)
    st=path.lstat()
    require(stat.S_ISREG(st.st_mode) and st.st_uid==ROOT_UID and st.st_nlink==1
            and not st.st_mode&0o022 and st.st_size<=8192, "unsafe AgentOps policy")
    return path.read_bytes()

def private_owner_path(path,uid,directory=False):
    st=path.lstat()
    require((stat.S_ISDIR(st.st_mode) if directory else stat.S_ISREG(st.st_mode))
            and st.st_uid==uid and not st.st_mode&0o077,"unsafe AgentOps private state")

def agentops_install_guard(account):
    require(account.pw_name=="arthe" and account.pw_dir=="/home/arthe" and account.pw_uid!=0,
            "canonical AgentOps owner required")
    require(json.loads(protected_policy(Path("/etc/gway-remote/executor-identity.json")))=={"user":"arthe"},
            "AgentOps and node executor identities differ")
    for path in (AGENTOPS_POLICY,AGENTOPS_PROVIDER/"agentops.json",
                 AGENTOPS_PROVIDER/"agentops.runtime.json",AGENTOPS_ROOT/"current"):
        require(not os.path.lexists(path),"existing AgentOps activation needs reconciliation")
    require(sys.stdin.isatty() and sys.stdout.isatty(),"AgentOps requires local console")

def verify_agentops_install(account,revision):
    release=AGENTOPS_ROOT/"releases"/revision
    current=AGENTOPS_ROOT/"current"
    require(current.is_symlink() and current.resolve(strict=True)==release,
            "AgentOps active release mismatch")
    expected=str(current/"bin/agent-mcp")
    require(json.loads(protected_policy(AGENTOPS_PROVIDER/"agentops.json"))==
            {"source_id":"agentops","revision":revision,"executable":expected,"argv":[expected]},
            "AgentOps manifest mismatch or unexpected broker grant")
    for name in ("agent","agent-mcp"):
        p=release/"bin"/name; st=p.lstat()
        require(stat.S_ISREG(st.st_mode) and st.st_uid==account.pw_uid and st.st_mode&0o111
                and not st.st_mode&0o022,"unsafe pinned AgentOps executable")

def publish_policy_once(path,value):
    raw=json.dumps(value,sort_keys=True).encode()+b"\n"
    protected_policy_directory(path.parent)
    if os.path.lexists(path):
        require(protected_policy(path)==raw,"existing policy differs; reconcile")
    else:
        atomic(path,raw,mode=0o644)

def install(b,state):
    require(state["acknowledged"] is True, "enrollment completion not confirmed")
    account = pwd.getpwnam(b["user"])
    require(account.pw_uid != 0 and account.pw_uid==b["uid"], "operator identity changed")
    checkout = Path(account.pw_dir)/".gway-satellite-bootstrap"
    plan = b["plan"]
    with open("/dev/tty","r") as tty:
        while (name := next_phase(state)) is not None:
            require(Path("/sys/class/net/eth0/carrier").read_text().strip()=="0", "disconnect charger before install")
            for family in ("-4","-6"):
                routes=json.loads(output(["ip","-j",family,"route","show","default"]))
                require(all(r.get("dev")!="eth0" for r in routes),"charger interface carries default route")
            require(not os.path.lexists("/etc/ocpp-reports/forwarder.toml"), "forwarding requires separate onboarding")
            require(identity()==b["identity"],"identity changed")
            if name=="gway-agent-ops":
                agentops_install_guard(account)
                require(input("Type INSTALL AGENTOPS gway-003: ")=="INSTALL AGENTOPS gway-003",
                        "AgentOps installation not approved")
            rev = plan["revisions"][name]
            repo = checkout/name
            state["steps"][name]="running"
            dump(ROOT/"state.json",state)
            try:
                operator_run(account,["mkdir","-p","-m","0700",str(checkout)],tty=tty)
                if not repo.exists():
                    operator_run(account,["git","init","-q",str(repo)],tty=tty)
                    operator_run(account,["git","-C",str(repo),"fetch","--depth=1","--no-tags",
                        "https://github.com/arthexis/"+name+".git",rev],tty=tty)
                    operator_run(account,["git","-C",str(repo),"checkout","--detach",rev],tty=tty)
                require(operator_run(account,["git","-C",str(repo),"rev-parse","HEAD"],capture=True).stdout.strip()==rev,"checkout mismatch")
                require(not operator_run(account,["git","-C",str(repo),"status","--porcelain"],capture=True).stdout.strip(),"dirty checkout")
                argv = dict(phases(plan))[name]
                operator_run(account,argv,cwd=repo,tty=tty)
                if name=="gway-agent-ops":
                    verify_agentops_install(account,rev)
            except (OSError,ValueError,subprocess.SubprocessError):
                state["steps"][name]="failed"
                dump(ROOT/"state.json",state)
                raise
            state["steps"][name]="succeeded"
            dump(ROOT/"state.json",state)

def validate_forwarder(raw, plan):
    import tomllib
    data=tomllib.loads(raw.decode())
    require(set(data)=={"forwarder"} and type(data["forwarder"]) is dict,"invalid forwarder")
    f=data["forwarder"]
    require(set(f)=={"source_id","endpoint","token"} and f["source_id"]==NODE and f["endpoint"]==plan["collector"]
            and isinstance(f["token"],str) and f["token"].strip(),"wrong collector source/config")

def validate_readiness(raw):
    result=json.loads(raw)
    require(result.get("ready") is True and result.get("source_id")==NODE and result.get("tls_verified") is True
            and type(result.get("collector_cursor")) is int and result["collector_cursor"]==0,
            "collector not ready for fresh source")

def forward(b,state):
    require(state["acknowledged"] is True and next_phase(state) is None,"initial installation incomplete")
    require(state.get("forwarder") in (None,"succeeded"),"unresolved forwarding receipt")
    if state.get("forwarder")=="succeeded":
        print("Forwarding installer already completed; verify actual replication separately.")
        return
    require(sys.stdin.isatty() and sys.stdout.isatty(),"local operator console required")
    p=Path("/etc/ocpp-reports/forwarder.toml")
    st=p.lstat()
    require(stat.S_ISREG(st.st_mode) and st.st_uid==ROOT_UID and st.st_nlink==1 and stat.S_IMODE(st.st_mode) in (0o600,0o640),"unsafe forwarder configuration")
    validate_forwarder(p.read_bytes(),b["plan"])
    account=pwd.getpwnam(b["user"])
    require(account.pw_uid!=0 and account.pw_uid==b["uid"],"operator identity changed")
    repo=Path(account.pw_dir)/".gway-satellite-bootstrap/ocpp-reports"
    require(operator_run(account,["git","-C",str(repo),"rev-parse","HEAD"],capture=True).stdout.strip()==b["plan"]["revisions"]["ocpp-reports"],"checkout mismatch")
    require(not operator_run(account,["git","-C",str(repo),"status","--porcelain"],capture=True).stdout.strip(),"dirty checkout")
    # Canonical authenticated readiness; no replication batch or ACK mutation.
    ready=operator_run(pwd.getpwnam("ocpp-reports"),["/usr/local/bin/ocpp-reports","forwarder","check","--remote","--json"],capture=True)
    validate_readiness(ready.stdout)
    require(input("Type FORWARD gway-003: ")=="FORWARD gway-003","not approved")
    state["forwarder"]="running"
    dump(ROOT/"state.json",state)
    try:
        with open("/dev/tty","r") as tty:
            operator_run(account,["./deploy.sh","--satellite"],cwd=repo,tty=tty)
    except (OSError,ValueError,subprocess.SubprocessError):
        state["forwarder"]="failed";dump(ROOT/"state.json",state);raise
    state["forwarder"]="succeeded";dump(ROOT/"state.json",state)

def reconcile(b,state, evidence_path):
    """Record an explicit root-console recovery decision, never automatic replay."""
    require(sys.stdin.isatty() and sys.stdout.isatty(),"trusted local console required")
    raw=read_private(Path(evidence_path))
    evidence=json.loads(raw)
    require(type(evidence) is dict and set(evidence)=={"session","identity","phase","decision","evidence_sha256"}
            and evidence["session"]==b["session"] and evidence["identity"]==b["identity"]
            and isinstance(evidence["evidence_sha256"],str) and re.fullmatch("[a-f0-9]{64}",evidence["evidence_sha256"]),
            "reconciliation evidence mismatch")
    phase,decision=evidence["phase"],evidence["decision"]
    if phase=="ack":
        require(not state["acknowledged"] and not state["steps"] and decision=="verified","ack not unresolved")
    elif phase=="forwarder":
        require(state.get("forwarder") in ("running","failed") and next_phase(state) is None,
                "forwarder not unresolved")
        require(decision in ("verified","not_started_or_rolled_back"),"invalid decision")
    else:
        require(phase in REPOS and state["steps"].get(phase) in ("running","failed"),"installer not unresolved")
        i=REPOS.index(phase)
        require(all(state["steps"].get(n)=="succeeded" for n in REPOS[:i])
                and not any(n in state["steps"] for n in REPOS[i+1:]),"invalid receipt order")
        require(decision in ("verified","not_started_or_rolled_back"),"invalid decision")
    require(input("Type RECONCILE gway-003 "+phase+" "+decision+": ")=="RECONCILE gway-003 "+phase+" "+decision,
            "reconciliation not approved")
    # Store decision and changed state in ONE atomic receipt, preserving old status.
    record={**evidence,"previous":state["acknowledged"] if phase=="ack" else
            state.get("forwarder") if phase=="forwarder" else state["steps"][phase]}
    state.setdefault("reconciliations",[]).append(record)
    if phase=="ack":
        state["acknowledged"]=True
    elif phase=="forwarder":
        if decision=="verified":state["forwarder"]="succeeded"
        else:del state["forwarder"]
    elif decision=="verified":state["steps"][phase]="succeeded"
    else:del state["steps"][phase]
    dump(ROOT/"state.json",state)

def authorize_agentops(b,state,evidence_path):
    """Explicit local approval after installation and independent credential review."""
    require(state["acknowledged"] is True and next_phase(state) is None,
            "all four installations required")
    account=pwd.getpwnam(b["user"])
    require(account.pw_uid==b["uid"] and account.pw_name=="arthe" and account.pw_dir=="/home/arthe",
            "operator identity mismatch")
    require(sys.stdin.isatty() and sys.stdout.isatty(),"local console required")
    revision=b["plan"]["revisions"]["gway-agent-ops"]
    verify_agentops_install(account,revision)
    evidence=json.loads(read_private(Path(evidence_path)))
    require(type(evidence) is dict and set(evidence)=={"session","repositories","credential_scope_verified","evidence_sha256","codex_executable"}
            and evidence["session"]==b["session"] and evidence["repositories"]==b["plan"]["agentops_repositories"]
            and evidence["credential_scope_verified"] is True and re.fullmatch("[a-f0-9]{64}",evidence["evidence_sha256"]),
            "independent restricted credential review required")
    codex=Path(evidence["codex_executable"])
    require(codex.is_absolute() and codex.name=="codex" and ".." not in codex.parts,
            "invalid approved Codex path")
    resolved=codex.resolve(strict=True)
    for p in (codex.parent,resolved.parent,resolved):
        st=p.lstat()
        require(st.st_uid in (0,account.pw_uid) and not st.st_mode&0o022,
                "unsafe Codex path")
    require(resolved.is_file() and resolved.stat().st_mode&0o111,"Codex executable required")
    workspace=AGENTOPS_ROOT/"workspaces"
    private_owner_path(workspace,account.pw_uid,True)
    private_owner_path(AGENTOPS_ROOT/"codex-home",account.pw_uid,True)
    for name in ("auth.json","config.toml"):
        private_owner_path(AGENTOPS_ROOT/"codex-home"/name,account.pw_uid)
    require(json.loads(protected_policy(Path("/etc/gway-remote/executor-identity.json")))=={"user":"arthe"},
            "AgentOps executor mismatch")
    require(input("Type AUTHORIZE AGENTOPS gway-003: ")=="AUTHORIZE AGENTOPS gway-003",
            "authorization refused")
    runtime={"workspace":str(workspace),"agent_executable":str(AGENTOPS_ROOT/"releases"/revision/"bin/agent"),
             "codex_executable":str(codex)}
    publish_policy_once(AGENTOPS_PROVIDER/"agentops.runtime.json",runtime)
    policy={"session":b["session"],"revision":revision,"repositories":evidence["repositories"],
            "evidence_sha256":evidence["evidence_sha256"],"enabled":True,
            "runtime_sha256":hashlib.sha256(protected_policy(AGENTOPS_PROVIDER/"agentops.runtime.json")).hexdigest()}
    publish_policy_once(AGENTOPS_POLICY,policy)
    state["agentops_authorization"]=policy
    dump(ROOT/"state.json",state)

def main():
    os.umask(0o077)
    try:
        if len(sys.argv)==3 and sys.argv[1]=="precheck":
            fresh_guard(sys.argv[2])
            return
        identity()
        ROOT.mkdir(mode=0o700,exist_ok=True)
        st=ROOT.lstat()
        require(stat.S_ISDIR(st.st_mode) and st.st_uid==ROOT_UID and not st.st_mode&0o077,"unsafe receipt directory")
        fd=os.open(ROOT/"lock",os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
        with os.fdopen(fd,"r+") as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            if len(sys.argv)==5 and sys.argv[1]=="prepare":
                prepare(*sys.argv[2:])
                return
            b,state=bound()
            if sys.argv[1:]==["ack"]:
                state["acknowledged"]=True
                dump(ROOT/"state.json",state)
            elif len(sys.argv)==3 and sys.argv[1]=="reconcile":
                reconcile(b,state,sys.argv[2])
            elif sys.argv[1:]==["resume"]:
                install(b,state)
                print("Satellite installers complete; Watchtower execution and Collector commissioning pending.")
            elif len(sys.argv)==3 and sys.argv[1]=="agentops-authorize":
                authorize_agentops(b,state,sys.argv[2])
            elif sys.argv[1:]==["forward"]:
                forward(b,state)
            elif sys.argv[1:]==["status"]:
                print(json.dumps({"node":NODE,"session":b["session"],"revisions":b["plan"]["revisions"],**state}))
            else:
                raise ValueError("unsupported operation")
    except (OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError):
        raise SystemExit("Satellite provisioning blocked; inspect protected receipt and reconcile before retrying.") from None
if __name__=="__main__":
    main()
