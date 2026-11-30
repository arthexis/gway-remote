import unittest
from unittest.mock import Mock
from gway_remote.android_release_candidate import Candidate
from gway_remote.android_rc_compatibility import ancestor, source_compatible, delivery_compatible


class CompatibilityTests(unittest.TestCase):
    def setUp(self):
        self.a="a"*40
        self.b="b"*40
        self.c=Candidate(self.a,"c"*40,806,"0.2.806")
        self.g=Mock()
        self.g.api.side_effect=self.api
        self.android="d"*40
        self.policy="e"*40
        self.status="ahead"
        self.truncated=False

    def api(self,path):
        if path.startswith("compare/"):
            return {"status":self.status,"merge_base_commit":{"sha":self.a}}
        if path.startswith("git/commits/"):
            return {"tree":{"sha":self.c.source_tree}}
        if path=="git/trees/"+self.a or path=="git/trees/"+self.b:
            return {"truncated":self.truncated,"tree":[
                {"path":"android","type":"tree","sha":self.android if path.endswith(self.b) else "d"*40},
                {"path":".github","type":"tree","sha":self.policy if path.endswith(self.b) else "e"*40},
                {"path":"gway_remote","type":"tree","sha":"f"*40}]}
        if path=="git/trees/"+"f"*40:
            return {"truncated":False,"tree":[{"path":n,"type":"blob","sha":"1"*40} for n in (
                "__init__.py","android_release_candidate.py","android_release_gate.py",
                "android_rc_coordinator.py","android_rc_contracts.py","android_rc_promotion.py",
                "android_rc_compatibility.py")]}
        raise AssertionError(path)

    def test_backend_only_advance(self):
        source_compatible(self.g,self.c,self.b)
        delivery_compatible(self.g,self.a,self.b)

    def test_changed_android_fails(self):
        self.android="9"*40
        with self.assertRaisesRegex(ValueError,"android_tree_changed"):
            source_compatible(self.g,self.c,self.b)

    def test_changed_delivery_fails(self):
        self.policy="9"*40
        with self.assertRaisesRegex(ValueError,"android_delivery_policy_changed"):
            delivery_compatible(self.g,self.a,self.b)

    def test_nonancestor_and_incomplete_fail_closed(self):
        self.status="diverged"
        with self.assertRaisesRegex(ValueError,"candidate_not_ancestor"):
            ancestor(self.g,self.a,self.b)
        self.status="ahead"
        self.truncated=True
        with self.assertRaisesRegex(ValueError,"compatibility_tree_incomplete"):
            source_compatible(self.g,self.c,self.b)


    def test_recovery_consumes_before_dispatch_and_never_replays_lost_response(self):
        from unittest.mock import patch
        from gway_remote.android_release_candidate import CandidateLedger
        from gway_remote.android_rc_coordinator import dispatch_recovered_build
        l=CandidateLedger(":memory:")
        try:
            l.allocate(self.c,published_version=801,installed_version=800)
            old={"expected_sha":self.a,"version_code":"806"}
            inputs={**old,"workflow_sha":self.b}
            l.claim_dispatch(self.c.candidate_id,"built",inputs)
            l.db.execute("CREATE TABLE build_dispatch_recovery (candidate_id TEXT PRIMARY KEY, request_id TEXT, old_inputs TEXT, new_inputs TEXT, consumed INTEGER)")
            l.db.execute("INSERT INTO build_dispatch_recovery VALUES (?,?,?,?,0)",
                         (self.c.candidate_id,"a"*32,l.encode(old),l.encode(inputs)))
            self.g.create_run.side_effect=TimeoutError("lost")
            with patch("gway_remote.android_rc_compatibility.candidate_build_runs",return_value=[]):
                with self.assertRaises(TimeoutError):
                    dispatch_recovered_build(l,self.c,self.g,self.b,inputs)
                self.assertIsNone(dispatch_recovered_build(l,self.c,self.g,self.b,inputs))
            self.g.create_run.assert_called_once()
            self.assertEqual(l.db.execute("SELECT consumed FROM build_dispatch_recovery").fetchone(),(1,))
            self.assertEqual(l.db.execute("SELECT run_id FROM dispatch_intent").fetchone(),(None,))
        finally:
            l.close()

    def test_actual_head_must_have_same_policy(self):
        from gway_remote.android_rc_compatibility import actual_delivery_revision
        old_api=self.g.api.side_effect
        self.g.OWNER="arthexis"
        self.g.api.side_effect=lambda path: ({"head_sha":self.b,"run_attempt":1,"actor":{"login":"arthexis"},"triggering_actor":{"login":"arthexis"}} if path=="actions/runs/42" else old_api(path))
        self.assertEqual(actual_delivery_revision(self.g,"android-release-candidate.yml",42,self.a),self.b)
        self.policy="9"*40
        with self.assertRaisesRegex(ValueError,"android_delivery_policy_changed"):
            actual_delivery_revision(self.g,"android-release-candidate.yml",42,self.a)
