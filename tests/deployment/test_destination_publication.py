"""No network, service manager or deployment credentials."""
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"


class PublicationTests(unittest.TestCase):
    def test_reordered_backend_attempts_and_same_revision(self):
        check = runpy.run_path(str(SCRIPTS / "backend_publication.py"))["require_forward"]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            current = root / "current"
            receipt = root / "receipt"

            def git(*args):
                return subprocess.check_output(["git", "-C", tmp, "-c", "user.name=fixture",
                                                "-c", "user.email=test@example.invalid", *args],
                                               text=True).strip()

            git("init", "-q")
            git("commit", "--allow-empty", "-m", "base")
            old = git("rev-parse", "HEAD")
            current.symlink_to("releases/" + old)
            git("commit", "--allow-empty", "-m", "next")
            new = git("rev-parse", "HEAD")
            check(root, new, current, receipt)
            receipt.write_text(json.dumps({"source_sha": new}))
            git("checkout", "-q", "--detach", old)
            with self.assertRaises(subprocess.CalledProcessError):
                check(root, old, current, receipt)
            current.unlink()
            current.symlink_to("releases/" + new)
            with self.assertRaises(subprocess.CalledProcessError):
                check(root, old, current)
            git("checkout", "-q", "--detach", new)
            check(root, new, current, receipt)
            check(root, new, current)

    def test_checks_are_inside_destination_transactions(self):
        local = (SCRIPTS / "deploy-backend-local.sh").read_text()
        self.assertLess(local.index("operator_deploy_lock_acquire"), local.index("backend_publication.py"))
        self.assertLess(local.index("backend_publication.py"), local.index("deploy(token="))
        outer = (SCRIPTS / "watchtower-auto-deploy.sh").read_text()
        self.assertLess(outer.index("operator_deploy_lock_acquire"), outer.index("backend_publication.py"))
        self.assertLess(outer.index("backend_publication.py"), outer.index("watchtower_mcp_transaction "))
        supervisor = (SCRIPTS / "stage-mcp-runtime.py").read_text().split("def supervised_deploy(")[1]
        self.assertLess(supervisor.index("with existing_deployment_lock"), supervisor.index("backend_publication.py"))
        self.assertLess(supervisor.index("backend_publication.py"), supervisor.index('"ansible-playbook"'))

    def test_reader_contention_is_local_and_released_on_exit(self):
        helper = SCRIPTS / "odoo_reader_transaction.py"
        acquire = runpy.run_path(str(helper))["_reader_directory"]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            child = [sys.executable, "-I", "-c", helper.read_text() + """
import sys
_reader_directory(Path(sys.argv[1]), os.getuid())
print("publishing", flush=True)
sys.stdin.readline()
""", tmp]
            with subprocess.Popen(child, stdout=subprocess.PIPE, stdin=subprocess.PIPE, text=True) as process:
                try:
                    self.assertEqual(process.stdout.readline(), "publishing\n")
                    with self.assertRaises(BlockingIOError):
                        acquire(root, os.getuid())
                    independent = root / "independent"
                    independent.mkdir()
                    os.close(acquire(independent, os.getuid()))
                finally:
                    process.terminate()
                    process.wait(timeout=5)
            os.close(acquire(root, os.getuid()))
            (root / ".odoo-watchtower-reader").chmod(0o777)
            with self.assertRaises(PermissionError):
                acquire(root, os.getuid())

    def test_busy_reader_prevents_opt_in_and_stage_writes(self):
        publisher = runpy.run_path(str(SCRIPTS / "watchtower-odoo-local-optin.py"))
        ns = {"__name__": "fixture"}
        exec(publisher["gateway_payload"](), ns)
        self.assertIn("reader_transaction", ns)

        def busy():
            raise BlockingIOError("busy reader")

        with patch.dict(ns, {"gateway_transaction": lambda: None, "reader_transaction": busy}):
            for phase in (["watchtower-upgrade", "a" * 40], ["watchtower-prepare"], ["watchtower-reconcile"]):
                with patch.object(sys, "argv", ["-", *phase]), self.assertRaises(BlockingIOError):
                    ns["main"]()
        stage = (SCRIPTS / "watchtower-odoo-stage.py").read_text()
        self.assertLess(stage.index("reader_fd = reader_transaction()"), stage.index('SUPERVISOR, str(reader_fd), "100"'))
        self.assertIn('helper["publish"](', stage)
        self.assertIn("reader_fd, stdout=subprocess.DEVNULL", stage)
