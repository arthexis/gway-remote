"""The completed #615/#620 one-off recipe must not re-enter ordinary deployment."""
from pathlib import Path
import unittest
from tests.helpers.ansible_task_source import role_source

ROOT = Path(__file__).resolve().parents[2]


class MigrationRetirementTests(unittest.TestCase):
    def test_one_time_recipe_is_no_longer_shipped(self):
        for path in ("scripts/preflight-executor-migration-004.py", "ansible/migrate-executor-004.yml"):
            self.assertFalse((ROOT / path).exists(), path)
        self.assertTrue((ROOT / "ansible/roles/gway_remote/tasks/node-exec-select.yml").is_file())
        self.assertNotIn("migrate-executor-004.yml", (ROOT / ".github/workflows/ci.yml").read_text())

    def test_regular_deploy_and_bootstrap_cannot_use_migration_gate(self):
        for path in ("deploy.sh", "ansible/playbook.yml",
                     "ansible/roles/gway_remote/tasks/main.yml",
                     "scripts/resolve-executor-user.py",
                     "gway_remote/wireguard_satellite.py"):
            with self.subTest(path=path):
                source = role_source(ROOT / path) if path.endswith("/tasks/main.yml") else (ROOT / path).read_text()
                self.assertNotIn("gway_executor_migration_approval", source)



if __name__ == "__main__":
    unittest.main()
