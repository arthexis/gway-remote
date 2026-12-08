"""Managed consumer lifecycle and manifest-bound gate helper selection."""
import ast
import hashlib
import stat
import os
from pathlib import Path
import re
import subprocess
import tempfile

import release_slots as s


def systemctl(*args):
    return subprocess.run(["/usr/bin/systemctl",*args],capture_output=True,
                          text=True,check=True,timeout=10).stdout


# Explicit inventory is a supported deployment contract, not a host-wide
# process audit. The inventory is provisioned by the reviewed installer.
INVENTORY=".slot-consumers.json"
BLOCK=".slot-start-blocked"
VERIFY_BLOCK=".slot-verify-blocked"
VERIFY_UNITS={"gway-mcp-gateway.service","gway-mcp-link.service"}
ENTRY_LOCK=".slot-entry.lock"
UNIT_NAME=re.compile(r"(?:gway-[A-Za-z0-9_.@-]+|agentops-[A-Za-z0-9_.@-]+)[.](?:service|timer|socket|path)")


def inventory(root):
    path=Path(root)/INVENTORY
    s._safe(path)
    if path.stat().st_size>65536:
        raise ValueError("consumer inventory too large")
    data=__import__("json").loads(path.read_bytes())
    if (type(data) is not dict or set(data) not in ({"version","units","entrypoints"},{"version","units","user_units","entrypoints"})
            or data["version"]!=1 or type(data["units"]) is not list
            or type(data["entrypoints"]) is not list):
        raise ValueError("invalid managed consumer inventory")
    units=data["units"]
    if (len(units)>128 or any(not isinstance(n,str) or not UNIT_NAME.fullmatch(n) for n in units)
            or units!=sorted(set(units))):
        raise ValueError("invalid managed systemd unit names")
    user_units=data.get("user_units",{})
    if type(user_units) is not dict or len(user_units)>16:
        raise ValueError("invalid user unit inventory")
    import pwd
    for user,names in user_units.items():
        if (not isinstance(user,str) or not re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}",user)
                or pwd.getpwnam(user).pw_uid==0 or type(names) is not list
                or len(names)>128 or any(not isinstance(n,str) or not UNIT_NAME.fullmatch(n) for n in names)
                or names!=sorted(set(names))):
            raise ValueError("invalid managed user unit")
    # Direct CLI/protocol consumers need a stable pre-import entry fence.
    # Do not certify a legacy forced command just because its ledger is idle.
    if len(data["entrypoints"])>16:
        raise ValueError("entrypoint inventory too large")
    digests={}
    for path in data["entrypoints"]:
        if not isinstance(path,str) or not Path(path).is_absolute():
            raise ValueError("invalid entrypoint evidence")
        s._safe(Path(path))
        raw=Path(path).read_bytes()
        if len(raw)>65536 or b"gway-slot-entry-v1" not in raw:
            raise RuntimeError("managed entrypoint fence not provisioned")
        digests[path]=hashlib.sha256(raw).hexdigest()
    # Verify the actual dedicated SSH relay policy when installed, rather
    # than treating the mere presence of a launcher as configuration proof.
    relay=Path("/etc/ssh/sshd_config.d/40-gway-exec-relay.conf")
    if Path(root)==Path("/opt/gway-remote") and os.path.lexists(relay):
        s._safe(relay)
        launcher=Path(root)/"scripts/slot-entry.py"
        expected="/usr/bin/python3 -I "+str(launcher)+" "+str(root)
        policy=relay.read_bytes()
        sudo=Path("/etc/sudoers.d/gway-exec-relay")
        s._safe(sudo)
        grant=sudo.read_bytes()
        digests[str(sudo)]=hashlib.sha256(grant).hexdigest()
        digests[str(relay)]=hashlib.sha256(policy).hexdigest()
        commands=[line.strip() for line in policy.decode().splitlines() if line.strip().startswith("ForceCommand ")]
        if (str(launcher) not in data["entrypoints"] or len(commands)!=1
                or not commands[0].endswith(" "+expected)):
            raise RuntimeError("legacy relay entrypoint requires guarded provisioning")
        match=re.fullmatch(r"ForceCommand /usr/bin/sudo -n -u ([a-z_][a-z0-9_-]*) "+re.escape(expected),commands[0])
        if match is None or match[1] in ("root","gway-relay"):
            raise RuntimeError("invalid guarded relay account")
        active=[line.strip() for line in grant.decode().splitlines()
                if line.strip() and not line.lstrip().startswith("#")]
        if active!=["gway-relay ALL=("+match[1]+") NOPASSWD: "+expected]:
            raise RuntimeError("guarded relay sudo policy mismatch")

    # The isolated file reader is a separate supported privileged entry.
    # Until its fixed caller and sudo policy are migrated together, it
    # must not be silently omitted from a node's quiescence contract.
    reader=Path("/etc/sudoers.d/gway-mcp-file-reader")
    if Path(root)==Path("/opt/gway-remote") and os.path.lexists(reader):
        s._safe(reader)
        raise RuntimeError("separate file-reader entrypoint requires guarded handoff")
    data["entrypoint_digests"]=digests
    lock=Path(root)/ENTRY_LOCK
    s._safe(lock)
    info=lock.stat()
    if stat.S_IMODE(info.st_mode)!=0o644:
        raise PermissionError("stable entry lock must be root-owned 0644")
    data["entry_lock_identity"]=[info.st_dev,info.st_ino]
    return data


