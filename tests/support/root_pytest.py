"""Run root modules containing pytest functions missed by unittest discovery."""
import ast
from pathlib import Path

import pytest


def root_modules():
    for path in sorted(Path(__file__).resolve().parents[1].glob("test_*.py")):
        module = ast.parse(path.read_bytes(), filename=str(path))
        if any(isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
               and node.name.startswith("test_") for node in module.body):
            yield str(path)


if __name__ == "__main__":
    paths = list(root_modules())
    if not paths:
        raise SystemExit("No root pytest modules discovered")
    raise SystemExit(pytest.main(["-v", *paths]))
