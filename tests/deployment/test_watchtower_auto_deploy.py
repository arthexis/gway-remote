"""D1: automatic Watchtower deployment must use the existing locked Ansible path."""
from pathlib import Path
import tempfile
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github/workflows/deploy-backend.yml"
SCRIPT = ROOT / "scripts/watchtower-auto-deploy.sh"
PLAYBOOK = ROOT / "ansible/playbooks/watchtower-mcp.yml"


class WatchtowerAutoDeployTests(unittest.TestCase):
    def test_only_manual_main_and_existing_runner(self):
        workflow = WORKFLOW.read_text()
        self.assertIn("on:\n  workflow_dispatch:", workflow)
        self.assertNotIn("  push:", workflow)
        self.assertIn("needs: admission", workflow)
        self.assertIn("WATCHTOWER_DEPLOY: ${{ needs.admission.outputs.watchtower_deploy }}", workflow)
        self.assertIn("runs-on: [self-hosted, Linux, ARM64, gway-001]", workflow)
        self.assertIn("github.ref == 'refs/heads/main'", workflow)
        self.assertIn("github.sha", workflow)
        self.assertIn("TARGET_SHA", workflow)
        self.assertIn("runs-on: [self-hosted, Linux, watchtower]", workflow)
        self.assertIn("actions/checkout@v4", workflow)
        self.assertIn("persist-credentials: false", workflow)
        self.assertIn("python3 scripts/deploy-backend-pair.py", workflow)
        self.assertIn("github.actor == 'arthexis'", workflow)
        self.assertNotIn("secrets.", workflow)

    def test_hard_pinned_known_host_is_preserved_for_joint_verification(self):
        verify = (ROOT / "scripts/deploy-backend-verify.sh").read_text()
        for required in ("BatchMode=yes", "StrictHostKeyChecking=yes", "gelectriic.com"):
            self.assertIn(required, verify)
        for forbidden in ("StrictHostKeyChecking=no", "UserKnownHostsFile=/dev/null", "GH_TOKEN"):
            self.assertNotIn(forbidden, verify)
        baseline = (ROOT / "scripts/deploy-backend-base.sh").read_text()
        self.assertNotIn("ssh ", baseline)
        self.assertIn("gway-mcp-gateway.service", baseline)
        self.assertIn("gway-remote-mcp.service", baseline)

    def test_watchtower_wrapper_always_invokes_local_sibling_installer(self):
        # Hermetic facade: the real installer is never executed, and any
        # attempted SSH would fail the test instead of contacting a host.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wrapper = root / "deploy-backend-watchtower.sh"
            wrapper.write_bytes((ROOT / "scripts/deploy-backend-watchtower.sh").read_bytes())
            installer = root / "watchtower-auto-deploy.sh"
            installer.write_text(
                '#!/bin/sh\n[ "$#" = 1 ] || exit 90\n'
                'printf "%s|%s|%s\\n" "$1" "$GWAY_DEPLOY_PARALLEL" "$PUSH_BEFORE"\n'
                'exit 37\n')
            ssh = root / "ssh"
            ssh.write_text("#!/bin/sh\necho unexpected-ssh >&2\nexit 91\n")
            ssh.chmod(0o700)
            for old_flag in (None, "false", "true"):
                env = {"PATH": f"{root}:/usr/bin:/bin", "GITHUB_SHA": "a" * 40,
                       "GWAY_DEPLOY_PARALLEL": "true", "PUSH_BEFORE": "b" * 40}
                if old_flag is not None:
                    env["GWAY_WATCHTOWER_LOCAL"] = old_flag
                result = subprocess.run(["bash", str(wrapper)], cwd="/", env=env,
                                        capture_output=True, text=True, timeout=3)
                self.assertEqual(result.returncode, 37, result.stderr)
                self.assertEqual(result.stdout.strip(), f"{'a' * 40}|true|{'b' * 40}")
                self.assertNotIn("unexpected-ssh", result.stderr)
            env.pop("GITHUB_SHA")
            result = subprocess.run(["bash", str(wrapper)], cwd="/", env=env,
                                    capture_output=True, text=True, timeout=3)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, "")

    def test_remote_executes_only_fixed_existing_ansible(self):
        script = SCRIPT.read_text()
        self.assertEqual(subprocess.run(["sh", "-n", str(SCRIPT)], capture_output=True).returncode, 0)
        self.assertIn('[ "$(id -un)" = ubuntu ]', script)
        self.assertIn("sudo -n true", script)
        self.assertIn("operator_deploy_lock_acquire", script)
        self.assertIn('state="$state_dir"', script)
        self.assertIn('git clone --quiet --no-local --no-checkout -- "$runner_source" "$tmp/source"', script)
        self.assertNotIn("--branch main", script)
        self.assertIn('"${GITHUB_SHA:-}" = "$sha"', script)
        self.assertIn('"${GITHUB_REPOSITORY:-}" = arthexis/gway-remote', script)
        self.assertIn('observed=$(git -C "$tmp/source" rev-parse --verify HEAD)', script)
        self.assertIn('[ "$observed" = "$sha" ]', script)
        self.assertNotIn("ansible/playbooks/watchtower-mcp.yml", script)
        include = script.index('. "$tmp/source/scripts/watchtower-mcp-transaction.sh"')
        call = script.index('watchtower_mcp_transaction "$tmp/source" "$sha"')
        self.assertLess(script.index('git -C "$tmp/source" status --porcelain'), include)
        self.assertLess(include, call)
        self.assertLess(call, script.index("watchtower-enrollment-refresh.yml"))
        stager = (ROOT / "scripts/stage-mcp-runtime.py").read_text()
        self.assertIn("ansible/playbooks/watchtower-mcp.yml", stager)
        self.assertIn("mcp_supervised=true", stager)
        self.assertIn('actual=$(readlink /opt/gway-mcp/current)', script)
        self.assertIn('[ "$actual" = "releases/$sha" ]', script)
        self.assertIn("gway-mcp-link.service", script)
        self.assertIn("gway-mcp-gateway.service", script)
        for forbidden in ("git reset --hard", "ssh-keyscan", "sudo chmod", "systemctl enable",
                          "systemctl restart", "nginx", "curl | sh",
                          "gway-remote-deploy.service", "authorized_keys"):
            self.assertNotIn(forbidden, script)
        self.assertIn("rescue:", PLAYBOOK.read_text())

    def test_disposable_source_uses_admitted_checkout_even_after_local_main_advances(self):
        # Run only the pure source selection block in a hermetic repository.
        # No host service, sudo, DNS or external network is involved.
        script = SCRIPT.read_text()
        block = script.split("# The protected workflow already delivered", 1)[1]
        block = block[block.index("runner_source="):block.index("# Recheck the admitted local baseline")]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "runner"
            source.mkdir()
            def git(*args):
                return subprocess.check_output(["git", "-C", str(source), *args], text=True).strip()
            git("init", "-q", "-b", "main")
            git("config", "user.name", "Fixture")
            git("config", "user.email", "fixture@example.invalid")
            git("remote", "add", "origin", "https://github.com/arthexis/gway-remote.git")
            (source / "file").write_text("approved")
            git("add", "file")
            git("commit", "-qm", "approved")
            approved = git("rev-parse", "HEAD")
            (source / "file").write_text("later")
            git("commit", "-qam", "later")
            git("checkout", "-q", "--detach", approved)
            # Exercise the actual checkout@v4 shape too: shallow detached
            # checkout, promoted SHA no longer at the upstream tip.
            shallow = root / "shallow"
            subprocess.run(["git", "clone", "-q", "--depth", "1", "--no-local", str(source), str(shallow)],
                           check=True, capture_output=True)
            subprocess.run(["git", "-C", str(shallow), "remote", "set-url", "origin",
                            "https://github.com/arthexis/gway-remote.git"], check=True)
            body = block.replace('runner_source="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)"',
                                 'runner_source="$RUNNER_SOURCE"')
            for runner, sha, expected in ((source, approved, 0), (shallow, approved, 0),
                                           (source, "a" * 40, 3)):
                with self.subTest(sha=sha, runner=runner), tempfile.TemporaryDirectory(dir=root) as stage:
                    result = subprocess.run(["sh", "-c", "set -eu\n" + body],
                        env={"PATH": "/usr/bin:/bin", "GITHUB_ACTIONS": "true",
                             "GITHUB_REPOSITORY": "arthexis/gway-remote",
                             "GITHUB_REF": "refs/heads/main", "GITHUB_SHA": sha,
                             "sha": sha, "tmp": stage, "RUNNER_SOURCE": str(runner)},
                        capture_output=True, text=True)
                    self.assertEqual(result.returncode, expected, result.stderr)
                    if expected == 0:
                        self.assertEqual((Path(stage) / "source" / "file").read_text(), "approved")
                    else:
                        self.assertFalse((Path(stage) / "source").exists())

    def test_supervisor_handoff_excludes_competitors_and_fails_closed(self):
        # Use a real fd 9 and flock. All host paths and service actions
        # are replaced in this disposable shell, including passwd lookup.
        handoff = (ROOT / "scripts/watchtower-mcp-transaction.sh").read_text()
        handoff = handoff.replace("/opt/gway-mcp/", "$HOME/runtime/")
        handoff = handoff.replace("/etc/systemd/journald@gway-mcp-deploy.conf.d/60-retention.conf", "$HOME/policy")
        helper = (ROOT / "scripts/operator-deploy-lock.sh").read_text()
        helper = helper.replace("operator_home=$(/usr/bin/python3 -c 'import os,pwd; print(pwd.getpwuid(os.getuid()).pw_dir)')", "operator_home=$HOME")
        shell = r"""
set -eu
fixture_home() { echo "$HOME"; }
case "$MODE" in failed|compatible|no-socket|no-receipt|lost) touch "$HOME/policy";; esac
git() {
    case "$3" in
        rev-parse) echo "$SHA" ;;
        diff) return 0 ;;
        *) exit 80 ;;
    esac
}
check_locked() {
    if flock -n "$lock" true; then exit 81; fi
}
timeout() {
    [ "$1" = 5s ] || [ "$1" = 15s ] || exit 87
    shift
    "$@"
}
systemctl() {
    [ "$*" = "show -p InvocationID --value gway-mcp-boot-reconciliation.service" ] || exit 93
    printf '%032d\n' 1
}
sudo() {
    [ "$1" = -n ] || exit 82
    if [ "$2" = /usr/bin/journalctl ]; then
        case "$*" in
            *"--unit=gway-mcp-event-probe-"*)
                check_locked
                [ "$MODE" != no-receipt ] || return 1
                echo "gway_mcp_probe_v1 $probe_id"
                return 0 ;;
            *"SYSLOG_IDENTIFIER=gway-mcp-deploy"*)
                printf '{"MESSAGE":"gway_mcp_transaction %s configuration"}\n' "$attempt"
                printf '{"MESSAGE":"gway_mcp_transaction %s ansible"}\n' "$attempt"
                printf '{"MESSAGE":"gway_mcp_task_v1 %s task_failed Reject unsafe local unit overrides before either service restarts"}\n' "$attempt"
                printf '{"MESSAGE":"gway_mcp_task_v1 %s task_failed private fixture"}\n' "$attempt"
                printf '{"MESSAGE":"gway_mcp_failure_v1 %s %s ansible exit_2"}\n' "$attempt" "$SHA"
                return 0 ;;
            *"gway_mcp_fallback_v1"*)
                case "$*" in *"--namespace="*) exit 88;; esac
                echo "gway_mcp_fallback_v1 $attempt $SHA ansible exit_2"
                echo "gway_mcp_fallback_v1 $attempt $SHA ansible exit_2 private fixture"
                return 0 ;;
            *" complete$"*)
                [ "$MODE" != lost ] || return 1
                echo "gway_mcp_transaction $attempt complete"
                return 0 ;;
        esac
        if [ "$MODE" = recovery-failed ]; then
            case "$*" in *"_SYSTEMD_INVOCATION_ID=00000000000000000000000000000001"*) ;; *) exit 94;; esac
            echo 'watchtower_recovery_phase frozen'
            echo 'watchtower_recovery_phase frozen sensitive fixture'
            echo 'private fixture output'
            return 0
        fi
        if [ -f "$HOME/policy" ]; then
            case "$*" in *"--namespace=gway-mcp-deploy"*) ;; *) exit 98;; esac
        fi
        if [ "$MODE" = compatible ]; then
            printf '    "msg": "gway_mcp_compatible %s %s"\n' "$attempt" "$SHA"
            return 0
        fi
        if [ "$MODE" = success ] || [ "$MODE" = recovered ]; then
            printf '    "msg": "gway_mcp_compatible %s %s"\n' "$attempt" "wrong" "stale" "$SHA"
            echo "private fixture output"
            return 0
        fi
        [ "$MODE" = failed ] || exit 82
        printf '%s\n' "gway_mcp_transaction $attempt ansible" \
            "gway_mcp_failure_v1 $attempt $SHA ansible exit_2" \
            "gway_mcp_failure_v1 $attempt $SHA ansible exit_2 private fixture" \
            "gway_mcp_transaction $attempt cleanup" \
            "gway_mcp_transaction $attempt cleanup private fixture" \
            "gway_mcp_transaction 00000000000000000000000000000000 complete" \
            "private fixture output"
        return 0
    fi
    if [ "$2" = /usr/bin/systemctl ]; then
        [ "$*" = "-n /usr/bin/systemctl start gway-mcp-boot-reconciliation.service" ] || exit 90
        flock -n "$lock" true || exit 91
        echo recovery
        case "$MODE" in
            recovery-failed) return 1 ;;
            recovery-retained) return 0 ;;
            recovery-replaced) mv "$lock" "$lock.old"; (umask 077; : > "$lock") ;;
            recovered) ;;
            *) exit 92 ;;
        esac
        rm "$HOME/runtime/.runtime-transition.json"
        return 0
    fi
    [ "$2" = /usr/bin/systemd-run ] || exit 82
    case "$*" in
        *"--unit=gway-mcp-event-probe-"*)
            check_locked
            case "$*" in *"--property=Requires=systemd-journald@gway-mcp-deploy.socket"*) ;; *) exit 95;; esac
            [ "$MODE" != no-socket ] || return 1
            return 0 ;;
        *"--supervised-deploy --source $HOME/source --revision $SHA") ;;
        *) exit 83 ;;
    esac
    flock -n "$lock" true || exit 84
    if [ -f "$HOME/policy" ]; then
        case "$*" in *"--setenv=GWAY_MCP_DEPLOY_EVENTS=1 --property=StandardOutput=null --property=StandardError=null"*) ;; *) exit 99;; esac
    fi
    echo transaction
    if [ "$MODE" = failed ]; then return 42; fi
    if [ "$MODE" = interrupted ]; then touch "$HOME/runtime/.runtime-transition.json"; fi
    if [ "$MODE" = replaced ]; then mv "$lock" "$lock.old"; (umask 077; : > "$lock"); fi
    if [ "$MODE" != wrong ]; then ln -sfn "releases/$SHA" "$HOME/runtime/current"; fi
}
lock="$HOME/.local/state/gway-remote/deploy.lock"
(umask 077; : > "$lock")
""" + helper + r"""
operator_deploy_lock_acquire
""" + handoff + r"""
watchtower_mcp_transaction "$HOME/source" "$SHA"
check_locked
echo continued
"""
        for mode, code, output in [
            ("recovery-failed", 3, ["prepare", "recovery"]),
            ("recovery-retained", 3, ["prepare", "recovery"]),
            ("recovery-replaced", 3, ["prepare", "recovery"]),
            ("recovered", 0, ["prepare", "recovery", "publication",
                              "Watchtower recovery verified; continuing reviewed deployment",
                              "transaction", "watchtower_compatible_archived=unobserved", "continued"]),
            ("no-socket", 3, []),
            ("no-receipt", 3, []),
            ("lost", 3, ["prepare", "transaction"]),
            ("failed", 42, ["prepare", "transaction"]),
            ("wrong", 3, ["prepare", "transaction"]),
            ("interrupted", 3, ["prepare", "transaction"]),
            ("replaced", 3, ["prepare", "transaction"]),
            ("success", 0, ["prepare", "transaction", "watchtower_compatible_archived=unobserved", "continued"]),
            ("compatible", 0, ["prepare", "transaction", "watchtower_compatible_archived=" + "a"*40, "continued"]),
        ]:
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / ".local/state/gway-remote").mkdir(parents=True)
                (root / "runtime").mkdir()
                if mode == "failed":
                    (root / "source").symlink_to(ROOT)
                if mode.startswith("recovery-") or mode == "recovered":
                    (root / "runtime/.runtime-transition.json").write_text("private fixture")
                    (root / "runtime/current").symlink_to("releases/previous")
                    (root / "source/scripts").mkdir(parents=True)
                    (root / "source/scripts/backend_publication.py").write_text("print('publication')")
                play = root / "ansible-playbook"
                play.write_text("""#!/bin/sh
set -eu
[ "$1" = "$HOME/source/ansible/playbooks/watchtower-mcp-supervisor.yml" ] || exit 85
if flock -n "$HOME/.local/state/gway-remote/deploy.lock" true; then exit 86; fi
echo prepare
""")
                play.chmod(0o700)
                result = subprocess.run(["/bin/sh", "-c", shell], timeout=10, capture_output=True,
                                        text=True, cwd=tmp, env={"HOME": tmp, "SHA": "a"*40,
                                        "MODE": mode, "PATH": tmp + ":/usr/bin:/bin"})
                self.assertEqual(result.returncode, code, result.stderr)
                self.assertEqual(result.stdout.splitlines(), output)
                if mode == "recovery-failed":
                    self.assertIn("watchtower_recovery_phase frozen\n", result.stderr)
                    self.assertNotIn("fixture", result.stderr)
                    self.assertEqual((root / "runtime/.runtime-transition.json").read_text(), "private fixture")
                if mode == "failed":
                    self.assertRegex(result.stderr, r"gway_mcp_transaction [0-9a-f]{32} ansible")
                    self.assertRegex(result.stderr, r"gway_mcp_transaction [0-9a-f]{32} cleanup")
                    self.assertRegex(result.stderr, r"gway_mcp_failure_v1 [0-9a-f]{32} a{40} ansible exit_2")
                    self.assertRegex(result.stderr, r"gway_mcp_fallback_v1 [0-9a-f]{32} a{40} ansible exit_2")
                    self.assertIn("Reject unsafe local unit overrides before either service restarts", result.stderr)
                    self.assertIn("failed (exit 42)", result.stderr)
                    self.assertNotIn("private fixture", result.stderr)
                    self.assertNotIn("00000000000000000000000000000000", result.stderr)

    def test_invalid_revisions_fail_without_probing_watchtower(self):
        for args in ([], ["abc"], ["g" * 40], ["a" * 39], ["a" * 41], ["a" * 40, "extra"]):
            with self.subTest(args=args):
                proc = subprocess.run(["sh", str(SCRIPT), *args],
                                      text=True, capture_output=True, timeout=3)
                self.assertEqual(proc.returncode, 2, proc.stderr)


if __name__ == "__main__":
    unittest.main()
