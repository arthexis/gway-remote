"""Contract checks for complete deterministic discovery sharding."""
from copy import deepcopy
import unittest

from tests.support.discovery_shards import flatten, plan, proof, verify


def case(module, name):
    cls = type("Example", (unittest.TestCase,), {"__module__": module, "test_case": lambda self: None})
    test = cls("test_case")
    test.id = lambda: name
    return test


class DiscoveryShardTests(unittest.TestCase):
    def setUp(self):
        self.tests = [case("a", "a.one"), case("b", "b.one"), case("a", "a.one"),
                      case("c", "c.one"), case("d", "d.one"), case("a", "a.two")]
        self.entries, self.selection = plan(self.tests)
        self.proofs = [proof(self.entries, self.selection, i) for i in range(3)]

    def test_all_occurrences_and_complete_modules_are_partitioned(self):
        self.assertEqual(verify(self.proofs), len(self.tests))
        self.assertEqual(plan(self.tests), (self.entries, self.selection))
        self.assertEqual(self.entries.count(("a", "a.one")), 2)
        self.assertTrue(any({0, 2, 5}.issubset(indices) for indices in self.selection))
        for indices in self.selection:
            self.assertEqual(indices, sorted(indices))

    def test_missing_duplicate_and_different_inventory_fail(self):
        for change in ("missing_shard", "duplicate_shard", "missing_test", "duplicate_test", "different_plan"):
            reports = deepcopy(self.proofs)
            if change == "missing_shard":
                reports.pop()
            elif change == "duplicate_shard":
                reports[1]["shard"] = reports[0]["shard"]
            elif change == "missing_test":
                reports[0]["indices"].pop()
            elif change == "duplicate_test":
                reports[0]["indices"].append(reports[0]["indices"][0])
            else:
                reports[0]["plan_sha256"] = "0" * 64
            with self.subTest(change=change), self.assertRaises(ValueError):
                verify(reports)

    def test_nested_discovery_order_remains_stable(self):
        nested = unittest.TestSuite([unittest.TestSuite(self.tests[:3]), self.tests[3],
                                     unittest.TestSuite(self.tests[4:])])
        self.assertEqual(list(flatten(nested)), self.tests)


if __name__ == "__main__":
    unittest.main()
