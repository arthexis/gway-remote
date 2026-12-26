"""Disposable Actions VM only. Real user service, release stage, root and owner."""
from contextlib import ExitStack
import fcntl
import json
import os
from pathlib import Path
import pwd
import secrets
import subprocess
import sys
import time

from tests.support.legacy_box import box_rehearsal as r

unit = "box-initial-ci.service"
op = "publisher:repo"
src = Path("rehearsal/gway-repo").resolve()


def ident(p):
    st = p.stat()
    return [st.st_dev, st.st_ino]


def refuse(fn):
    try:
        fn()
    except (ValueError, KeyError):
        return
    raise AssertionError("unverified generation")


def owner():
    sys.path.insert(0, str(src / "src"))
    from gway_repo import release_guard
    from tests.support.legacy_box import box_release_proof, box_writer_runtime

    spec = json.loads(input())
    root = Path.home() / ".local/share/gway-repo"
    with ExitStack() as stack:
        observe = stack.enter_context(release_guard.inventory(root))
        for row in spec["writers"][1:]:
            stream = stack.enter_context(open(row["lock"], "rb"))
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        while True:
            command = input()
            if command == "end":
                return
            if command == "unlock":
                fcntl.flock(stream, fcntl.LOCK_UN)
                print("unlocked", flush=True)
                continue
            current = observe()
            assert current["releases"] == 1 and not current["pending"] and not current["staging"]
            pin = spec["effects"][0]["sequence"]
            tip = box_release_proof.sequence(root, ident(root / ".deploy.lock"), pin)
            samples = {op: [command, r.digest([tip, current])]}
            live = box_writer_runtime.sample(spec["effects"][1:], spec["writers"], {"groups": {}}, samples,
                                             spec["deadline_ns"])
            print(json.dumps([samples, live]), flush=True)


