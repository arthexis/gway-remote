"""Disposable Ubuntu runner only. Both revisions and all data are synthetic."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("app", "deploy/abb/arthexis-activate.py")
app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(app)
rev = sys.argv[1]
target = app.ROOT / "releases" / rev / "source"
old = (app.ROOT / "current").resolve()
fixture = (target / "transition/v4/fixture.py").read_text()


def manage(source, *args):
    subprocess.run(["runuser", "-u", "arthexis", "--", "env", "ARTHEXIS_DATA_DIR=/var/lib/arthexis",
                    str(source / ".venv/bin/python"), "manage.py", *args], check=True,
                   cwd=source, stdout=subprocess.DEVNULL)


os.umask(0o077)
manage(old, "migrate", "--noinput")
manage(old, "seed_annual")
manage(old, "seed_bitacoras")
manage(old, "shell", "-c", "legacy=True\n" + fixture)
app.atomic_file(app.MANIFEST, json.dumps(app.registration(old)).encode())
app.run("systemctl", "start", app.SERVICE)
app.ready(old)
app.run("systemctl", "enable", "--now", app.DRIVE)
point = app.point


def fail_after_selection(selected):
    point(selected)
    if str(selected) == str(target):
        raise RuntimeError("injected pointer failure")


with patch.object(app, "point", fail_after_selection):
    try:
        app.handoff(rev)
    except RuntimeError as error:
        if str(error) != "injected pointer failure":
            raise
    else:
        raise AssertionError("missing interruption")
app.ready(old)
assert app.enabled(app.DRIVE, "is-active")
assert json.loads(app.MANIFEST.read_bytes()) == app.registration(old)
assert app.generation(app.DB) == 2
assert not (app.ROOT / ".activation-pending").exists()
# Preserve the failed attempt. Use separate synthetic custody for the success case.
app.BACKUPS = app.BACKUPS / "independent"
app.BACKUPS.mkdir()
app.handoff(rev)
assert app.generation(app.DB) == 4
assert not app.enabled(app.DRIVE, "is-enabled")
assert not app.enabled(app.DRIVE, "is-active")
assert app.enabled(app.PUBLIC, "is-active")
manage(target, "shell", "-c", "legacy=False\n" + fixture)
app.handoff(rev)
assert json.loads(app.MANIFEST.read_bytes()) == app.registration(target)
