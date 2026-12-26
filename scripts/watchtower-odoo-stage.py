#!/usr/bin/env python3
"""Fixed owner operation: stage only the reviewed Odoo reader on Watchtower."""
import base64
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import subprocess
import sys
import tempfile

REPO = "arthexis/odoo-gelectriic"
STAGED = {
    "ansible/watchtower-read.yml": "100644",
    "bin/odoo-mcp": "100755",
    "bin/odoo-watchtower-read": "100755",
    "bin/odoo-quotation-search": "100755",
    "bin/odoo-blog": "100644",
    "bin/odoo-template-quotation": "100755",
    "deploy/gway-odoo-local-read.service": "100644",
    "deploy/gway-odoo-local-read.socket": "100644",
}
SSH = ("ssh", "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
       "-o", "ConnectTimeout=8", "gelectriic.com")
MAX_FILE = 192 * 1024


def execute(*argv, payload=None, timeout=20):
    return subprocess.run(argv, input=payload, capture_output=True, check=True,
                          timeout=timeout).stdout


def github(path):
    return json.loads(execute("gh", "api", "repos/" + REPO + "/" + path))


def blob(data, expected):
    if not re.fullmatch(r"[0-9a-f]{40}", expected):
        raise ValueError("invalid Git object ID")
    if type(data) is not str or len(data) > (MAX_FILE * 2):
        raise ValueError("oversized Git blob")
    raw = base64.b64decode(data.replace("\n", ""), validate=True)
    if not 0 < len(raw) <= MAX_FILE:
        raise ValueError("invalid Git blob size")
    actual = hashlib.sha1(f"blob {len(raw)}\0".encode() + raw).hexdigest()
    if actual != expected:
        raise ValueError("Git blob verification failed")
    return raw


def read_pinned_files(revision):
    if github("branches/main")["commit"]["sha"] != revision:
        raise ValueError("Odoo main has moved")
    runs = github(f"actions/runs?head_sha={revision}&event=push&per_page=15")["workflow_runs"]
    if not any(run.get("head_sha") == revision and run.get("head_branch") == "main"
               and run.get("name") == "Tests" and run.get("conclusion") == "success"
               for run in runs):
        raise PermissionError("reviewed Odoo main Tests workflow is not green")
    commit = github(f"git/commits/{revision}")
    if commit.get("sha") != revision:
        raise ValueError("unverified Odoo commit")
    tree_id = commit["tree"]["sha"]
    if not re.fullmatch(r"[0-9a-f]{40}", tree_id):
        raise ValueError("invalid tree")
    tree = github(f"git/trees/{tree_id}?recursive=1")
    if tree.get("truncated") is not False or tree.get("sha") != tree_id:
        raise ValueError("incomplete Git tree")
    selected = {row["path"]: row for row in tree["tree"] if row["path"] in STAGED}
    if set(selected) != set(STAGED):
        raise ValueError("reviewed stage files missing")
    files = {}
    for path, mode in STAGED.items():
        row = selected[path]
        if row["mode"] != mode or row["type"] != "blob":
            raise ValueError("unexpected deploy source mode")
        item = github("git/blobs/" + row["sha"])
        if item.get("sha") != row["sha"] or item.get("encoding") != "base64":
            raise ValueError("unverified Odoo source blob")
        data = blob(item["content"], row["sha"])
        files[path] = {"sha": row["sha"], "base64": base64.b64encode(data).decode("ascii")}
    if github("branches/main")["commit"]["sha"] != revision:
        raise ValueError("Odoo main changed during staging")
    return files


def stage_watchtower(revision, files):
    if pwd.getpwuid(os.geteuid()).pw_name != "ubuntu" or set(files) != set(STAGED):
        raise PermissionError("unapproved Watchtower checkout")
    execute("systemctl", "is-active", "--quiet", "gway-mcp-gateway.service")
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix="gway-odoo-watchtower-", dir="/tmp") as tmp:
        source = Path(tmp)
        for path in STAGED:
            item = files[path]
            payload = blob(item["base64"], item["sha"])
            dest = source / path
            dest.parent.mkdir(exist_ok=True)
            dest.write_bytes(payload)
        (source / "reviewed-revision").write_text(revision + "\n")
        def socket_active():
            state = subprocess.run(["systemctl", "is-active", "--quiet", "gway-odoo-local-read.socket"],
                                   check=False, capture_output=True, timeout=5)
            if state.returncode not in (0, 3, 4):
                raise RuntimeError("unverified socket state")
            return state.returncode == 0
        reader_fd = reader_transaction()
        original = socket_active()
        # The timeout belongs to the descriptor holder, not its SSH caller.
        # Load the same pinned helper in this SSH publisher, without its CLI.
        helper = {"__name__": "odoo_publisher"}
        exec(SUPERVISOR, helper)
        helper["publish"](["/usr/bin/python3", "-IB", "-c", SUPERVISOR, str(reader_fd), "100",
                "ansible-playbook", "-i", "localhost,", "-c", "local",
                str(source / "ansible/watchtower-read.yml"), "-e", "odoo_target=watchtower",
                "-e", "odoo_reviewed_transfer=true", "-e", "odoo_revision=" + revision],
                reader_fd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if socket_active() != original:
            raise RuntimeError("stage unexpectedly changed active service")
        print("watchtower_odoo_staged=" + revision, flush=True)


def main():
    remote = sys.argv[1:2] == ["watchtower"]
    args = sys.argv[2:] if remote else sys.argv[1:]
    if len(args) != 1 or not re.fullmatch(r"[0-9a-f]{40}", args[0]):
        raise ValueError("require exact Odoo revision")
    revision = args[0]
    if remote:
        stage_watchtower(revision, FILES)
        return
    if (pwd.getpwuid(os.geteuid()).pw_name != "arthe"
            or execute("hostname", "-s").strip() != b"gway-001"):
        raise PermissionError("unapproved owner runner")
    files = read_pinned_files(revision)
    # Only verified code bytes cross the established, pinned operator channel.
    # Never forward the GitHub credential, Odoo records, or any runtime secret.
    source = Path(__file__)
    guard = source.with_name("odoo_reader_transaction.py").read_text()
    supervisor = source.with_name("ansible_transaction.py").read_text()
    code = ("SUPERVISOR = " + repr(supervisor) + "\nFILES = " + repr(files) + "\n" + guard + "\n" + source.read_text()).encode()
    data = execute(*SSH, "/usr/bin/python3 -I - watchtower " + revision, payload=code, timeout=120)
    receipt = "watchtower_odoo_staged=" + revision
    if data.decode().splitlines().count(receipt) != 1:
        raise RuntimeError("no unique Watchtower Odoo stage receipt")
    print(receipt, flush=True)


if __name__ == "__main__":
    try:
        main()
    except (OSError, KeyError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print("watchtower_odoo_stage_failed=" + type(error).__name__, file=sys.stderr)
        raise SystemExit(2) from None
