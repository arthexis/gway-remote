"""No live service, policy, privilege, GitHub connection or device access."""
from contextlib import redirect_stdout
import importlib.util
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]


def load(name):
    spec = importlib.util.spec_from_file_location("fixture", ROOT / "scripts" / name)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


owner = load("box-owner.py")


class OwnerTests(TestCase):
    def test_hosted_approval_only(self):
        workflow = (ROOT / owner.WORKFLOW).read_text()
        self.assertEqual(workflow.count("runs-on:"), 1)
        for required in ("runs-on: ubuntu-latest", "workflow_dispatch:", owner.BOX,
                         "github.triggering_actor == 'arthexis'", "github.actor == 'arthexis'",
                         "github.ref == 'refs/heads/main'", "contents: read", "--verify-only"):
            self.assertIn(required, workflow)
        for forbidden in ("self-hosted", "secrets.", "--install", "sudo", "systemctl", "id-token"):
            self.assertNotIn(forbidden, workflow)
        self.assertEqual(set(owner.BLOBS), set(load("deploy-gway-box-timer.py").FILES))
        self.assertEqual(len(owner.BLOBS), 38)
        self.assertNotIn(b"[Install]", owner.UNIT_BYTES)
        self.assertIn(b"Restart=no", owner.UNIT_BYTES)
        self.assertIn(b"recovery-installed.py --owner-once", owner.UNIT_BYTES)

    def test_run_identity_expiration_and_no_rerun(self):
        revision = "b" * 40
        run = dict(repository=dict(full_name=owner.REMOTE), head_repository=dict(full_name=owner.REMOTE),
                   id=42, event="workflow_dispatch", actor=dict(login="arthexis"),
                   triggering_actor=dict(login="arthexis"), run_attempt=1,
                   path=owner.WORKFLOW, head_sha=revision, head_branch="main",
                   status="completed", conclusion="success", created_at="1970-01-01T00:01:40Z",
                   display_title="Box 001 provision-unit")
        job = dict(name="approve", status="completed", conclusion="success", head_sha=revision)
        def check(now=105):
            read = Mock(side_effect=[dict(commit=dict(sha=revision)), run, dict(total_count=1, jobs=[job])])
            return owner.approval(read, "42", revision, now)
        self.assertEqual(check(), "provision-unit")
        run["display_title"] = "Box 001 start-once"
        self.assertEqual(check(), "start-once")
        run["display_title"] = "Box 001 delegated-once"
        self.assertEqual(check(), "delegated-once")
        with self.assertRaises(ValueError):
            owner.approval(Mock(side_effect=[dict(commit=dict(sha=revision)), run]),
                           "42", revision, 105, after=100)
        for diff in (dict(actor=dict(login="other")), dict(triggering_actor=dict(login="other")),
                     dict(id=41), dict(head_branch="fork"), dict(run_attempt=2), dict(path="other"),
                     dict(display_title="Box 004 start-once"), dict(event="push"),
                     dict(head_sha="a"*40), dict(conclusion="cancelled")):
            with patch.dict(run, diff), self.assertRaises((ValueError, KeyError)):
                check()
        for when in (10, 1001):
            with self.assertRaises(ValueError):
                check(when)
        with patch.dict(job, conclusion="skipped"), self.assertRaises(ValueError):
            check()

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.root = root
        for name, value in dict(STATE=root, AUTHORITY=root/"grant", DEST=root/"unit").items():
            obj = patch.object(owner, name, value)
            obj.start()
            self.addCleanup(obj.stop)
        trust = patch.object(owner, "protected")
        trust.start()
        self.addCleanup(trust.stop)

    def test_provision_is_inactive_and_refuses_overwrite(self):
        with patch.object(owner, "unit_state", return_value="inactive"), \
                patch.object(owner, "ctl", return_value=Mock(stdout="not-found")) as ctl:
            self.assertEqual(owner.provision(), "unit-inactive")
            self.assertEqual(owner.DEST.read_bytes(), owner.UNIT_BYTES)
            self.assertEqual([c.args[0] for c in ctl.call_args_list], ["show", "daemon-reload"])
            self.assertFalse(owner.AUTHORITY.exists())
            with self.assertRaises(ValueError):
                owner.provision()

    def test_dropin_denied(self):
        owner.DEST.write_bytes(owner.UNIT_BYTES)
        state = ("LoadState=loaded\nFragmentPath=" + str(owner.DEST) +
                 "\nDropInPaths=/other\nUnitFileState=static\nJob=0\nNeedDaemonReload=no\nActiveState=inactive")
        with patch.object(owner, "ctl", return_value=Mock(stdout=state)), self.assertRaises(ValueError):
            owner.unit_state()

    def box(self):
        box = Mock(AUTHORIZATION=owner.AUTHORITY, PILOT_STATE=self.root/"native", PILOT="test")
        box.selected.supervisor.canonical_json.side_effect = lambda v: json.dumps(v).encode()
        box._read.side_effect = lambda path, **kw: path.read_bytes()
        box._parse.side_effect = json.loads
        return box

    def test_authenticated_archive_submit_once(self):
        box = self.box()
        box.DISPATCH = self.root/"dispatch"
        box.OWNER_PROPOSAL = self.root/"proposal"
        box.POLICY = self.root/"policy"
        box.archive_grant.side_effect = lambda request: dict(request_id=request, single_use="test",
            enabled=True, modes=["manual"], valid_from=1, valid_until=4102444800)
        with patch.object(owner, "unit_state", return_value="inactive"), \
                patch.object(owner, "enabled") as enabled, patch.object(owner, "ctl") as ctl, \
                patch.multiple(owner, REVIEW=self.root/"review", CANDIDATE=self.root/"candidate",
                               DELEGATION=self.root/"delegation"):
            def submit(op):
                return owner.archive_once(box, "a"*40, op)
            self.assertIn("activation=false", submit("--archive-check"))
            ctl.assert_not_called()
            self.assertFalse(owner.AUTHORITY.exists())
            with self.assertRaises(ValueError):
                submit("--start-once /dev/other")
            enabled.side_effect = PermissionError()
            with self.assertRaises(PermissionError):
                submit("--start-once")
            enabled.side_effect = None
            ctl.side_effect = TimeoutError()
            with self.assertRaises(TimeoutError):
                submit("--start-once")
            claim = json.loads((self.root/"owner-001-start.json").read_bytes())
            self.assertEqual(json.loads(owner.AUTHORITY.read_bytes())["request_id"], claim["request_id"])
            with self.assertRaises(ValueError):
                submit("--start-once")
            ctl.assert_called_once_with("--no-block", "start", owner.UNIT)

    def test_receipt_bound_and_no_replay(self):
        box = self.box()
        def execute(*args, **kwargs):
            self.assertEqual(args, ("start", owner.UNIT))
            self.assertEqual(owner.AUTHORITY.stat().st_mode & 0o777, 0o600)
            self.assertTrue((self.root/"owner-001-start.json").is_file())
            box.PILOT_STATE.mkdir()
            for name in ("consumed", "terminal"):
                (box.PILOT_STATE/(name+".json")).write_text(json.dumps(dict(
                    operation="test", request_id="a"*32, status="pending-boot", restore_verified=False)))
            return Mock(returncode=0)
        with patch.object(owner, "unit_state", return_value="inactive"), \
                patch.object(owner, "private_review", return_value={"fixture": True}), \
                patch.object(owner, "ctl", side_effect=execute) as ctl:
            self.assertEqual(owner.start(box, "42"), "copy-complete-pending-boot")
            self.assertFalse(owner.AUTHORITY.exists())
            with self.assertRaises(ValueError):
                owner.start(box, "42")
            ctl.assert_called_once()

    def test_uncertain_launch_never_retried_or_overwritten(self):
        box = self.box()
        with patch.object(owner, "unit_state", return_value="inactive"), \
                patch.object(owner, "private_review", return_value={"fixture": True}), \
                patch.object(owner, "ctl", side_effect=OSError) as ctl:
            with self.assertRaises(OSError):
                owner.start(box, "42")
            self.assertTrue(owner.AUTHORITY.exists())
            with self.assertRaises(ValueError):
                owner.start(box, "42")
            ctl.assert_called_once()

    def test_no_private_error_output(self):
        out = io.StringIO()
        with redirect_stdout(out), patch.object(owner, "accept", side_effect=ValueError("private")):
            self.assertEqual(owner.main(["42"]), 1)
        self.assertEqual(out.getvalue().strip(), "owner-operation-not-confirmed")

    def test_private_decision_and_grant_are_bound_to_one_run(self):
        box = self.box()
        review = dict(run_id="42", scope="001-full-system-complete-kindle-archive-only",
                      dispatch_sha256="d"*64, selection_sha256="c"*64,
                      erase_enrollment_sha256="a"*64, valid_until=2000)
        box._read.side_effect = lambda *args, **kwargs: json.dumps(review).encode()
        template = dict(review=dict(estimated_seconds=60, enrollment_sha256="a"*64), enrollment={})
        box._installed_inputs.return_value = (dict(schema_version=3, template=template), b"{}", b"")
        import contextlib
        box._node_scope.return_value = contextlib.nullcontext()
        box.selected.schedule.window.return_value = [Mock()]
        grant = owner.private_review(box, "42", 1000)
        self.assertEqual(grant["modes"], ["manual"])
        self.assertEqual(grant["single_use"], box.PILOT)
        self.assertEqual(grant["valid_from"], 1000)
        box._pilot_selection.assert_called_once()
        box._pilot_target.assert_called_once()
        box._gate.assert_called_once()
        for diff in (dict(run_id="41"), dict(valid_until=1001), dict(scope="other"),
                     dict(erase_enrollment_sha256="f"*64)):
            with patch.dict(review, diff), self.assertRaises(ValueError):
                owner.private_review(box, "42", 1000)
        self.assertFalse(owner.AUTHORITY.exists())


    def test_single_central_order_binds_both_private_inputs(self):
        from contextlib import ExitStack
        box = self.box()
        box.OWNER_PROPOSAL = self.root/"proposal"
        box.DISPATCH = self.root/"dispatch"
        box.POLICY = self.root/"policy"
        for path in (box.OWNER_PROPOSAL, box.DISPATCH, box.POLICY):
            path.write_bytes(b"fixture")
            path.chmod(0o600)
        pins = dict(dispatch_sha256="a"*64, selection_sha256="b"*64,
                    erase_enrollment_sha256="c"*64, operational_policy_sha256="d"*64)
        box.owner_order.return_value = pins
        gate = Mock()
        with ExitStack() as stack:
            for k in ("REVIEW", "CANDIDATE", "DELEGATION", "AUTHORITY"):
                stack.enter_context(patch.object(owner, k, self.root/k))
            stack.enter_context(patch.object(owner, "protected"))
            stack.enter_context(patch.object(owner, "enabled"))
            approve = stack.enter_context(patch.object(owner,"approval",return_value="start-once"))
            grant = stack.enter_context(patch.object(owner,"reviewed_grant",return_value={"bounded":True}))
            start = stack.enter_context(patch.object(owner,"start",return_value="done"))
            def order():
                return owner.central_once(box, gate, "e"*40, "42")
            self.assertEqual(order(), "done")
            self.assertEqual(approve.call_count, 3)
            self.assertGreaterEqual(approve.call_args.kwargs["after"], box.DISPATCH.stat().st_ctime)
            self.assertEqual(grant.call_args.args[-1], pins["operational_policy_sha256"])
            self.assertEqual(grant.call_args.args[3]["selection_sha256"], pins["selection_sha256"])
            start.assert_called_once_with(box, "42", grant={"bounded":True})
            start.reset_mock()
            approve.return_value = "provision-unit"
            with self.assertRaises(ValueError):
                order()
            approve.return_value = "start-once"
            grant.side_effect = lambda *_: box.DISPATCH.write_bytes(b"changed")
            with self.assertRaises(ValueError):
                order()
            grant.side_effect = None
            box.DISPATCH.unlink()
            with self.assertRaisesRegex(owner.ReviewError, "owner-recurring-pair-unavailable"):
                order()
            start.assert_not_called()

            import hashlib
            import contextlib
            source = self.root/"recurring.draft.json"
            box.FLEET_ROOT = self.root/"fleet"
            box.PROVIDER = self.root/"provider"
            box.PROVIDER.write_bytes(b"fixture")
            box.OWNER_PROPOSAL.write_text("{}")
            box.LIMIT = 65536
            box._node_scope.side_effect = lambda doc: contextlib.nullcontext()
            box.coordinator.card.media.local_node.return_value = "gway-001"
            template = dict(review=dict(mode="manual"), selection={}, enrollment={})
            raw = json.dumps(dict(schema_version=3, modes=["manual"], template=template))
            source.write_text(json.dumps({"site.py":"fixture", "recovery-dispatch.json":raw}))
            source.chmod(0o600)
            box.validate_recurring.return_value = template
            box._component_bytes.return_value = {"site": b"fixture"}
            pins["dispatch_sha256"] = hashlib.sha256(raw.encode()).hexdigest()
            with patch.object(owner, "approval", return_value="provision-unit"), \
                 patch.object(owner, "protected", side_effect=AssertionError):
                with self.assertRaises(ValueError):
                    order()
            for method in (box._validate, box._match_distribution, box._pilot_target):
                method.side_effect = ValueError("rejected")
                with self.assertRaises(ValueError):
                    order()
                method.side_effect = None
                self.assertFalse(box.DISPATCH.exists())
            with patch.object(owner, "approval", side_effect=["start-once","start-once","delegated-once"]):
                with self.assertRaises(ValueError):
                    order()
            self.assertFalse(box.DISPATCH.exists())
            start.assert_not_called()
            self.assertEqual(order(), "done")
            self.assertEqual(box.DISPATCH.read_text(), raw)
            self.assertEqual(box.DISPATCH.stat().st_mode & 0o777, 0o600)
            start.assert_called_once()
            box.PILOT_STATE.mkdir()
            with self.assertRaises(ValueError):
                order()
            start.assert_called_once()

    def test_local_policy_and_exact_one_attempt(self):
        import contextlib
        import hashlib
        import time
        now = int(time.time())
        box = self.box()
        box.PILOT = "gway-001-full-kindle-archive-sdb-v1"
        revision = "f"*40
        candidate, active = self.root/"candidate", self.root/"active"
        policy = dict(node="gway-001", scope=owner.SCOPE, operation=box.PILOT, remote=revision,
                      box=owner.BOX, not_before=now-10, expires=now+7200, grant_seconds=3600,
                      dispatch_sha256="d"*64, selection_sha256="c"*64,
                      erase_enrollment_sha256="a"*64,
                      operational_policy_sha256=hashlib.sha256(b"{}").hexdigest())
        template = dict(review=dict(estimated_seconds=60, enrollment_sha256="a"*64), enrollment={})
        box._installed_inputs.return_value = (dict(schema_version=3, template=template), b"{}", b"")
        box._node_scope.side_effect = lambda *a: contextlib.nullcontext()
        box.selected.schedule.window.return_value = [Mock()]
        gate = Mock()
        with contextlib.ExitStack() as ctx:
            for key, value in dict(CANDIDATE=candidate, DELEGATION=active, REVIEW=self.root/"review").items():
                ctx.enter_context(patch.object(owner, key, value))
            ctx.enter_context(patch.object(owner, "unit_state", return_value="inactive"))
            ctx.enter_context(patch.object(owner, "enabled"))
            provision = ctx.enter_context(patch.object(owner, "provision", side_effect=lambda: owner.DEST.touch()))
            ctl = ctx.enter_context(patch.object(owner, "ctl", side_effect=OSError))
            approve = ctx.enter_context(patch.object(owner, "approval", return_value="delegated-once"))
            for diff in (dict(node="gway-004"), dict(remote="0"*40), dict(expires=now),
                         dict(grant_seconds=86401), dict(scope="other"), dict(command="unexpected"),
                         dict(operational_policy_sha256="a"*64), dict(erase_enrollment_sha256="b"*64)):
                candidate.write_text(json.dumps(dict(policy, **diff)))
                with self.assertRaises(ValueError):
                    owner.enroll(box, revision, now)
            provision.assert_not_called()
            candidate.write_text(json.dumps(policy))
            self.assertEqual(owner.enroll(box, revision, now), "delegation-installed-inactive")
            self.assertEqual(owner.enroll(box, revision, now), "delegation-unchanged")
            self.assertEqual(active.stat().st_mode & 0o777, 0o600)
            provision.assert_called_once()
            ctl.assert_not_called()
            self.assertFalse(owner.AUTHORITY.exists())
            approve.return_value = "start-once"
            with self.assertRaises(ValueError):
                owner.delegated(box, gate, revision, "42")
            approve.return_value = "delegated-once"
            box._pilot_target.side_effect = ValueError
            with self.assertRaises(ValueError):
                owner.delegated(box, gate, revision, "42")
            ctl.assert_not_called()
            box._pilot_target.side_effect = None
            with self.assertRaises(OSError):
                owner.delegated(box, gate, revision, "42")
            grant = json.loads(owner.AUTHORITY.read_bytes())
            self.assertEqual(grant["single_use"], box.PILOT)
            self.assertEqual(grant["modes"], ["manual"])
            self.assertEqual(grant["valid_until"] - grant["valid_from"], 3600)
            with self.assertRaises(ValueError):
                owner.delegated(box, gate, revision, "42")
            ctl.assert_called_once_with("start", owner.UNIT, wait=True)
            active.unlink()
            with self.assertRaises(FileNotFoundError):
                owner.delegated(box, gate, revision, "43")

    def test_latest_never_searches_for_an_older_order(self):
        read = Mock(return_value=dict(workflow_runs=[dict(id=42, display_title="Box 001 delegated-once")]))
        self.assertEqual(owner.latest(read), "42")
        read.return_value["workflow_runs"].insert(0, dict(id=43, display_title="Box 001 start-once"))
        with self.assertRaises(ValueError):
            owner.latest(read)


    def test_interactive_enrollment_is_private_and_never_starts(self):
        import contextlib
        import hashlib
        box = self.box()
        box.PILOT = "gway-001-full-kindle-archive-sdb-v1"
        box.PILOT_RESOURCES = {"kindle-state", "worktrees"}
        box.digest.return_value = "a"*64
        box.DISPATCH, box.POLICY = self.root/"dispatch", self.root/"policy"
        box.POLICY.write_bytes(b"{}")
        base = Path("/private/kindle-postbox")
        pair = ("state", "devices")
        kindle = dict(id="kindle-state", kindle_disposition="archive-only-v1",
                      selectors=[dict(id=k) for k in pair])
        work = dict(id="worktrees", selectors=[dict(id="repo", kind="git-worktree", path=str(base))])
        template = dict(selection=dict(bindings=[kindle, work]), enrollment={},
                        approval=dict(selection_sha256="a"*64),
                        review=dict(selection_sha256="a"*64, enrollment_sha256="e"*64,
                                    estimated_seconds=600, policy_sha256=hashlib.sha256(b"{}").hexdigest()),
                        plan=dict(base_capture=dict(strategy="local-system-v1"),
                                  mappings=[dict(resource="kindle-state", source=k) for k in pair]))
        envelope = dict(schema_version=3, modes=["manual"], template=template)
        box.DISPATCH.write_text(json.dumps(envelope))
        box._installed_inputs.return_value = (envelope, b"{}", b"")
        box._node_scope.side_effect = lambda *a: contextlib.nullcontext()
        box.selected.selection_module.kindle_delegation.return_value = pair
        box.coordinator.assembly.kindle_overlays.return_value = {
            (base / k).relative_to("/"): "repo" for k in pair}
        rows = [(dict(mountpoints=[None]), "/dev/sdb", None) for i in range(3)]
        box.coordinator.card.media.flatten.return_value = rows
        revision = "f"*40
        out = io.StringIO()
        candidate, active = self.root/"candidate", self.root/"active"
        with contextlib.ExitStack() as ctx:
            ctx.enter_context(redirect_stdout(out))
            for key, value in dict(CANDIDATE=candidate, DELEGATION=active, REVIEW=self.root/"review").items():
                ctx.enter_context(patch.object(owner, key, value))
            ctx.enter_context(patch.object(owner, "enabled"))
            ctx.enter_context(patch.object(owner, "unit_state", return_value="inactive"))
            ctl = ctx.enter_context(patch.object(owner, "ctl", return_value=Mock(stdout="not-found")))
            def prepare(answer="ALTA 001"):
                return owner.prepare(box, revision, lambda _: answer)
            self.assertEqual(prepare("no"), "cancelled")
            for diff in (dict(kindle_disposition="import"), dict(selectors=[])):
                with patch.dict(kindle, diff), self.assertRaises(owner.ReviewError):
                    box.DISPATCH.write_text(json.dumps(envelope))
                    prepare()
            box.DISPATCH.write_text(json.dumps(envelope))
            box.coordinator._observe.assert_not_called()
            rows[0][0]["mountpoints"] = ["/mounted"]
            with self.assertRaises(owner.ReviewError):
                prepare()
            rows[0][0]["mountpoints"] = [None]
            box._pilot_target.side_effect = ValueError("private")
            with self.assertRaises(owner.ReviewError):
                prepare()
            box._pilot_target.side_effect = None
            self.assertFalse(candidate.exists() or active.exists())
            self.assertEqual(prepare(), "delegation-installed-inactive")
            before = candidate.read_bytes()
            self.assertEqual(active.read_bytes(), before)
            self.assertEqual(candidate.stat().st_mode & 0o777, 0o600)
            self.assertEqual(prepare(), "delegation-unchanged")
            self.assertEqual(candidate.read_bytes(), before)
            self.assertEqual([c.args[0] for c in ctl.call_args_list], ["show", "daemon-reload"])
            self.assertFalse(owner.AUTHORITY.exists())
            for private in ("a"*64, "e"*64, "private"):
                self.assertNotIn(private, out.getvalue())


