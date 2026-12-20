#!/usr/bin/env python3
"""CI contract: Ansible must render templated systemd units before installation."""
from pathlib import Path
import re
import subprocess
import tempfile

import yaml
from jinja2 import Environment, StrictUndefined

ROOT = Path(__file__).resolve().parents[1]
role = ROOT / "ansible/roles/gway_remote/tasks"


def static_tasks(path):
    for task in yaml.safe_load(path.read_text()):
        if "ansible.builtin.import_tasks" in task:
            # The phase imports are fixed siblings and unconditional; retain
            # the same checks on relocated tasks rather than only main.yml.
            assert set(task) == {"name", "ansible.builtin.import_tasks"}
            imported = task["ansible.builtin.import_tasks"]
            assert re.fullmatch(r"[a-z0-9-]+\.yml", imported)
            yield from static_tasks(role / imported)
        else:
            yield task


tasks = list(static_tasks(role / "main.yml"))
auxiliary = next(t for t in tasks if t.get("ansible.builtin.include_tasks") == "appliance-auxiliary.yml")
assert auxiliary.get("when") == "not (gway_remote_minimal_bootstrap | default(false) | bool)"
tasks += yaml.safe_load((role / "appliance-auxiliary.yml").read_text())
units = ["gway-remote-health.service", "gway-remote-health.timer"]
install = next(t for t in tasks if t.get("name") == "Install GitHub Health collector systemd units")
assert "ansible.builtin.template" in install, "Systemd Jinja units must use ansible.builtin.template"
assert install.get("loop") == units, "Check all installed GitHub Health units"
for task in tasks:
    if "ansible.builtin.copy" not in task:
        continue
    src = task["ansible.builtin.copy"].get("src")
    if not isinstance(src, str):
        continue
    for unit in ROOT.glob("deploy/systemd/*"):
        if unit.name in src or "{{ item }}" in src and unit.name in task.get("loop", []):
            assert not re.search(r"{{|{%", unit.read_text()), f"{unit} copied without rendering"

with tempfile.TemporaryDirectory() as tmp:
    for unit in units:
        source = ROOT / "deploy/systemd" / unit
        rendered = Environment(undefined=StrictUndefined).from_string(source.read_text()).render(
            gway_remote_runner_user="arthe"
        )
        assert not re.search(r"{{|{%", rendered), f"Unrendered Jinja in {unit}"
        target = Path(tmp) / unit
        target.write_text(rendered)
        if unit.endswith(".service"):
            for expected in ("User=arthe", "Group=arthe", "EnvironmentFile=/home/arthe/"):
                assert expected in rendered, f"Missing {expected} in {unit}"
    subprocess.run(["systemd-analyze", "verify", *(str(Path(tmp) / u) for u in units)], check=True)
print("Ansible systemd template contracts verified")