def entry_lock(root):
    """Serialize with stable shared-lock entrypoints before any slot mutation."""
    import fcntl
    path=Path(root)/ENTRY_LOCK
    s._safe(path)
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
    try:
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
    except BaseException:
        os.close(fd)
        raise
    return fd


def require_independent():
    # Reject only the updater itself running in a GWay execution unit:
    # stopping/draining one's own worker cannot be a successful update.
    if "gway-exec-" in Path("/proc/self/cgroup").read_text():
        raise RuntimeError("cannot update from a managed execution worker")


def unit_parts(key):
    if key.startswith("user:"):
        _,user,name=key.split(":",2)
        return user,name
    return None,key


def managedctl(key,verb,*args):
    user,name=unit_parts(key)
    prefix=("--user","--machine="+user+"@.host") if user else ()
    return systemctl(*prefix,verb,name,*args)


def unit_status(name):
    raw=managedctl(name,"show","--property=LoadState,ActiveState,SubState,MainPID,ControlGroup,FragmentPath,Job")
    result=dict(line.split("=",1) for line in raw.splitlines() if "=" in line)
    if result.get("LoadState")!="loaded" or not result.get("FragmentPath"):
        raise RuntimeError("managed unit not loaded: "+name)
    if result.get("ActiveState") not in ("active","inactive","failed","activating","deactivating","reloading"):
        raise RuntimeError("unknown managed unit state: "+name)
    return result


def snapshot(root):
    data=inventory(root)
    states={}
    keys=list(data["units"])
    keys.extend("user:"+user+":"+name for user,names in data.get("user_units",{}).items() for name in names)
    for name in keys:
        info=unit_status(name)
        if info["ActiveState"] not in ("active","inactive"):
            raise RuntimeError("managed unit not in stable state: "+name)
        states[name]={"active":info["ActiveState"]=="active","fragment":info["FragmentPath"],
                      "cgroup":info.get("ControlGroup","")}
    return {"inventory":data,"states":states}


def _sync_marker(path):
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o644)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    s.sync_dir(path.parent)


def _dropin(root,key,unit_root,user_unit_root):
    user,name=unit_parts(key)
    folder=(user_unit_root if user else unit_root)/(name+".d")
    path=folder/"90-gway-slot-maintenance.conf"
    marker=VERIFY_BLOCK if not user and name in VERIFY_UNITS else BLOCK
    content=("[Unit]\nConditionPathExists=!"+str(root/marker)+"\n").encode()
    return folder,path,content


def block_start(root,record,*,unit_root=Path("/etc/systemd/system"),user_unit_root=Path("/etc/systemd/user")):
    root=Path(root)
    if inventory(root)!=record["inventory"]:
        raise RuntimeError("consumer inventory changed")
    for flag in (BLOCK,VERIFY_BLOCK):
        marker=root/flag
        if not os.path.lexists(marker):
            _sync_marker(marker)
        s._safe(marker)
    for name in record["states"]:
        folder,path,content=_dropin(root,name,unit_root,user_unit_root)
        folder.mkdir(mode=0o755,exist_ok=True)
        s._safe(folder,True)
        if os.path.lexists(path):
            s._safe(path)
            if path.read_bytes()!=content:
                raise RuntimeError("managed startup drop-in conflict: "+name)
        else:
            fd,tmp=tempfile.mkstemp(prefix=".slot-dropin-",dir=folder)
            try:
                with os.fdopen(fd,"wb") as stream:
                    stream.write(content)
                    os.fchmod(stream.fileno(),0o644)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(tmp,path)
                s.sync_dir(folder)
                s.sync_dir(folder.parent)
            finally:
                Path(tmp).unlink(missing_ok=True)
    systemctl("daemon-reload")
    for user in record["inventory"].get("user_units",{}):
        systemctl("--user","--machine="+user+"@.host","daemon-reload")
    for name in record["states"]:
        # Confirm systemd has loaded the guard, not merely that a file exists.
        _,path,_=_dropin(root,name,unit_root,user_unit_root)
        paths=managedctl(name,"show","--property=DropInPaths","--value").split()
        if not paths or paths[-1]!=str(path):
            raise RuntimeError("startup barrier not loaded: "+name)


def stop_consumers(root,record,*,unit_root=Path("/etc/systemd/system"),user_unit_root=Path("/etc/systemd/user")):
    block_start(root,record,unit_root=unit_root,user_unit_root=user_unit_root)
    # Stop triggers before services; leave unrelated timers/services alone.
    names=sorted(record["states"],key=lambda n:(n.endswith(".service"),n))
    for name in names:
        if unit_status(name)["ActiveState"]!="inactive":
            managedctl(name,"stop")
    return require_quiescence(root,record,unit_root=unit_root,user_unit_root=user_unit_root)


