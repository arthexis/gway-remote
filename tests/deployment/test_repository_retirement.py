from datetime import datetime, timezone, timedelta
import unittest
from unittest.mock import Mock

from gway_remote.repository_retirement import collect

NAME = "arthexis/intercaller-private-archive"


class RetirementEvidence(unittest.TestCase):
    def setUp(self):
        self.now = datetime.now(timezone.utc)
        self.client = Mock()
        self.client.get.return_value = {"id": 101, "full_name": NAME}
        self.registry = Mock(return_value={
            "source": "watchtower-enrollment-ledger",
            "generated_at": self.now.isoformat(),
            "nodes": [{"node": n, "registered": True, "identity_verified": True,
                       "reachable": state} for n, state in
                      [("gway-001", "reachable"), ("gway-004", "unknown")]],
        })
        self.discover = Mock(return_value={"node": "gway-001", "applications": []})

    def report(self, nodes):
        return collect(NAME, 101, tracked_nodes=nodes, discover=self.discover,
                       registry=self.registry, client=self.client, now=self.now)

    def test_unassigned_repository_requires_no_node_probe(self):
        result = self.report([])
        self.assertEqual(result["nodes"], [])
        self.assertEqual(result["blockers"], [])
        self.assertTrue(result["identity_verified"])
        self.assertFalse(result["deletion_authority"])
        self.registry.assert_not_called()
        self.discover.assert_not_called()

    def test_only_assigned_node_probed(self):
        result = self.report(["gway-001"])
        self.discover.assert_called_once_with(node="gway-001")
        self.assertEqual([r["node"] for r in result["nodes"]], ["gway-001"])
        self.assertEqual(result["nodes"][0]["declaration"], "no_match")
        self.assertFalse(result["nodes"][0]["complete"])
        self.assertIn("deployment_exclusion_unavailable", result["blockers"])

    def test_offline_assigned_node_blocks(self):
        row = self.report(["gway-004"])["nodes"][0]
        self.assertEqual(row["declaration"], "unavailable")
        self.assertFalse(row["complete"])
        self.discover.assert_not_called()

    def test_declaration_is_positive_not_absence(self):
        self.discover.return_value["applications"] = [{
            "application": "intercaller_private_archive", "alias": None,
            "status": "declared"}]
        self.assertEqual(self.report(["gway-001"])["nodes"][0]["declaration"], "matched")

    def test_stale_enrollment(self):
        self.registry.return_value["generated_at"] = (self.now-timedelta(minutes=3)).isoformat()
        self.assertIn("enrollment_unavailable", self.report(["gway-001"])["blockers"])
        self.discover.assert_not_called()

    def test_replacement_identity(self):
        self.client.get.return_value["id"] = 102
        self.assertIn("repository_identity_unverified", self.report([])["blockers"])
