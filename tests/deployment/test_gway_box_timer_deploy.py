"""Hermetic release gate checks; never dispatch, install or contact GitHub."""
import copy
import hashlib
import importlib.util
import contextlib
import io
import json
import os
import tempfile
from types import SimpleNamespace
from unittest.mock import patch
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("box_deploy", ROOT / "scripts/deploy-gway-box-timer.py")
box = importlib.util.module_from_spec(spec)
spec.loader.exec_module(box)


class BoxDeployTests(unittest.TestCase):
    rev, head, tree, prior = "1" * 40, "2" * 40, "3" * 40, "4" * 40

    def setUp(self):
        base = "repos/arthexis/gway-box"
        self.branch = f"{base}/branches/main"
        self.pr = f"{base}/pulls/68"
        self.head_commit = f"{base}/git/commits/{self.head}"
        self.runs = f"{base}/actions/workflows/offline-contract.yml/runs?head_sha={self.head}&event=pull_request&per_page=100"
        self.jobs = f"{base}/actions/runs/123/attempts/1/jobs?per_page=100"
        self.data = {
            self.branch: {"commit": {"sha": self.rev, "parents": [{"sha": self.prior}, {"sha": self.head}],
                                      "commit": {"tree": {"sha": self.tree}}}},
            self.pr: {"number": 68, "merged": True, "draft": False, "merge_commit_sha": self.rev,
                      "base": {"ref": "main", "repo": {"full_name": box.REPO}},
                      "head": {"sha": self.head, "repo": {"full_name": box.REPO}}},
            self.head_commit: {"tree": {"sha": self.tree}},
            self.runs: {"total_count": 1, "workflow_runs": [{"id": 123, "head_sha": self.head,
                          "event": "pull_request", "path": box.WORKFLOW,
                          "head_repository": {"full_name": box.REPO}, "run_number": 1,
                          "run_attempt": 1, "status": "completed", "conclusion": "success"}]},
            self.jobs: {"total_count": 13, "jobs": [{"name": name, "status": "completed", "conclusion": "success"}
                                                    for name in sorted(box.JOBS)]},
        }

    def gate(self):
        return box.verify_release(self.rev, 68, read=lambda path: copy.deepcopy(self.data[path]))

    def test_exact_merge_and_ci(self):
        self.assertEqual(self.gate(), {"tree": self.tree, "head": self.head, "run_id": 123})

    def test_exact_squash_merge_and_ci(self):
        self.data[self.branch]["commit"]["parents"] = [{"sha": self.prior}]
        self.assertEqual(self.gate(), {"tree": self.tree, "head": self.head, "run_id": 123})
        self.data[self.head_commit]["tree"]["sha"] = self.prior
        with self.assertRaises(ValueError):
            self.gate()
        self.data[self.head_commit]["tree"]["sha"] = self.tree
        self.data[self.pr]["merge_commit_sha"] = self.prior
        with self.assertRaises(ValueError):
            self.gate()

    def test_main_merge_and_origin_drift_rejected(self):
        variants = [(self.branch, lambda d: d["commit"].update(sha=self.prior)),
                    (self.pr, lambda d: d.update(merged=False)),
                    (self.pr, lambda d: d["head"]["repo"].update(full_name="other/gway-box")),
                    (self.head_commit, lambda d: d["tree"].update(sha=self.prior)),
                    (self.branch, lambda d: d["commit"].update(parents=[{"sha": self.head}]))]
        for endpoint, mutate in variants:
            with self.subTest(endpoint=endpoint):
                original = copy.deepcopy(self.data[endpoint])
                mutate(self.data[endpoint])
                with self.assertRaises(ValueError):
                    self.gate()
                self.data[endpoint] = original

    def test_incomplete_pending_failed_or_wrong_ci_rejected(self):
        variants = [lambda d: d.update(total_count=2),
                    lambda d: d["workflow_runs"][0].update(status="in_progress"),
                    lambda d: d["workflow_runs"][0].update(conclusion="failure"),
                    lambda d: d["workflow_runs"][0].update(head_sha=self.prior),
                    lambda d: d["workflow_runs"][0].update(path=".github/workflows/another.yml")]
        for mutate in variants:
            original = copy.deepcopy(self.data[self.runs])
            mutate(self.data[self.runs])
            with self.assertRaises(ValueError):
                self.gate()
            self.data[self.runs] = original
        self.data[self.jobs]["jobs"][0]["conclusion"] = "failure"
        with self.assertRaises(ValueError):
            self.gate()

    def test_legacy_ci_without_operator_policy_is_insufficient(self):
        rows = self.data[self.jobs]["jobs"]
        rows.remove(next(row for row in rows if row["name"] == "box-operator-policy"))
        self.data[self.jobs]["total_count"] = len(rows)
        with self.assertRaises(ValueError):
            self.gate()

    def test_latest_attempt_must_succeed(self):
        row = copy.deepcopy(self.data[self.runs]["workflow_runs"][0])
        row.update(id=124, run_number=2, status="queued", conclusion=None)
        self.data[self.runs]["workflow_runs"].append(row)
        self.data[self.runs]["total_count"] = 2
        with self.assertRaises(ValueError):
            self.gate()

    def test_inputs_and_owner_only_workflow(self):
        self.assertEqual(box.inputs(self.rev, "68"), (self.rev, 68))
        for revision, number in (("main", "68"), (self.rev, "0"), (self.rev, "68;id")):
            with self.assertRaises(ValueError):
                box.inputs(revision, number)
        workflow = (ROOT / ".github/workflows/gway-box-timer-deploy.yml").read_text()
        for fragment in ("workflow_dispatch:", "github.actor == 'arthexis'",
                         "github.triggering_actor == 'arthexis'", "github.ref == 'refs/heads/main'",
                         "runs-on: [self-hosted, Linux, ARM64, gway-001]", "needs: admission",
                         "group: gway-box-timer-deploy", "--verify-only", "--install"):
            self.assertIn(fragment, workflow)
        for forbidden in ("pull_request_target:", "  push:", "secrets.", "node_exec", "--config"):
            self.assertNotIn(forbidden, workflow)

class RecoveryRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.checkout = self.root / "source"
        self.installed = self.root / "installed"
        digest = hashlib.sha256(("fixture " + box.ADAPTER).encode()).hexdigest()
        replacement = patch.object(box, "ADAPTER_SHA", digest)
        archive = patch.dict(box.ARCHIVE, {k:hashlib.sha256(("fixture " + k).encode()).hexdigest() for k in box.ARCHIVE})
        archive.start()
        self.addCleanup(archive.stop)
        replacement.start()
        self.addCleanup(replacement.stop)
        self.make_sources(self.checkout)
        for relative in box.FILES:
            target = self.installed / box.installed_relative(relative)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes((self.checkout / relative).read_bytes())
            target.chmod(0o644)

    def make_sources(self, checkout):
        for relative in (*box.FILES, box.RECOVERY_PLAYBOOK, *box.PROPOSAL_INPUTS,
                         "packaging/ansible/tasks/require-inactive-timer.yml"):
            source = checkout / relative
            source.parent.mkdir(parents=True, exist_ok=True)
            source.write_text("fixture " + relative)
        import ast
        tree = ast.parse((ROOT / "scripts/box-owner.py").read_text())
        unit, = [n.value.func.value.value for n in tree.body if isinstance(n, ast.Assign)
                 and getattr(n.targets[0], "id", None) == "UNIT_BYTES"]
        (checkout / box.STATIC_UNIT).write_bytes(unit.encode("ascii"))
        (checkout / "scripts/check-timer-install-target.py").write_text(
            "RECOVERY_RUNTIME_FILES = " + repr(box.RUNTIME_FILES) + "\n"
            "FLEET_FILES = " + repr(box.PROFILE_FILES) + "\n")

    def verify(self):
        return box.check_installed(self.checkout, target_root=self.installed,
                                   uid=os.getuid(), gid=os.getgid())

    def test_runtime_transaction_is_independent_and_releases_on_failure(self):
        owner = SimpleNamespace(pw_dir=str(self.root), pw_uid=os.geteuid())
        old = self.root / ".local/state/gway-remote/deploy.lock"
        old.parent.mkdir(parents=True)
        with old.open("w") as unrelated:
            box.fcntl.flock(unrelated, box.fcntl.LOCK_EX)
            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                with box.runtime_publication(owner):
                    with self.assertRaises(BlockingIOError), box.runtime_publication(owner):
                        self.fail("duplicate Box writer")
                    raise RuntimeError("interrupted")
            with box.runtime_publication(owner):
                pass

    def test_static_unit_rejects_drift(self):
        box.check_reviewed_closure(self.checkout)
        (self.checkout / box.STATIC_UNIT).write_bytes(b"[Install]")
        with self.assertRaisesRegex(ValueError, "unreviewed owner unit"):
            box.check_reviewed_closure(self.checkout)

    def test_archive_module_release_and_drift(self):
        for name in box.ARCHIVE:
            path = self.installed / box.installed_relative(name)
            self.assertNotEqual(path, self.installed / name)
            raw = path.read_bytes()
            path.write_bytes(raw+b" drift")
            with self.assertRaises(ValueError):
                self.verify()
            path.write_bytes(raw)
            self.verify()

    def test_adapter_missing_drift_and_recovery(self):
        target = self.installed / box.installed_relative(box.ADAPTER)
        self.assertNotEqual(target, self.installed / box.ADAPTER)
        old = self.installed / box.ADAPTER
        old.parent.mkdir(parents=True, exist_ok=True)
        old.write_bytes(b"old")
        before = self.verify()
        content = target.read_bytes()
        target.unlink()
        with self.assertRaises(FileNotFoundError):
            self.verify()
        target.write_bytes(b"wrong")
        with self.assertRaises(ValueError):
            self.verify()
        target.write_bytes(content)
        target.chmod(0o644)
        self.assertEqual(self.verify(), before)
        self.assertEqual(old.read_bytes(), b"old")

    def test_exact_recovery_closure_and_all_file_receipt(self):
        self.assertEqual(len(box.FILES), 40)
        self.assertIn("scripts/recovery-installed.py", box.FILES)
        self.assertIn("scripts/recovery-coordinator.py", box.FILES)
        self.assertIn("scripts/recovery-opportunity.py", box.FILES)
        for name in ("recovery-notices", "recovery-audit", "recovery-generation", "recovery-base"):
            self.assertIn(f"scripts/{name}.py", box.FILES)
        box.check_reviewed_closure(self.checkout)
        result = self.verify()
        self.assertEqual(result["verified_files"], 40)
        self.assertRegex(result["manifest_sha256"], r"^[a-f0-9]{64}$")
        self.assertEqual(result, self.verify())
        relative = "scripts/recovery-installed.py"
        for root in (self.checkout, self.installed):
            (root / relative).write_text("new exact content")
        self.assertNotEqual(self.verify()["manifest_sha256"], result["manifest_sha256"])

    def test_closure_extension_removal_and_nonliteral_rejected(self):
        checker = self.checkout / "scripts/check-timer-install-target.py"
        for declaration in (repr(box.RUNTIME_FILES + ("etc/private.json",)),
                            repr(box.RUNTIME_FILES[:-1]), "tuple([])"):
            checker.write_text("RECOVERY_RUNTIME_FILES = " + declaration + "\nFLEET_FILES = " + repr(box.PROFILE_FILES) + "\n")
            with self.assertRaises(ValueError):
                box.check_reviewed_closure(self.checkout)
        checker.write_text("RECOVERY_RUNTIME_FILES = " + repr(box.RUNTIME_FILES) + "\n"
            "FLEET_FILES = " + repr(box.PROFILE_FILES) + "\n")
        (self.checkout / box.RECOVERY_PLAYBOOK).unlink()
        with self.assertRaises(FileNotFoundError):
            box.check_reviewed_closure(self.checkout)

    def test_profile_closure_and_each_installed_tool_are_mandatory(self):
        checker = self.checkout / "scripts/check-timer-install-target.py"
        base = "RECOVERY_RUNTIME_FILES = " + repr(box.RUNTIME_FILES) + "\n"
        for extra in ("", "FLEET_FILES = ()", "FLEET_FILES = tuple([])",
                      "FLEET_FILES = " + repr(box.PROFILE_FILES + ("etc/private.json",)),
                      "FLEET_FILES = " + repr(box.PROFILE_FILES) + "\nFLEET_FILES += ()"):
            checker.write_text(base + extra)
            with self.assertRaises(ValueError):
                box.check_reviewed_closure(self.checkout)
        for name in box.PROFILE_FILES:
            path = self.installed / name
            path.write_bytes(b"drift")
            with self.assertRaises(ValueError):
                self.verify()
            path.write_bytes((self.checkout / name).read_bytes())

    def test_missing_changed_symlink_hardlink_or_permissions_fail(self):
        relative = "scripts/recovery-coordinator.py"
        target = self.installed / relative
        source = self.checkout / relative
        target.write_text("different")
        with self.assertRaises(ValueError):
            self.verify()
        target.write_bytes(source.read_bytes())
        target.chmod(0o664)
        with self.assertRaises(ValueError):
            self.verify()
        target.chmod(0o644)
        with self.assertRaises(ValueError):
            box.check_installed(self.checkout, target_root=self.installed,
                                uid=os.getuid()+1, gid=os.getgid())
        target.unlink()
        with self.assertRaises(FileNotFoundError):
            self.verify()
        target.symlink_to(source)
        with self.assertRaises(ValueError):
            self.verify()
        target.unlink()
        os.link(source, target)
        with self.assertRaises(ValueError):
            self.verify()

    def test_owner_play_requires_integrated_inputs(self):
        self.assertEqual(box.RECOVERY_PLAYBOOK, "packaging/ansible/install-owner-review-001.yml")
        for path in box.PROPOSAL_INPUTS:
            with self.subTest(path=path):
                source = self.checkout / path
                data = source.read_bytes()
                source.unlink()
                with self.assertRaises((OSError, ValueError)):
                    box.check_reviewed_closure(self.checkout)
                source.write_bytes(data)

    def test_private_sqlite_package_staging_verifies_the_release_digest(self):
        package = b"fixture package"
        digest = box.hashlib.sha256(package).hexdigest()
        with patch.object(box, "SQLITE_PACKAGE_SHA256", digest):
            with patch.object(box, "urlopen", return_value=io.BytesIO(b"wrong")):
                with self.assertRaises(ValueError):
                    box.stage_sqlite_package(self.root)
            self.assertFalse((self.root / box.SQLITE_PACKAGE_FILE).exists())
            with patch.object(box, "urlopen", return_value=io.BytesIO(package)):
                box.stage_sqlite_package(self.root)
            self.assertEqual((self.root / box.SQLITE_PACKAGE_FILE).read_bytes(), package)

    def test_installer_uses_fixed_recovery_playbook_and_emits_timing_receipt(self):
        operations = []
        rev, sha, tree = box.RECEIVERS["gway-001"][0], "2"*40, "3"*40
        evidence = {"head": sha, "tree": tree, "run_id": 123}
        uid, gid = os.getuid(), os.getgid()
        plan, digest = box.receiver_plan, box.file_digest
        def local_plan(*args):
            return plan(*args, root=self.root, uid=uid, gid=gid)
        def local_digest(path, *, installed=False, **kwargs):
            return digest(path, installed=installed, uid=uid, gid=gid)
        def api(endpoint):
            if endpoint.endswith("/branches/main"):
                return {"commit": {"sha": rev}}
            self.assertEqual(endpoint, "repos/arthexis/gway-remote/contents/scripts?ref=" + rev)
            rows = []
            for name in (*box.RECEIVER_FILES, box.RECEIVER_PLAY, "retire-box-proposal.py"):
                data = (ROOT / "scripts" / name).read_bytes()
                rows.append(dict(type="file", name=name,
                                 sha=box.hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()))
            return rows
        def run(args, **kwargs):
            operations.append(args)
            if args[:2] == ["git", "clone"]:
                self.make_sources(Path(args[-1]))
            else:
                self.assertEqual(args[:5], ["/usr/bin/sudo", "-n", "/usr/bin/ansible-playbook",
                                           "-i", "localhost,"])
                self.assertEqual(Path(args[5]).relative_to(kwargs["cwd"]).as_posix(), box.RECOVERY_PLAYBOOK)
                play = Path(args[6])
                self.assertEqual(play, kwargs["cwd"].parent / "receiver" / box.RECEIVER_PLAY)
                self.assertEqual(play.read_bytes(), (ROOT / "scripts" / box.RECEIVER_PLAY).read_bytes())
                self.assertEqual(args[7:-1], ["--extra-vars"])
                self.assertEqual(json.loads(args[-1]), dict(box_timer_install=True,
                                 box_profile_tools=True, box_001_owner_adapter=True, box_receiver_revision=rev,
                                 box_sqlite_package_sha256=box.SQLITE_PACKAGE_SHA256,
                                 box_sqlite_source_id=box.SQLITE_SOURCE_ID))
                dest = self.root / "gway-box-owner" / rev
                dest.mkdir(parents=True)
                for name in box.RECEIVER_FILES:
                    (dest / name).write_bytes((play.parent / name).read_bytes())
                    (dest / name).chmod(0o644)
        def git(args, **kwargs):
            commands = args[3:]
            return {("rev-parse","HEAD"):rev, ("rev-parse","HEAD^{tree}"):tree,
                    ("status","--porcelain","--untracked-files=all"):"",
                    ("status","--porcelain","--untracked-files=all","--ignored"):"",
                    ("remote","get-url","origin"):box.ORIGIN}[tuple(commands)]
        out = io.StringIO()
        with patch.object(box.os, "geteuid", return_value=1000), \
             patch.object(box.pwd, "getpwuid", return_value=SimpleNamespace(pw_name="arthe",pw_dir=str(self.root))), \
             patch.object(box.socket, "gethostname", return_value="gway-001"), \
             patch.object(box, "stage_sqlite_package") as sqlite_package, \
             patch.object(box, "runtime_publication"), \
             patch.object(box, "api", side_effect=api), \
             patch.object(box, "receiver_plan", side_effect=local_plan), \
             patch.object(box, "file_digest", side_effect=local_digest), \
             patch.object(box, "verify_release", return_value=evidence) as gate, \
             patch.object(box.subprocess, "run", side_effect=run), \
             patch.object(box.subprocess, "check_output", side_effect=git), \
             patch.object(box, "check_installed", return_value={"verified_files":40,"manifest_sha256":"a"*64}), \
             patch.dict(box.os.environ, {"GITHUB_REPOSITORY":"arthexis/gway-remote",
                   "GITHUB_REF":"refs/heads/main","GITHUB_ACTOR":"arthexis","GITHUB_TRIGGERING_ACTOR":"arthexis","GITHUB_SHA":rev}), \
             contextlib.redirect_stdout(out):
            box.install(rev, 209)
        sqlite_package.assert_called_once()
        self.assertEqual(gate.call_count, 2)
        self.assertEqual(len(operations), 2)
        result = json.loads(out.getvalue().split(" ", 1)[1])
        self.assertEqual(result["verified_files"], 40)
        self.assertEqual((result["receiver_files"], result["receiver_revision"]), (2, rev))
        self.assertFalse(result["activation"])
        self.assertEqual((result["tested_head"], result["tree"]), (sha, tree))
        self.assertEqual(result["revision"], rev)
        self.assertEqual(set(result["timings"]), {"initial_admission_seconds","checkout_and_closure_seconds",
             "final_admission_seconds","ansible_seconds","verification_seconds","total_seconds"})
        self.assertTrue(all(v >= 0 for v in result["timings"].values()))