def main():
    uid = int(os.environ["SUDO_UID"])
    account = pwd.getpwuid(uid)
    home = Path(account.pw_dir)
    root = home / ".local/share/gway-repo"
    runtime = "/run/user/" + str(uid)
    options = dict(user=uid, group=account.pw_gid, extra_groups=[],
                   env=dict(HOME=str(home), XDG_RUNTIME_DIR=runtime, PATH="/usr/bin:/bin"))
    def ctl(action):
        subprocess.run(["systemctl", "--user", action, unit], check=True, timeout=5, **options)
    revision = subprocess.check_output(["git", "-C", src, "rev-parse", "HEAD"], text=True, **options).strip()
    log = root / ".release-events-v1"
    raw = log.read_bytes()
    sequence = dict(generation=json.loads(raw.splitlines()[0])["generation"],
                    tip=r.sha(raw), identity=ident(log), events=2)
    roles = ["external_workspace", "direct_install", "ansible"]
    writers = []
    entries = []
    for name in [op] + roles:
        path = root / (".deploy.lock" if name == op else name)
        row = dict(operation=name, resource="@base", kind="publish", lock=str(path), identity=ident(path))
        writers.append(row)
        if name == op:
            continue
        target = src / {"direct_install": "deploy.sh", "ansible": "ansible/provider.yml",
                        "external_workspace": "src/gway_repo/release_guard.py"}[name]
        manager = None
        programs = [dict(path=str(target), sha256=r.sha(target.read_bytes()))]
        if name == "external_workspace":
            fragment = home / ".config/systemd/user" / unit
            manager = dict(name=unit, manager="user", fragment_sha256=r.sha(fragment.read_bytes()))
            files = sorted(fragment.with_name(unit + ".d").glob("*.conf"))
            assert len(files) == 3
            manager["drop_in_paths"] = list(map(str, files))
            programs.extend(dict(path=str(p), sha256=r.sha(p.read_bytes())) for p in files)
        entries.append(dict(operation=name, binding=r.digest(row), unit=manager, outcome=dict(publisher=op),
                            programs=programs))
    effects = [dict(method="owner-release-v1", operations=[op], external=roles[0], sequence=sequence),
               dict(method="held-writer-v1", operations=roles, entries=entries)]
    executable = root / "releases" / revision / "bin/gway-repo-mcp"
    registration = dict(source_id="repo", revision=revision, executable=str(executable),
                        argv=[str(executable)])
    pins = dict(selection=r.digest(writers), policy=r.digest(roles), registry=r.digest(registration))
    deadline = time.monotonic_ns() + 24000000000
    initial = dict(contract="held-current-v1", bindings={op: {role:[role] for role in roles}},
                   expires=deadline, **pins)
    node = os.uname().nodename.split(".")[0]
    data = dict(uid=uid, node=node, boot=r.boot(), registry=pins["registry"], initial=initial,
                effects=effects, writers=writers, system_units=[])
    directory = Path(subprocess.check_output(["mktemp", "-d", "/run/box-init.XXXXXXXX"], text=True).strip())
    registered = directory / "repo.json"
    registered.write_bytes(json.dumps(registration).encode())
    registered.chmod(0o600)
    path = directory / "inventory"
    path.write_bytes(json.dumps(data).encode())
    path.chmod(0o600)
    spec = dict(data, inventory_path=str(path), inventory_sha256=r.sha(path.read_bytes()),
                deadline_ns=deadline, selection=pins["selection"], policy=pins["policy"])
    pin = r.digest(spec)
    refuse(lambda: r.inventory(spec))
    refuse(lambda: r.enroll(dict(spec, initial=dict(initial, bindings={op: {}}))))
    assert r.inventory(spec, initializing=True) == writers
    with subprocess.Popen(["/usr/bin/python3", "-B", "-m", "tests.support.box_initial_join", "owner"],
                          text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE, **options) as proc:
        def request(command):
            print(command, file=proc.stdin, flush=True)
        request(json.dumps(spec))
        issuer = r.InitialCheckpoint(proc, spec, pin)
        rejected = r.InitialCheckpoint(proc, spec, pin)
        assert issuer.checkpoint is None
        for step in range(3):
            request(revision)
            samples, live = json.loads(proc.stdout.readline())
            challenge = secrets.token_hex(32)
            assert r.inventory(spec, initializing=True) == writers
            registrations = {op: r.sha(r.protected(registered))}
            issuer.sample(challenge, samples, live, registrations)
            if step == 0:
                rejected.sample(challenge, samples, live, registrations)
                refuse(lambda: rejected.sample(challenge, samples, live, registrations))
                assert rejected.closed and rejected.checkpoint is None
        assert r.HEX.fullmatch(issuer.checkpoint)
        request("end")
        assert proc.wait(5) == 0
        assert r.HEX.fullmatch(issuer.seal())
        refuse(issuer.seal)
    with subprocess.Popen(["/usr/bin/python3", "-B", "-m", "tests.support.box_initial_join", "owner"],
                          text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE, **options) as proc:
        request(json.dumps(spec))
        request(revision)
        samples, live = json.loads(proc.stdout.readline())
        rejected = r.InitialCheckpoint(proc, spec, pin)
        ctl("start")
        refuse(lambda: rejected.sample(secrets.token_hex(32), samples, live, registrations))
        assert rejected.closed and rejected.checkpoint is None
        ctl("stop")
        request("unlock")
        assert proc.stdout.readline().strip() == "unlocked"
        refuse(lambda: r.kernel_locks(proc.pid, spec))
        request("end")
        assert proc.wait(5) == 0
        refuse(rejected.seal)
    print("Root held checkpoint verified. Active service, missing lock, incomplete coverage and replay refused")


if __name__ == "__main__":
    if sys.argv[1:] == ["owner"]:
        assert os.getuid() != 0
        owner()
    elif os.geteuid() == 0:
        main()
    else:
        assert os.environ["GITHUB_ACTIONS"] == "true"
        home = Path.home()
        path = home / ".config/systemd/user" / unit
        with path.open("x") as f:
            f.write("[Service]\nExecStart=/usr/bin/sleep 120\nKillMode=control-group\n")
        directory = path.with_name(unit + ".d")
        directory.mkdir(mode=0o700)
        for number in (10, 20, 30):
            (directory / f"{number}-limits.conf").write_text(f"[Service]\nTimeoutStopSec={number}\n")
        subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
        subprocess.run(["systemctl", "--user", "show", "--all", "--property=Id,LoadState,"
                        "ActiveState,SubState,Job,MainPID,ControlPID,ControlGroup,NeedDaemonReload,"
                        "DropInPaths,StateChangeTimestampMonotonic,KillMode", unit], check=True)
        rev = subprocess.check_output(["git", "-C", src, "rev-parse", "HEAD"], text=True).strip()
        subprocess.run(["bash", src / "deploy.sh", "--expected-sha", rev], check=True)
        for role in ("direct_install", "ansible", "external_workspace"):
            (home / ".local/share/gway-repo" / role).touch(mode=0o600, exist_ok=False)
        subprocess.run(["sudo", "-n", "/usr/bin/python3", "-B", "-m", "tests.support.box_initial_join"],
                       check=True, timeout=30)
