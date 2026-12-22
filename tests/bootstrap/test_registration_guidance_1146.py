"""Pure presentation coverage, no registration credentials or host access."""
import unittest

from gway_remote.registration_status import next_action, render_status


class RegistrationGuidanceTests(unittest.TestCase):
    row = dict(device="gway-003", enrollment="active", host_attestation="active",
               execution_eligibility="eligible", reachability="reachable", bootstrap="consumed",
               profile=None, expires_at=None, historical_count=3)

    def test_recovery_precedes_health(self):
        for fields, expected in (
            (dict(reset="pending", execution_hold=True), "review_reset_plan"),
            (dict(execution_hold=True), "review_execution_hold"),
            (dict(operation_unresolved=True), "reconcile_enrollment"),
            (dict(enrollment="revoked"), "review_identity"),
            (dict(bootstrap_incomplete=True, bootstrap="expired"), "inspect_completion"),
            (dict(bootstrap="available"), "check_existing_session"),
        ):
            with self.subTest(fields=fields):
                self.assertEqual(next_action(dict(self.row, **fields)), expected)

    def test_history_never_implies_reissue(self):
        for state, expected in (("expired", "review_expiry"), ("revoked", "review_revocation"),
                                ("consumed", "inspect_history"), ("absent", "review_registration")):
            self.assertEqual(next_action(dict(self.row, enrollment="absent", bootstrap=state)), expected)

    def test_old_expiry_does_not_override_current_enrollment(self):
        row = dict(self.row, bootstrap="expired")
        self.assertEqual(next_action(row), "verify_readiness")
        self.assertEqual(next_action(dict(row, reachability="unknown")), "inspect_connectivity")
        self.assertEqual(next_action(dict(row, host_attestation="expired")), "inspect_attestation")
        self.assertEqual(next_action(dict(row, execution_eligibility="unknown")), "inspect_eligibility")

    def test_compact_render_excludes_private_fields(self):
        output = render_status([dict(self.row, url="secret", detail="private")])
        self.assertEqual(len(output.splitlines()), 2)
        self.assertIn("NEXT CHECK", output)
        self.assertIn("verify_readiness", output)
        self.assertNotIn("secret", output)
        self.assertNotIn("private", output)
