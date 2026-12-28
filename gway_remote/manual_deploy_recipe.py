"""Fixed deployment recipe boundary for the Watchtower broker.

Only immutable SHA, allowlisted repository/node and a preinstalled recipe
can be executed. This module deliberately accepts no command, shell or URL.
"""
from __future__ import annotations

import re
import subprocess

from .manual_deploy_policy import validated_recipe

_SHA = re.compile(r"[0-9a-f]{40}\Z")


def recipe_argv(repository, node, sha):
    recipe = validated_recipe(repository, node, sha)
    if type(sha) is not str or not _SHA.fullmatch(sha):
        raise ValueError("immutable SHA required")
    return [*recipe, sha]


def execute_recipe(repository, node, sha, *, run=subprocess.run):
    argv = recipe_argv(repository, node, sha)
    # No shell, no user-supplied path or environment, bounded runtime.
    result = run(argv, shell=False, check=False, capture_output=True,
                 text=True, timeout=600, env={"PATH": "/usr/bin:/bin"})
    return {"state": "succeeded" if result.returncode == 0 else "failed",
            "exit_code": result.returncode,
            "output": (result.stdout + result.stderr)[-8192:]}
