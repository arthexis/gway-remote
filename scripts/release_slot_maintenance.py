"""Offline maintenance checks and manifest-bound gate helper selection.

These checks are deliberately restrictive. They do not enter rescue mode,
stop processes, or confer authority. An independent local operator must
establish exclusive maintenance; ordinary remote execution is not enough.
"""
import ast
import os
from pathlib import Path
import re
import subprocess

import release_slots as s


def systemctl(*args):
    return subprocess.run(["/usr/bin/systemctl",*args],capture_output=True,
                          text=True,check=True,timeout=10).stdout


def require_rescue():
    for unit in ("rescue.target","multi-user.target","graphical.target"):
        state=systemctl("show",unit,"--property=ActiveState","--value").strip()
        expected="active" if unit=="rescue.target" else "inactive"
        if state!=expected:
            raise RuntimeError("exclusive rescue maintenance required: "+unit)
    jobs=systemctl("list-jobs","--no-legend","--no-pager").strip()
    if jobs and jobs!="No jobs running.":
        raise RuntimeError("systemd jobs pending")


def consumer_pids(root, *, proc=Path("/proc")):
    """Detect visible consumers and inherited paths; never emit arguments/env.

    A process that exits mid-scan is benign. A persistent unreadable process
    is a blocker. Python may have closed its imported files, so the caller
    must ALSO establish exclusive offline maintenance, not rely on this scan.
    """
    root=os.fsencode(str(Path(root)))
    def contains(value):
        return root+b"/" in value or root+b"\x00" in value or value==root
    found=[]
    for p in proc.iterdir():
        if not p.name.isdigit() or int(p.name)==os.getpid():
            continue
        try:
            cmd=(p/"cmdline").read_bytes()
            if not cmd: # kernel thread or exiting zombie
                continue
            if contains(cmd) or contains((p/"environ").read_bytes()):
                found.append(int(p.name))
                continue
            links=[p/"cwd",p/"exe",p/"root",*(p/"fd").iterdir()]
            if any(contains(os.fsencode(os.readlink(link))) for link in links):
                found.append(int(p.name))
                continue
            if contains((p/"maps").read_bytes()):
                found.append(int(p.name))
        except FileNotFoundError:
            # fd churn is not proof of process exit
            if p.exists():
                raise RuntimeError("process changed during consumer scan: "+p.name)
        except PermissionError:
            if p.exists():
                raise RuntimeError("unreadable process during consumer scan: "+p.name)
    return sorted(found)


# A closed-world rescue session is required because an imported Python
# module need not retain a visible file descriptor or a path in argv.
# These are host OS maintenance daemons, not arbitrary interpreter paths.
BASE_DAEMONS={
    "/usr/lib/systemd/systemd","/usr/lib/systemd/systemd-journald",
    "/usr/lib/systemd/systemd-udevd","/usr/lib/systemd/systemd-logind",
    "/usr/lib/systemd/systemd-resolved","/usr/lib/systemd/systemd-networkd",
    "/usr/lib/systemd/systemd-timesyncd","/usr/lib/systemd/systemd-sulogin-shell",
    "/usr/sbin/sulogin","/usr/sbin/agetty","/usr/bin/dbus-daemon",
    "/usr/bin/dbus-broker","/usr/bin/dbus-broker-launch","/usr/sbin/rsyslogd",
}


def require_exclusive_processes(proc=Path("/proc")):
    """Refuse every unknown live userspace process, even if paths are hidden."""
    def fields(path):
        return (path/"stat").read_text().rsplit(")",1)[1].split()
    ancestors={os.getpid(),1}
    pid=os.getpid()
    for _ in range(128):
        parent=int(fields(proc/str(pid))[1])
        if parent<=1:
            break
        if parent in ancestors:
            raise RuntimeError("invalid maintenance process ancestry")
        parent_proc=proc/str(parent)
        executable=os.readlink(parent_proc/"exe")
        cgroup=(parent_proc/"cgroup").read_text()
        if ("sshd" in Path(executable).name or "gway-exec-" in cgroup):
            raise RuntimeError("remote/executor ancestry cannot authorize offline maintenance")
        ancestors.add(parent)
        pid=parent
    else:
        raise RuntimeError("maintenance process ancestry bound exceeded")
    for p in proc.iterdir():
        if not p.name.isdigit() or int(p.name) in ancestors:
            continue
        try:
            values=fields(p)
            if values[0]=="Z" or int(values[6])&0x00200000:
                continue  # zombie or PF_KTHREAD, neither imports application code
            exe=os.readlink(p/"exe")
            if exe not in BASE_DAEMONS:
                raise RuntimeError("unclassified userspace process: "+p.name)
            info=(p/"exe").stat()
            if info.st_uid!=0 or info.st_mode&0o022:
                raise RuntimeError("untrusted maintenance daemon: "+p.name)
        except FileNotFoundError:
            if p.exists():
                raise RuntimeError("process identity changed: "+p.name)
        except PermissionError:
            if p.exists():
                raise RuntimeError("process identity unreadable: "+p.name)
    return True


def require_quiescence(root):
    if os.environ.get("SSH_CONNECTION") or os.environ.get("SSH_TTY"):
        raise RuntimeError("independent local maintenance session required")
    require_rescue()
    # All active GWay units and user managers must be stopped. This is
    # intentionally stricter than checking only the two gateway services.
    units=systemctl("list-units","--all","--plain","--no-legend","--no-pager",
        "--state=active,activating,deactivating,reloading,maintenance")
    for line in units.splitlines():
        name=line.split()[0] if line.split() else ""
        if re.match(r"(gway-|agentops|user@[0-9]+\.service)",name,re.I):
            raise RuntimeError("consumer unit or user manager active: "+name)
    # Inspect populated transient worker cgroups even after the user
    # manager disappears. A missing unified hierarchy is not evidence.
    cgroup=Path("/sys/fs/cgroup")
    if not (cgroup/"cgroup.controllers").is_file():
        raise RuntimeError("unified cgroup hierarchy unavailable")
    def fail(error):
        raise error
    for index,(folder,dirs,_) in enumerate(os.walk(cgroup,onerror=fail)):
        if index>=16384:
            raise RuntimeError("cgroup scan bound exceeded")
        if re.fullmatch(r"gway-exec-[0-9a-f]{32}\.service",Path(folder).name):
            try:
                data=(Path(folder)/"cgroup.events").read_text().splitlines()
            except FileNotFoundError:
                if Path(folder).exists():
                    raise
                continue
            if [x for x in data if x.startswith("populated ")]!=["populated 0"]:
                raise RuntimeError("executor cgroup still populated")
    require_exclusive_processes()
    consumers=consumer_pids(root)
    if consumers:
        raise RuntimeError("runtime consumers still active: "+",".join(map(str,consumers)))
    return True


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
