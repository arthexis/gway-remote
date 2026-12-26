"""Run with Box #144 tests directory on PYTHONPATH. Temporary state only."""
from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch


def main():
    from test_live_capture import LiveCapture
    from tests.core.test_box_capture_scope import scope, broker
    from tests.core.test_broker_generation import Generation
    for mode in ("manual", "scheduled"):
        case = LiveCapture("test_" + mode)
        generation = Generation("test_restart_and_capture_independence")
        try:
            case.setUp()
            generation.setUp()
            owner = generation.case
            generation.verify_retired()
            preserved = generation.path.read_bytes()
            original = case.prepare

            def prepare(mode):
                plan = original(mode)
                owner.plan, owner.review = plan, case.f.review
                owner.rows = (owner.rows[0],) + tuple(
                    replace(owner.rows[1], operation="mutate:" + name, resource=name, kind="mutate")
                    for group in plan["groups"].values() for name in group["members"])
                owner.auth = replace(owner.auth, node=owner.review["box_id"],
                    policy_sha256=owner.review["policy_sha256"], requirements_sha256=scope.digest(plan),
                    writers=owner.rows)
                return plan

            @contextmanager
            def boundary():
                with owner.hold() as check:
                    yield SimpleNamespace(recheck=check)

            def blocked():
                with case.assertRaises(BlockingIOError):
                    broker._provider_lock(owner.state)

            case.prepare, case.boundary, case.blocked = prepare, boundary, blocked
            with patch.object(scope.os, "uname", return_value=SimpleNamespace(nodename="gway-001")):
                case.success(mode)
            case.assertEqual(generation.path.read_bytes(), preserved)
            with case.assertRaises(PermissionError):
                broker.worker("demo", generation.rid, **generation.opts)
            case.assertFalse(broker.maintenance_broker_idle(owner.token, jobs=owner.jobs,
                                                           state_dir=owner.state))
            print(mode, "fixture candidate verified with revoked claim and unchanged historical refusal")
        finally:
            generation.doCleanups()
            case.doCleanups()


if __name__ == "__main__":
    main()
