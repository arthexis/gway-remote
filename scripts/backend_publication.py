"""Reject superseded manual releases inside the target's existing transaction."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys


def require_forward(source, revision, current, receipt=None):
    def git(*args):
        return subprocess.check_output(
            ["git", "--no-replace-objects", "-C", str(source), *args], text=True).strip()

    if not re.fullmatch("[0-9a-f]{40}", revision) or git("rev-parse", "HEAD") != revision:
        raise ValueError("unexpected backend checkout")
    match = re.fullmatch("releases/([0-9a-f]{40})", os.readlink(current))
    if not match:
        raise ValueError("unexpected backend pointer")
    installed = {match[1]}
    # The verified controller can advance before isolated MCP convergence.
    if receipt is not None:
        try:
            record = receipt.read_text()
        except FileNotFoundError:
            pass  # Initial installation without a controller receipt.
        else:
            installed.add(json.loads(record)["source_sha"])
    for previous in installed:
        if not re.fullmatch("[0-9a-f]{40}", previous):
            raise ValueError("invalid installed backend revision")
        if previous != revision:
            git("merge-base", "--is-ancestor", previous, revision)


if __name__ == "__main__":
    role, revision = sys.argv[1:]
    if role not in ("controller", "watchtower"):
        raise SystemExit(2)
    require_forward(Path(__file__).resolve().parents[1], revision,
                    Path("/opt/gway-mcp/current"),
                    Path("/opt/gway-remote/controller-deployment.json") if role == "controller" else None)
