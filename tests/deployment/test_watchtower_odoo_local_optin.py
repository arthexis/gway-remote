from pathlib import Path
import runpy
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
module = runpy.run_path(str(ROOT / "scripts" / "watchtower-odoo-local-optin.py"))


class OptInTests(unittest.TestCase):
    def test_identity_rejects_non_odoo_origins_and_unknown_fields(self):
        cfg = {"url": "https://www.gelectriic.com", "database": "fixture", "username": "fixture",
               "password": "fixture-only"}
        self.assertEqual(module["validate_identity"](cfg), cfg)
        for url in ("http://www.gelectriic.com", "https://evil.example", "https://www.gelectriic.com@evil.example"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                module["validate_identity"]({**cfg, "url": url})
        with self.assertRaises(ValueError):
            module["validate_identity"]({**cfg, "scope": "execute"})

    def test_owner_only_voluntary_dispatch(self):
        workflow = (ROOT / ".github/workflows/watchtower-odoo-local-optin.yml").read_text()
        self.assertIn("workflow_dispatch:", workflow)
        self.assertIn("github.actor == 'arthexis'", workflow)
        self.assertIn("github.ref == 'refs/heads/main'", workflow)
        self.assertNotIn("\n  push:", workflow)
        self.assertNotIn("secrets.", workflow)

    def test_probe_only_uses_closed_read_and_logs_only_marker(self):
        code = module["PROBE"]
        compile(code, "Odoo opportunity smoke", "exec")
        self.assertIn("crm_opportunity_search", code)
        self.assertIn('assert reply == {"result":[]}', code)
        self.assertNotIn("create", code)
        self.assertIn('print("odoo_read_probe=passed")', code)

    def test_live_flag_probe_returns_only_grep_status(self):
        from types import SimpleNamespace
        g = module["flag_loaded"].__globals__
        with patch.dict(g, {"run": lambda *args: b"123"}), patch(
                "subprocess.run", return_value=SimpleNamespace(returncode=0)) as invoke:
            self.assertTrue(module["flag_loaded"]())
            self.assertIn("-zFxq", invoke.call_args.args[0])
            self.assertIn("/proc/123/environ", invoke.call_args.args[0])
            self.assertEqual(invoke.call_args.kwargs["capture_output"], True)


class PublicationTests(unittest.TestCase):
    def test_only_observation_phases_leave_the_queue(self):
        workflow = (ROOT / ".github/workflows/watchtower-odoo-local-optin.yml").read_text()
        header, jobs = workflow.split("\njobs:\n")
        verify, publish = jobs.split("\n  optin:\n")
        self.assertNotIn("concurrency:", verify)
        self.assertIn("startsWith(inputs.phase, 'verify') && format('observation-{0}', github.run_id) || 'watchtower-odoo-reader'", header)
        self.assertIn("inputs.phase == 'reconcile' && 'watchtower-gateway-service' || format('reader-{0}', github.run_id)", publish)
        self.assertIn("queue: max", publish)
        self.assertIn("cancel-in-progress: false", publish)
        self.assertIn("verify|verify-vehicles|verify-quotes|verify-blog|verify-preview) ;;", verify)
        for job in (verify, publish):
            self.assertIn("github.actor == 'arthexis'", job)
            self.assertIn("github.ref == 'refs/heads/main'", job)
            self.assertIn('test "$(git rev-parse HEAD)" = "$GITHUB_SHA"', job)
        for phase in header.split("options: [")[1].split("]")[0].split(", "):
            self.assertEqual(f'"{phase}"' in verify, phase.startswith("verify"))
            self.assertEqual(f'"{phase}"' in publish, not phase.startswith("verify"))

    def test_read_fails_across_gateway_restart(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        verify = module["watchtower_verify"]
        admin = Mock(return_value=b"watchtower_odoo_local_read=returned\n")
        with patch.dict(verify.__globals__, admin=admin,
                        gateway_invocation=Mock(side_effect=["a"*32, "b"*32])), \
                patch("pwd.getpwuid", return_value=SimpleNamespace(pw_name="ubuntu")):
            with self.assertRaisesRegex(RuntimeError, "gateway changed"):
                verify()
        self.assertIn("_SYSTEMD_INVOCATION_ID=" + "a"*32, admin.call_args.args)

    def test_observation_during_publication_and_failed_probe_rollback(self):
        for outcome in ("success", "failed", "foreign", "reload", "missing"):
            with self.subTest(outcome=outcome):
                self.exercise(outcome)

    def exercise(self, outcome):
        from concurrent.futures import ThreadPoolExecutor
        from contextlib import redirect_stdout
        from io import StringIO
        import os
        import tempfile
        from types import SimpleNamespace

        upgrade = module["watchtower_upgrade"]
        g = upgrade.__globals__
        with tempfile.TemporaryDirectory() as temp, ThreadPoolExecutor(1) as pool:
            root = Path(temp)
            old, new, other = [root / "releases" / (c*40) for c in "abc"]
            for folder in (old, new, other):
                folder.mkdir(parents=True)
            reader = root / "current"
            reader.symlink_to(old)
            (root / "prepared").symlink_to(new)
            drop = root / "override"
            base = root / "base"
            base.write_bytes(g["FLAG"])
            real_stat = Path.lstat
            restarts = []
            reloads = []

            def owner_stat(path):
                info = real_stat(path)
                if path.parent == root:
                    return SimpleNamespace(st_uid=0, st_mode=info.st_mode,
                                           st_dev=info.st_dev, st_ino=info.st_ino)
                return info

            def run(*args, payload=None):
                if args[0] == "systemctl":
                    if args[1] == "show":
                        return b"a"*32
                    self.assertEqual(args[1], "is-active")
                    return b""
                self.assertEqual(args, ("/usr/bin/sudo", "-n", "/usr/bin/tee", str(drop)))
                drop.write_bytes(payload)

            def admin(command, *args):
                if command == "cat":
                    return Path(args[-1]).read_bytes()
                if command == "journalctl":
                    self.assertIn("_SYSTEMD_INVOCATION_ID=" + "a"*32, args)
                    return b"watchtower_odoo_local_read=returned\n"
                if command == "ln":
                    Path(args[-1]).symlink_to(args[-2])
                elif command == "mv":
                    os.replace(args[-2], args[-1])
                elif command == "rm":
                    Path(args[-1]).unlink(missing_ok=True)
                elif command == "systemctl":
                    if args[0] == "restart":
                        restarts.append(reader.resolve())
                    elif args[0] == "daemon-reload":
                        reloads.append(drop.exists())
                        if outcome == "missing":
                            drop.unlink()
                        elif outcome == "reload" and len(reloads) == 1:
                            raise RuntimeError("reload failed")
                elif command == "/usr/bin/python3":
                    return b"odoo_read_probe=passed"
                else:
                    raise AssertionError(command)

            def probe(label):
                self.assertEqual(reader.resolve(), new)
                pool.submit(g["watchtower_verify"]).result(timeout=5)
                if outcome == "foreign":
                    replacement = root / "replacement"
                    replacement.symlink_to(other)
                    replacement.replace(reader)
                if outcome in ("failed", "foreign"):
                    raise RuntimeError("failed probe")

            output = StringIO()
            with patch.dict(g, READER=reader, DROP=base, CRM_DROP=drop, admin=admin, run=run,
                            flag_loaded=lambda: True, gateway_health=lambda: None,
                            trusted_release=lambda r, rev: r / "releases" / rev,
                            probe_reads=probe, require_absent=lambda p: self.assertFalse(p.exists())), \
                    patch("pwd.getpwuid", return_value=SimpleNamespace(pw_name="ubuntu")), \
                    patch.object(Path, "lstat", owner_stat), redirect_stdout(output):
                if outcome == "success":
                    upgrade(new.name)
                    self.assertEqual(reader.resolve(), new)
                    self.assertEqual(drop.read_bytes(), g["CRM_FLAG"])
                else:
                    error = "reverted" if outcome in ("failed", "reload") else "reconciliation required"
                    with self.assertRaisesRegex(RuntimeError, error):
                        upgrade(new.name)
                    expected = {"foreign": other, "missing": new}.get(outcome, old)
                    self.assertEqual(reader.resolve(), expected)
                    self.assertFalse(drop.exists())
                self.assertIn("watchtower_odoo_local_verified=1", output.getvalue())
                self.assertEqual(restarts, [new, old] if outcome in ("failed", "reload") else [new])
                if outcome == "reload":
                    self.assertEqual(reloads, [True, False])