class ReceiverInstallTests(TestCase):
    def test_versioned_reinstall_scope_and_revocation(self):
        import os
        import shutil
        gate = load("deploy-gway-box-timer.py")
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            base = root / "gway-box-owner"
            release = (owner.BOX, 190)
            def plan(rev="a"*40, node="gway-001", box=release):
                return gate.receiver_plan(node, box, rev, ROOT / "scripts",
                                          root=root, uid=os.getuid(), gid=os.getgid())
            for args in (dict(node="gway-004"), dict(rev="../bad"), dict(box=(owner.BOX, 173))):
                with self.assertRaises(PermissionError):
                    plan(**args)
            dest, expected = plan()
            dest.mkdir(parents=True)
            for name in expected:
                shutil.copyfile(ROOT / "scripts" / name, dest / name)
                (dest / name).chmod(0o644)
            self.assertEqual(plan(), (dest, expected))
            self.assertNotEqual(plan("b"*40)[0], dest)
            self.assertEqual(set(expected), {"box-owner.py", "deploy-gway-box-timer.py"})
            owner.enabled(base)
            (base / "disabled").touch()
            for check in (plan, lambda: owner.enabled(base)):
                with self.assertRaises(PermissionError):
                    check()
            (base / "disabled").unlink()
            target = dest / "box-owner.py"
            target.write_text("wrong")
            with self.assertRaises(ValueError):
                plan()
            target.unlink()
            target.symlink_to(ROOT / "scripts" / "box-owner.py")
            with self.assertRaises(ValueError):
                plan()

    def test_install_only(self):
        play = (ROOT / "scripts/install-box-receiver.yml").read_text()
        self.assertEqual(play.count("ansible.builtin."), 5)
        self.assertEqual(play.count("ansible.builtin.assert:"), 2)
        self.assertEqual(play.count("ansible.builtin.debug:"), 1)
        self.assertIn("BOX_OWNER_PROPOSAL {{ (owner_proposal.stdout | from_json).status }}", play)
        self.assertNotIn("var: owner_proposal", play)
        for part in ("ansible.builtin.assert:", "ansible.builtin.file:",
                     "ansible.builtin.copy:", "force: false", "mode: '0644'"):
            self.assertIn(part, play)
        for part in ("sudo", "shell", "systemctl", "/dev/", "grant", "start-once", "/etc/"):
            self.assertNotIn(part, play)

    def test_local_play(self):
        import shutil
        import subprocess
        if not shutil.which("ansible-playbook"):
            self.skipTest("run in Ansible Core CI")
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            play = root / "install.yml"
            source = (ROOT / "scripts/install-box-receiver.yml").read_text()
            self.assertEqual(source.count("/opt/gway-box-owner"), 3)
            play.write_text(source.replace("/opt/gway-box-owner", str(root / "receiver"))
                            .replace("        owner: root\n        group: root\n", ""))
            files = load("deploy-gway-box-timer.py").RECEIVER_FILES
            for name in files:
                shutil.copyfile(ROOT / "scripts" / name, root / name)

            first = root / "box.yml"

            def run(revision, status="unchanged", admitted=False):
                result = json.dumps(dict(status=status, admitted=admitted,
                                         activation_authorized=False, dispatch_created=False))
                first.write_text(json.dumps([dict(hosts="localhost", connection="local",
                    gather_facts=False, tasks=[{"ansible.builtin.command":
                        {"argv": ["/usr/bin/printf", "%s", result]}, "register": "owner_proposal"}])]))
                args = dict(box_timer_install=True, box_profile_tools=True,
                            box_receiver_revision=revision)
                return subprocess.run(["ansible-playbook", "-i", "localhost,", str(first), str(play),
                                       "--extra-vars", json.dumps(args)], cwd=root,
                                      stdout=subprocess.PIPE, text=True, timeout=90)
            self.assertNotEqual(run("../bad").returncode, 0)
            self.assertNotEqual(run("a"*40, "owner-review-drift").returncode, 0)
            self.assertNotEqual(run("a"*40, admitted=True).returncode, 0)
            self.assertFalse((root / "receiver").exists())
            for revision in ("a"*40, "a"*40, "b"*40):
                result = run(revision)
                self.assertEqual(result.returncode, 0, result.stdout)
                self.assertIn("BOX_OWNER_PROPOSAL unchanged", result.stdout)
                dest = root / "receiver" / revision
                self.assertEqual(set(p.name for p in dest.iterdir()), set(files))
                for name in files:
                    self.assertEqual((dest / name).read_bytes(), (root / name).read_bytes())
                    self.assertEqual((dest / name).stat().st_mode & 0o777, 0o644)