def require_quiescence(root,record,*,unit_root=Path("/etc/systemd/system"),user_unit_root=Path("/etc/systemd/user")):
    require_independent()
    root=Path(root)
    if inventory(root)!=record["inventory"] or not all((root/flag).is_file() for flag in (BLOCK,VERIFY_BLOCK)):
        raise RuntimeError("managed startup barrier absent or inventory changed")
    for name,original in record["states"].items():
        info=unit_status(name)
        if (info["FragmentPath"]!=original["fragment"] or info["ActiveState"]!="inactive"
                or info.get("MainPID")!="0" or info.get("Job","") not in ("","0","0 /")):
            raise RuntimeError("managed consumer not stopped: "+name)
        _,path,content=_dropin(root,name,unit_root,user_unit_root)
        if not path.is_file() or path.read_bytes()!=content or managedctl(name,"show","--property=DropInPaths","--value").split()[-1:]!=[str(path)]:
            raise RuntimeError("managed startup barrier not loaded: "+name)
        # Only inspect the managed unit's cgroup, never unrelated processes.
        groups={info.get("ControlGroup",""),original["cgroup"]}-{""}
        for group in groups:
            if not group.startswith("/") or ".." in Path(group).parts:
                raise RuntimeError("invalid managed control group")
            path=Path("/sys/fs/cgroup")/group.lstrip("/")
            if path.exists() and "populated 0" not in (path/"cgroup.events").read_text().splitlines():
                raise RuntimeError("managed consumer cgroup populated: "+name)
    return True


def restore_consumers(root,record,*,verification=False):
    root=Path(root)
    if inventory(root)!=record["inventory"]:
        raise RuntimeError("consumer inventory changed")
    names=record["states"]
    if verification:
        names={n:v for n,v in names.items() if n in VERIFY_UNITS}
        if set(names)!=VERIFY_UNITS:
            raise RuntimeError("Watchtower service inventory incomplete")
    for flag in ((VERIFY_BLOCK,) if verification else (BLOCK,VERIFY_BLOCK)):
        (root/flag).unlink(missing_ok=True)
    s.sync_dir(root)
    for name in sorted(names,key=lambda n:(not n.endswith(".service"),n)):
        desired=record["states"][name]["active"]
        info=unit_status(name)
        if info["FragmentPath"]!=record["states"][name]["fragment"]:
            raise RuntimeError("managed unit fragment changed: "+name)
        if desired and info["ActiveState"]!="active":
            managedctl(name,"start")
        elif not desired and info["ActiveState"]!="inactive":
            managedctl(name,"stop")
    for name,state in names.items():
        # Oneshot services can complete during verification; fail closed
        # rather than silently certify a different state.
        if unit_status(name)["ActiveState"]!=("active" if state["active"] else "inactive"):
            raise RuntimeError("managed service restoration not verified: "+name)


def helper_capability(package,kind):
    name="node_exec_update_gate.py" if kind=="node" else "watchtower_exec_update_gate.py"
    path=package/"gway_remote"/name
    if not path.is_file():
        return None
    s._safe(path)
    if kind=="watchtower":
        # Require the current auxiliary-aware transition contract; legacy
        # helpers without this function are not valid for a slot transition.
        tree=ast.parse(path.read_text())
        names={n.name for n in tree.body if isinstance(n,ast.FunctionDef)}
        return 2 if "transition_all" in names else None
    tree=ast.parse(path.read_text())
    values={}
    for stmt in tree.body:
        if isinstance(stmt,ast.Assign):
            for target in stmt.targets:
                if isinstance(target,ast.Name) and target.id in ("GATE_CAPABILITY_VERSION","GATE_RUNTIME_BUDGETS"):
                    if target.id in values:
                        raise ValueError("duplicate gate capability")
                    values[target.id]=ast.literal_eval(stmt.value)
    if (type(values.get("GATE_CAPABILITY_VERSION")) is not int
            or values["GATE_CAPABILITY_VERSION"]<2
            or values.get("GATE_RUNTIME_BUDGETS")!=(60,300,900)):
        return None
    return values["GATE_CAPABILITY_VERSION"]


def choose_helper(root,kind,identity=None):
    """Resolve by verified manifest identity, never a persisted mutable path."""
    choices=[]
    for name in ("current","previous",s.STAGING):
        package=Path(root)/name
        if not os.path.lexists(package):
            continue
        evidence=s.inspect(package)
        if identity is not None and evidence!=identity:
            continue
        version=helper_capability(package,kind)
        if version is not None:
            choices.append((version,package,evidence))
    if not choices:
        raise RuntimeError("compatible sealed gate helper unavailable")
    _,package,evidence=max(choices,key=lambda item:item[0])
    return package,evidence
