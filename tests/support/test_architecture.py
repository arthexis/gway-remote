"""Structural invariants for the unittest suite."""
import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TESTS = ROOT / "tests"
GROUPS = ("codex", "core", "deployment", "infrastructure", "mobile")


class TestArchitecture(unittest.TestCase):
    def test_no_pytest_style_functions_hidden_from_unittest(self):
        for group in GROUPS:
            for path in (TESTS / group).glob("test_*.py"):
                module = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
                functions = [node.name for node in module.body
                             if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                             and node.name.startswith("test_")]
                with self.subTest(path=str(path.relative_to(ROOT))):
                    self.assertEqual(functions, [], "Top-level test functions are not run by unittest")

    def test_bootstrap_has_dedicated_ci_and_no_orphan_root_tests(self):
        workflow = (ROOT / ".github/workflows/ci.yml").read_text()
        self.assertIn("python -m pytest tests/bootstrap -v", workflow)
        self.assertGreaterEqual(len(list((TESTS / "bootstrap").glob("test_*.py"))), 20)
        patterns = ("test_bootstrap_*.py", "test_host_identity*.py",
                    "test_host_rotation*.py", "test_watchtower_bootstrap*.py",
                    "test_wireguard_*.py")
        for pattern in patterns:
            with self.subTest(pattern=pattern):
                self.assertEqual(list(TESTS.glob(pattern)), [])


    def test_simulator_subsystem_has_been_removed(self):
        # Ownership of simulator behavior belongs to arthexis/ocpp-simulator.
        self.assertFalse((ROOT / "tests/simulator").exists())
        for name in ("simulator_runner.py", "simulator_network.py",
                     "simulator_exit_monitor.py"):
            with self.subTest(module=name):
                self.assertFalse((ROOT / "gway_remote" / name).exists())
        self.assertNotIn("simulator", GROUPS)

    def test_each_subsystem_has_discovered_tests(self):
        loader = unittest.TestLoader()
        for group in GROUPS:
            suite = loader.discover(str(TESTS / group), top_level_dir=str(ROOT))
            with self.subTest(group=group):
                self.assertGreater(suite.countTestCases(), 0)
                self.assertEqual(loader.errors, [])
