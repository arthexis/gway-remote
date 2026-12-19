"""Exercise ABB routing, read-only preview, and exact Reports SHA without hosts."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
REPORTS = ROOT / "scripts/deploy-ocpp-abb-1-local.sh"
ADMISSION = ROOT / "scripts/ocpp-reports-abb-admission.sh"
ARTHEXIS = ROOT / "scripts/reconcile-arthexis-main.sh"
SHA = "a" * 40
OTHER = "b" * 40


class DirectAbbTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.log = self.root / "calls"
        self.env = dict(os.environ, PATH=f"{self.root}:{os.environ['PATH']}",
                        CALLS=str(self.log), HOME="/home/ubuntu",
                        TEST_HOST="ocpp-abb-1", TEST_USER="ubuntu",
                        SHA=SHA, TARGET=SHA,
                        CI=f"{SHA} main workflow_dispatch completed success")
        self.stub("hostname", 'echo "$TEST_HOST"')
        self.stub("id", 'echo "$TEST_USER"')
        for command in ("ssh", "sudo"):
            self.stub(command, f'echo {command} >> "$CALLS"; exit 98')

    def stub(self, name, body):
        path = self.root / name
        path.write_text("#!/bin/sh\n" + body + "\n")
        path.chmod(0o755)
        return path

    def invoke(self, script, *args, **env):
        return subprocess.run(["bash", str(script), *args], text=True,
                              capture_output=True, env=self.env | env)

    def test_reports_admission_is_pinned_and_preview_needs_no_network(self):
        self.stub("git", 'echo git >> "$CALLS"; printf "%s\\trefs/heads/main\\n" "$TARGET"')
        self.stub("gh", 'echo gh >> "$CALLS"; printf "%s\\n" "$CI"')
        self.assertEqual(self.invoke(ADMISSION, "preview", "").returncode, 0)
        self.assertEqual(self.invoke(ADMISSION, "deploy", "").returncode, 2)
        self.assertEqual(self.invoke(ADMISSION, "csms-read-apply", "").returncode, 2)
        self.assertFalse(self.log.exists())
        self.assertEqual(self.invoke(ADMISSION, "deploy", SHA, TARGET=OTHER).returncode, 4)
        self.assertEqual(self.log.read_text().splitlines(), ["git"])
        for ci in ("", f"{OTHER} main workflow_dispatch completed success",
                   f"{SHA} main workflow_dispatch completed failure",
                   f"{SHA} main pull_request completed success"):
            with self.subTest(ci=ci):
                self.assertEqual(self.invoke(ADMISSION, "deploy", SHA, CI=ci).returncode, 4)
        self.assertEqual(self.invoke(ADMISSION, "deploy", SHA).returncode, 0)

    def test_arthexis_preview_is_local_and_excludes_mutating_modes(self):
        self.stub("readlink", 'printf "/opt/arthexis/releases/%s/source\\n" "$SHA"')
        self.stub("systemctl", 'test "$1" = is-active')
        self.stub("curl", 'echo healthy')
        for replacement in ("gway-001", "runner"):
            env = {"TEST_HOST": replacement} if replacement == "gway-001" else {"TEST_USER": replacement}
            self.assertEqual(self.invoke(ARTHEXIS, SHA, SHA, "", "0", "1", **env).returncode, 2)
        self.assertEqual(self.invoke(ARTHEXIS, SHA, SHA, "0"*32, "0", "1").returncode, 2)
        self.assertEqual(self.invoke(ARTHEXIS, SHA, SHA, "", "1", "1").returncode, 2)
        result = self.invoke(ARTHEXIS, SHA, SHA, "", "0", "1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ARTHEXIS_ABB_PREVIEW", result.stdout)
        self.assertFalse(self.log.exists())

    def test_reports_local_guard_and_exact_fetch_before_install(self):
        repos = self.root / "Repos"
        checkout = repos / "ocpp-reports"
        (checkout / ".git").mkdir(parents=True)
        state = self.root / "state"
        state.mkdir()
        entry = checkout / "deploy.sh"
        entry.write_text('#!/bin/sh\necho "install $*" >> "$CALLS"\n')
        entry.chmod(0o755)
        script = self.root / "reports-fixture.sh"
        script.write_text(REPORTS.read_text().replace("/home/ubuntu/Repos", str(repos))
                          .replace("/home/ubuntu/.local/state", str(state)))
        self.stub("git", """
case "$*" in
  'remote get-url origin') echo https://github.com/arthexis/ocpp-reports.git ;;
  'branch --show-current') echo main ;;
  'status --porcelain') ;;
  'rev-parse HEAD') echo "$SHA" ;;
  'fetch --no-tags origin refs/heads/main') echo fetch >> "$CALLS" ;;
  'rev-parse FETCH_HEAD') echo "$TARGET" ;;
  'merge --ff-only FETCH_HEAD') echo merge >> "$CALLS" ;;
  *) exit 99 ;;
esac
""")
        self.stub("systemctl", 'case "$1" in is-active) echo active ;; show) echo MainPID=1 ;; *) exit 99 ;; esac')
        self.stub("readlink", 'printf "/opt/ocpp-reports/releases/%s-pkg\\n" "$SHA"')
        self.assertEqual(self.invoke(script, "ocpp-reports", "preview").returncode, 0)
        self.assertEqual(self.invoke(script, "ocpp-reports", "deploy").returncode, 2)
        self.assertFalse(self.log.exists())
        self.assertFalse((state / "ocpp-abb-1-deploy.lock").exists())
        self.assertEqual(self.invoke(script, "ocpp-reports", "deploy", SHA, TARGET=OTHER).returncode, 4)
        self.assertEqual(self.log.read_text().splitlines(), ["fetch"])
        self.log.unlink()
        result = self.invoke(script, "ocpp-reports", "deploy", SHA)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.log.read_text().splitlines(), ["fetch", "merge", "install --watchtower"])
        self.assertIn(f"installed_sha={SHA}", result.stdout)


if __name__ == "__main__":
    unittest.main()
