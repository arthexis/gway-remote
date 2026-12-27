"""Regression: normal GWay deployment must not inspect Odoo source."""
from pathlib import Path
import unittest
from tests.helpers.ansible_task_source import role_source


ROOT = Path(__file__).resolve().parents[1]


class OdooDeploymentIsolationTests(unittest.TestCase):
    def test_normal_role_does_not_include_odoo_tasks(self):
        role = role_source(ROOT / "ansible/roles/gway_remote/tasks/main.yml")
        self.assertNotIn("odoo-gelectriic.yml", role)
        self.assertNotIn("Install Odoo Gelectriic command suite", role)

    def test_retired_odoo_broker_stays_out_of_remote(self):
        # The standalone migration broker was retired in #424.
        task = ROOT / "ansible/roles/gway_remote/tasks/odoo-gelectriic.yml"
        self.assertFalse(task.exists() or task.is_symlink())


if __name__ == "__main__":
    unittest.main()
