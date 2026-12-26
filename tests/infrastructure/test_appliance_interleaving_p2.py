"""P2 bounded offline interleaving model, NOT proof of live runner parallelism.

The model deliberately detects missing cross-workflow mutual exclusion. It does
not run GitHub, installers, Ansible, Watchtower SSH or appliance_watch --apply.
"""
from itertools import combinations
from pathlib import Path
import re
import tempfile
import unittest

from gway_remote.best_effort import component_publication

ROOT = Path(__file__).resolve().parents[2]
APPLIANCE = ROOT / ".github/workflows/appliance-deploy.yml"
REPORT = ROOT / ".github/workflows/appliance-report.yml"
BACKEND = ROOT / ".github/workflows/deploy-backend.yml"
BACKEND_DEPLOY = ROOT / "gway_remote/deployment.py"
BEST_EFFORT = ROOT / "gway_remote/best_effort.py"
WATCH = ROOT / "gway_remote/appliance_watch.py"
DEPLOY_SH = ROOT / "deploy.sh"
WATCHTOWER_SH = ROOT / "scripts/watchtower-auto-deploy.sh"


def group(path):
    text = path.read_text(encoding="utf-8")
    match = re.search(r"(?m)^concurrency:\n  group: ([a-z0-9-]+)\n  cancel-in-progress: false$", text)
    if not match:
        raise ValueError("unknown workflow-level concurrency contract")
    return match.group(1)


def ordered_interleavings():
    """All six possible shuffles of start/finish for two abstract activities."""
    for positions in combinations(range(4), 2):
        left = ("A:start", "A:finish")
        right = ("B:start", "B:finish")
        a = iter(left)
        b = iter(right)
        yield tuple(next(a) if i in positions else next(b) for i in range(4))


def overlaps(schedule):
    running = set()
    for event in schedule:
        label, action = event.split(":")
        if action == "start":
            running.add(label)
        else:
            running.remove(label)
        if len(running) > 1:
            return True
    return False


def allowed_schedule(schedule, *, group_a=None, group_b=None,
                     lock_a=None, lock_b=None):
    if not overlaps(schedule):
        return True
    if group_a is not None and group_a == group_b:
        return False
    if lock_a is not None and lock_a == lock_b:
        return False
    return True


class InterleavingContractP2Tests(unittest.TestCase):
    def test_all_six_ordered_interleavings_and_overlap_model(self):
        schedules = tuple(ordered_interleavings())
        self.assertEqual(len(schedules), 6)
        self.assertEqual(len(set(schedules)), 6)
        self.assertEqual(sum(overlaps(s) for s in schedules), 4)

    def test_independent_publication_groups(self):
        text = APPLIANCE.read_text()
        self.assertNotIn("\nconcurrency:", text)
        groups = re.findall(r"(?m)^      group: (appliance-[a-z0-9-]+)$", text)
        self.assertEqual(len(groups), 8)
        self.assertEqual(len(set(groups)), 8)
        self.assertNotIn(group(BACKEND), groups)

    def test_report_can_overlap_a_publication(self):
        report = REPORT.read_text()
        self.assertNotIn("concurrency:", report)
        self.assertNotIn("operator_deploy_lock_acquire", report)
        self.assertIn("report-bundle", report)
        self.assertNotIn("deploy-batch", report)

    def test_only_same_component_contends(self):
        with tempfile.TemporaryDirectory() as d:
            with component_publication(d, "ocpp-csms"):
                with component_publication(d, "ocpp-reports"):
                    with self.assertRaises(RuntimeError), component_publication(d, "ocpp-csms"):
                        self.fail("same component published twice")
            self.assertFalse((Path(d) / "appliance.lock").exists())

    def test_backend_install_does_not_take_appliance_flock(self):
        text = BACKEND_DEPLOY.read_text(encoding="utf-8")
        workflow = (ROOT / "scripts/deploy-backend-local.sh").read_text(encoding="utf-8")
        shell = DEPLOY_SH.read_text(encoding="utf-8")
        self.assertIn('deploy(token=local_api_token(), install=install, revision=os.environ.get("GITHUB_SHA"),', workflow)
        self.assertIn("record_verified=lambda revision, digest: record_verified_deployment(", workflow)
        self.assertIn('ansible-playbook "$ROOT/ansible/playbook.yml"', shell)
        self.assertNotIn("appliance_lock(", text)
        self.assertNotIn("appliance_lock(", shell)
        self.assertNotIn("attempt-ocpp-csms.lock", workflow)
        # The same deploy/prune lock now covers the complete managed
        # backend transaction, but is still not the appliance lock.
        helper = (ROOT / "scripts/operator-deploy-lock.sh").read_text()
        self.assertIn('"$state_dir/deploy.lock"', helper)
        self.assertIn('scripts/operator-deploy-lock.sh', shell)
        self.assertIn('scripts/operator-deploy-lock.sh', workflow)
        self.assertIn('operator_deploy_lock_acquire inherited', shell)
        self.assertIn('flock -n 9', helper)
        self.assertLess(workflow.index('operator_deploy_lock_acquire'), workflow.index('deploy(token=local_api_token()'))
        self.assertNotIn("attempt-ocpp-csms.lock", helper)

    def test_watchtower_autodeploy_lock_is_separate_from_appliance(self):
        text = WATCHTOWER_SH.read_text(encoding="utf-8")
        backend = BACKEND.read_text(encoding="utf-8")
        helper = (ROOT / "scripts/operator-deploy-lock.sh").read_text()
        self.assertIn('operator-deploy-lock.sh', text)
        self.assertIn('operator_deploy_lock_acquire', text)
        self.assertIn('flock -n 9', helper)
        self.assertIn('"$state_dir/deploy.lock"', helper)
        self.assertLess(text.index('\noperator_deploy_lock_acquire\n'), text.index('tmp=$(mktemp'))
        self.assertIn("needs: admission", backend)
        self.assertIn("scripts/deploy-backend-pair.py", backend)
        self.assertIn("needs.admission.outputs.deploy == 'true'", backend)
        self.assertNotIn(group(BACKEND), APPLIANCE.read_text())

    def test_watch_apply_checks_appliance_only_not_backend(self):
        watcher = WATCH.read_text(encoding="utf-8")
        self.assertIn('actions/workflows/appliance-deploy.yml/runs', watcher)
        self.assertNotIn('actions/workflows/deploy-backend.yml/runs', watcher)
        self.assertIn("if apply and pending:", watcher)
        self.assertIn("if not _busy():", watcher)
        self.assertIn("_reserve_dispatch(", watcher)
        self.assertIn("dispatch(dispatched)", watcher)

    def test_component_publication_preserves_canary_checks(self):
        text = BEST_EFFORT.read_text()
        self.assertNotIn("with transaction()", text)
        self.assertLess(text.index("fcntl.flock("), text.index("publication_checks()"))
        self.assertLess(text.index("publication_checks()"), text.index("yield handle"))

    def test_no_live_exclusivity_or_new_permission_claim(self):
        backend = BACKEND.read_text()
        appliance = APPLIANCE.read_text()
        self.assertIn("runs-on: [self-hosted, Linux, ARM64, gway-001]", backend)
        self.assertIn("runs-on: [self-hosted, Linux, ARM64, gway-001]", appliance)
        self.assertEqual(group(BACKEND), "gway-001-deployment")
        self.assertNotIn("gway-001-deployment", appliance)
        # Sharing a label doesn't tell us the physical runner count. A P3/P4
        # admission change needs a separate runtime evidence gate.


if __name__ == "__main__":
    unittest.main()

