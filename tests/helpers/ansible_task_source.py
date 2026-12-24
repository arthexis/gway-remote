"""Read the ordinary role's static imports in order, retaining source spelling.

The contract tests inspect literal module inputs and guard syntax. This helper
follows only the unconditional, fixed sibling imports used for P3.1 phases;
it does not flatten dynamic includes or pretend to execute Ansible.
"""
from pathlib import Path
import re

_IMPORT = re.compile(
    r"(?m)^- name: [^\n]+\n  ansible\.builtin\.import_tasks: ([a-z0-9-]+\.yml)\n"
)


def role_source(path):
    def expand(file, stack):
        if file in stack:
            raise ValueError(f"cyclic task import: {file}")
        text = file.read_text()
        text = text.removeprefix("---\n")
        return _IMPORT.sub(
            lambda match: expand(file.with_name(match[1]), (*stack, file)), text
        )

    result = expand(Path(path), ())
    if "ansible.builtin.import_tasks:" in result:
        raise ValueError("unreviewed static task import")
    return result


_WATCHTOWER_IMPORT = re.compile(
    r"(?m)^( +)- name: [^\n]+\n\1  ansible\.builtin\.import_tasks: tasks/watchtower/([a-z0-9-]+\.yml)\n"
)


def watchtower_source(path):
    """Expand only unconditional, single-level Watchtower task imports."""
    from textwrap import indent

    def expand(match):
        fragment = path.parent / "tasks/watchtower" / match[2]
        return indent(fragment.read_text().removeprefix("---\n"), match[1])

    result = _WATCHTOWER_IMPORT.sub(expand, path.read_text())
    if "ansible.builtin.import_tasks:" in result:
        raise ValueError("unreviewed Watchtower task import")
    return result


def profile_binding(role):
    """Limit disposable Ansible probes to the two local policy operations."""
    import yaml
    tasks = yaml.safe_load((role / "core-prepare.yml").read_text())[:2]
    if [set(t) for t in tasks] != [{"name", "vars", "ansible.builtin.set_fact"},
                                    {"name", "ansible.builtin.assert"}]:
        raise ValueError("unexpected profile binding operations")
    return tasks
