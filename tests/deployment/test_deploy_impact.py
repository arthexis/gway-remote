"""Hermetic push-impact policy and workflow admission wiring."""
import pathlib
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from gway_remote import deploy_impact

from gway_remote.deploy_impact import SAFE_PATHS, ANDROID_DELIVERY_PATHS, AEON_DELIVERY_PATHS, ANDROID_LITURGIA_PATHS, ANDROID_RESIDUAL_UX_PATHS, POLICY_PATHS, classify_paths, classify_push

ROOT = pathlib.Path(__file__).resolve().parents[2]


class PushImpactTests(unittest.TestCase):
    def test_abb_public_ingress_scope(self):
        paths = [
            "deploy/abb/arthexis-ingress.py",
            "deploy/abb/arthexis.com.conf",
            "docs/operations/arthexis-ingress.md",
            "tests/deployment/test_arthexis_ingress.py",
            "deploy/abb/arthexis-activate.py",
        ]
        self.assertEqual(classify_paths(paths), "skip")
        self.assertEqual(classify_paths(paths + sorted(POLICY_PATHS)), "skip")
        self.assertEqual(classify_paths(paths + ["gway_remote/security.py"]), "deploy")
        self.assertEqual(classify_paths(paths + ["gway_remote/deploy_impact.py"]), "deploy")
        self.assertEqual(classify_paths(["deploy/abb/unreviewed.py"]), "deploy")

    def test_operator_reconciliation_is_independent_of_installation(self):
        evidence = {"scripts/reconcile-backend-runs.py",
                    "tests/deployment/test_backend_reconciliation.py",
                    "docs/operations/backend-deployment.md"}
        for paths in (evidence, evidence | POLICY_PATHS):
            self.assertEqual(classify_paths(sorted(paths)), "skip")
            for extra in ("scripts/reconcile-backend-new.py", "scripts/deploy-backend-local.sh",
                          ".github/workflows/deploy-backend.yml", "gway_remote/deployment.py"):
                self.assertEqual(classify_paths(sorted(paths | {extra})), "deploy")

    def test_offline_recovery_inputs_are_exact_and_mixed_changes_deploy(self):
        mail = {"recovery/group-mail-replay.py", "recovery/mail-replay.md",
                "tests/test_recovery_mail.py"}
        owners = {"recovery/README.md", "recovery/group-artifact-recovery.py",
                  "recovery/group-remote-continuation.py", "tests/test_recovery_owner_profiles.py"}
        self.assertEqual(deploy_impact.BOX_OFFLINE_RECOVERY_PATHS, mail | owners)
        for changed in (mail, owners, mail | owners, mail | owners | POLICY_PATHS):
            self.assertEqual(classify_paths(sorted(changed)), "skip")
            for path in ("recovery/group-new.py", "recovery/install.sh", "tests/test_recovery_new.py",
                         "gway_remote/artifact_store.py", "gway_remote/watchtower_exec_transport.py",
                         "gway_remote/release_artifacts.py", "scripts/stage-mcp-runtime.py",
                         "deploy/mcp-bearer/gway-mcp-gateway.service", ".github/workflows/deploy-backend.yml"):
                with self.subTest(path=path):
                    self.assertEqual(classify_paths([*changed, path]), "deploy")
        for path in POLICY_PATHS:
            self.assertEqual(classify_paths([*mail, path]), "deploy")

    def test_offline_push_leaves_committed_runtime_payloads_unchanged(self):
        from gway_remote.release_artifacts import archive_files, committed_archive

        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)

            def runner(argv, **kwargs):
                return subprocess.run(["git", "-C", directory, *argv[1:]], **kwargs)

            def git(*args):
                return runner(["git", *args], capture_output=True, check=True).stdout.decode().strip()

            def commit(paths):
                for name in paths:
                    path = root / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(name + "\n")
                git("add", ".")
                git("commit", "-qm", "fixture")
                return git("rev-parse", "HEAD")

            def payloads(revision):
                _, package = committed_archive(root, revision)
                roots = ("gway_remote", "deploy/mcp-bearer")
                _, runtime = committed_archive(root, revision, roots=roots)
                return archive_files(package), archive_files(runtime, roots=roots)

            git("init", "-q")
            git("config", "user.email", "test@example.invalid")
            git("config", "user.name", "Fixture")
            base = commit(["gway_remote/__init__.py", "deploy/mcp-bearer/example.service"])
            offline = commit(deploy_impact.BOX_OFFLINE_RECOVERY_PATHS)
            self.assertEqual(classify_push(base, offline, runner=runner), "skip")
            self.assertEqual(payloads(base), payloads(offline))
            mixed = commit(["gway_remote/artifact_store.py"])
            self.assertNotEqual(payloads(base), payloads(mixed))
            self.assertEqual(classify_push(base, mixed, runner=runner), "deploy")
            # Even an approved destination must not hide a runtime deletion.
            git("mv", "-f", "gway_remote/artifact_store.py", "recovery/group-artifact-recovery.py")
            git("commit", "-qm", "move out of runtime")
            self.assertEqual(classify_push(mixed, git("rev-parse", "HEAD"), runner=runner), "deploy")

    def test_recovery_fixture_never_exempts_a_gate_or_ledger_change(self):
        evidence = [*POLICY_PATHS, "tests/deployment/test_prepared_recovery_1031.py",
                    "docs/operations/backend-deployment.md"]
        self.assertEqual(classify_paths(evidence), "skip")
        for production in ("scripts/stage-mcp-runtime.py", "gway_remote/watchtower_exec_update_gate.py",
                           "gway_remote/watchtower_exec_transport.py", "gway_remote/agentops_coordination.py"):
            self.assertEqual(classify_paths([*evidence, production]), "deploy")

    def test_supervisor_fixture_does_not_exempt_production_stager(self):
        evidence = ["scripts/test-watchtower-supervisor-systemd.sh",
                    "docs/operations/backend-deployment.md"]
        self.assertEqual(classify_paths([*POLICY_PATHS, *evidence]), "skip")
        for production in ("scripts/stage-mcp-runtime.py", "scripts/watchtower-auto-deploy.sh",
                           "scripts/watchtower-mcp-transaction.sh", "ansible/playbooks/watchtower-mcp.yml"):
            self.assertEqual(classify_paths([*POLICY_PATHS, *evidence, production]), "deploy")

    def test_exact_v1_paths_only(self):
        self.assertEqual(classify_paths(sorted(SAFE_PATHS)), "skip")
        for path in SAFE_PATHS:
            self.assertEqual(classify_paths([path]), "skip")
        for path in (".github/workflows/deploy-backend.yml", "deploy.sh",
                     "gway_remote/mcp_http.py", "docs/operator-commands.md",
                     "scripts/watchtower-auto-deploy.sh",
                     "gway_remote/development_evidence.py/extra"):
            self.assertEqual(classify_paths([*SAFE_PATHS, path]), "deploy")

    def test_arthexis_abb_delivery_does_not_redeploy_backend(self):
        reviewed = deploy_impact.ARTHEXIS_ABB_DELIVERY_PATHS | POLICY_PATHS
        self.assertEqual(classify_paths(sorted(reviewed)), "skip")
        self.assertEqual(classify_paths(sorted(reviewed | {"gway_remote/mcp_deployment_broker.py"})), "deploy")

    def test_reports_abb_delivery_does_not_redeploy_backend(self):
        reviewed = deploy_impact.REPORTS_ABB_DELIVERY_PATHS | POLICY_PATHS | {"scripts/stage-abb-deployments.py"}
        self.assertEqual(classify_paths(sorted(reviewed)), "skip")
        self.assertEqual(classify_paths(sorted(reviewed | {"gway_remote/mcp_deployment_broker.py"})), "deploy")

    def test_explicit_runner_diagnostics_delivery_does_not_redeploy_backend(self):
        reviewed = deploy_impact.RUNNER_DIAGNOSTICS_PATHS | POLICY_PATHS
        self.assertEqual(classify_paths(sorted(reviewed)), "skip")
        self.assertEqual(classify_paths(sorted(reviewed | {"gway_remote/mcp_http.py"})), "deploy")

    def test_standalone_mail_changes_do_not_redeploy_backend(self):
        reviewed = deploy_impact.GWAY_MAIL_DELIVERY_PATHS | POLICY_PATHS
        self.assertEqual(classify_paths(sorted(reviewed)), "skip")
        self.assertEqual(classify_paths(sorted(reviewed | {"gway_remote/mcp_http.py"})), "deploy")

    def test_inactive_box_timer_recipe_does_not_redeploy_backend(self):
        reviewed = deploy_impact.GWAY_BOX_TIMER_DELIVERY_PATHS | POLICY_PATHS
        self.assertEqual(classify_paths(sorted(reviewed)), "skip")
        self.assertEqual(classify_paths(sorted(reviewed | {"ansible/inventory/deployment.yml"})), "deploy")

    def test_agentops_status_readiness_workflow_does_not_redeploy(self):
        reviewed = deploy_impact._AGENTOPS_HTTPS_CUTOVER_PATHS | POLICY_PATHS
        self.assertIn("tests/core/test_task_status_cutover.py", reviewed)
        self.assertEqual(classify_paths(sorted(reviewed)), "skip")
        self.assertEqual(classify_paths(sorted(reviewed | {"gway_remote/agentops_status_channel.py"})), "deploy")

    def test_watchtower_timing_manual_workflow_does_not_redeploy_services(self):
        reviewed = deploy_impact.WATCHTOWER_TIMING_OPERATOR_PATHS | POLICY_PATHS
        self.assertEqual(classify_paths(sorted(reviewed)), "skip")
        self.assertEqual(classify_paths(sorted(reviewed | {"gway_remote/mcp_bearer_gateway.py"})), "deploy")

    def test_runner_watchdog_exact_blobs_are_node_only(self):
        class Result:
            stdout = b''

        def check(tamper=False, mixed=False):
            paths = sorted(deploy_impact._RUNNER_WATCHDOG_PATHS)
            if mixed:
                paths.append('gway_remote/mcp_http.py')
            def git(argv, **_):
                result = Result()
                if argv[1] == 'diff':
                    result.stdout = b"\0".join(path.encode() for path in paths) + b"\0"
                elif argv[1] == 'ls-tree':
                    path = argv[-1]
                    sha = deploy_impact._RUNNER_WATCHDOG_BLOBS[path]
                    result.stdout = b"100644 blob " + (b"0" * 40 if tamper else sha) + b"\t" + path.encode() + b"\n"
                return result
            return classify_push("1" * 40, "2" * 40, runner=git)

        self.assertEqual(check(), 'node-only')
        self.assertEqual(check(tamper=True), 'deploy')
        self.assertEqual(check(mixed=True), 'deploy')

    def test_android_signing_mirror_pushes_skip_backend_installation(self):
        mirror_1182 = {
            "android/app/src/androidTest/java/com/arthexis/gwayremote/ActivityFeedComposeTest.kt",
            "android/app/src/androidTest/java/com/arthexis/gwayremote/AndroidRcLiturgiaContractTest.kt",
            "android/app/src/main/java/com/arthexis/gwayremote/features/feed/ActivityFeedPanel.kt",
            "android/app/src/main/java/com/arthexis/gwayremote/features/liturgia/DhhLinks.kt",
            "android/app/src/main/java/com/arthexis/gwayremote/features/liturgia/FixedCalendarView.kt",
            "android/app/src/main/java/com/arthexis/gwayremote/features/liturgia/LiturgiaPanel.kt",
            "android/app/src/main/java/com/arthexis/gwayremote/ui/shell/CompanionScreen.kt",
            "android/app/src/test/java/com/arthexis/gwayremote/features/liturgia/DhhLinksTest.kt",
        }
        mirror_1184 = {
            "android/app/src/androidTest/java/com/arthexis/gwayremote/AndroidRcLiturgiaContractTest.kt",
            "android/app/src/androidTest/java/com/arthexis/gwayremote/ComposePanelsTest.kt",
            "android/app/src/main/java/com/arthexis/gwayremote/features/liturgia/FixedCalendarView.kt",
            "android/app/src/main/java/com/arthexis/gwayremote/features/liturgia/LiturgiaPanel.kt",
            "android/app/src/main/java/com/arthexis/gwayremote/features/operations/OperationModulePage.kt",
        }
        combined = mirror_1182 | mirror_1184
        for paths in (mirror_1182, mirror_1184, combined, combined | POLICY_PATHS):
            with self.subTest(paths=paths):
                self.assertEqual(classify_paths(sorted(paths)), "skip")

    def test_android_signing_mirror_keeps_runtime_and_unknown_paths_deployable(self):
        mirror = deploy_impact.ANDROID_SIGNING_MIRROR_PATHS
        promotion_1186 = {
            "gway_remote/android_rc_external_promotion.py",
            "gway_remote/android_rc_precreate.py",
            "tests/infrastructure/test_android_rc_external_promotion.py",
            "tests/infrastructure/test_android_rc_precreate.py",
        }
        self.assertEqual(classify_paths(sorted(promotion_1186)), "deploy")
        self.assertEqual(classify_paths(sorted(mirror | promotion_1186)), "deploy")
        for extra in (
            "gway_remote/android_rc_external_promotion.py",
            "gway_remote/android_rc_precreate.py",
            "gway_remote/android_release_status.py",
            "android/app/src/main/java/com/arthexis/gwayremote/features/operations/NewPage.kt",
            "android/app/src/main/AndroidManifest.xml",
            "android/app/build.gradle.kts",
            "scripts/sync-android-mirror.sh",
            ".github/workflows/deploy-backend.yml",
            "gway_remote/deploy_impact.py",
        ):
            with self.subTest(extra=extra):
                self.assertEqual(classify_paths(sorted(mirror | {extra})), "deploy")

    def test_android_bridge_acceptance_only_push_1157(self):
        paths = [
            "docs/android-bridge-acceptance.md",
            "tests/infrastructure/test_android_rc_external.py",
            "tests/infrastructure/test_android_rc_external_promotion.py",
        ]
        self.assertEqual(classify_paths(paths), "skip")
        self.assertEqual(classify_paths([*paths, *POLICY_PATHS]), "skip")
        for extra in ("gway_remote/android_rc_external.py",
                      "gway_remote/android_rc_external_promotion.py",
                      "tests/infrastructure/test_android_rc_external_new.py",
                      "docs/android-bridge-acceptance.md.bak",
                      ".github/workflows/deploy-backend.yml",
                      "gway_remote/deploy_impact.py"):
            with self.subTest(extra=extra):
                self.assertEqual(classify_paths([*paths, extra]), "deploy")

    def test_android_delivery_only_and_mixed_paths(self):
        self.assertEqual(classify_paths(sorted(ANDROID_DELIVERY_PATHS)), "skip")
        self.assertEqual(classify_paths([".github/workflows/android-release-candidate-install.yml"]), "skip")
        self.assertEqual(classify_paths([".github/workflows/android-release-candidate-install.yml", "gway_remote/api.py"]), "deploy")
        for path in ("android/app/src/main/AndroidManifest.xml",
                     "gway_remote/mobile_http.py", "gway_remote/mcp_android.py",
                     "gway_remote/android_unknown.py", ".github/workflows/android-unknown.yml",
                     ".github/workflows/deploy-backend.yml", "ansible/playbooks/gway001-mcp-runtime.yml",
                     "gway_remote/android_release_candidate.py/extra"):
            with self.subTest(path=path):
                self.assertEqual(classify_paths([*ANDROID_DELIVERY_PATHS, path]), "deploy")
                self.assertEqual(classify_paths([*ANDROID_DELIVERY_PATHS, *POLICY_PATHS, path]), "deploy")

    def test_android_continuation_delivery_paths_and_runtime_status(self):
        delivery={".github/workflows/android-release-candidate-coordinate.yml",
                  "gway_remote/android_rc_metrics.py","gway_remote/android_rc_contracts.py",
                  "gway_remote/android_rc_compatibility.py","tests/infrastructure/test_android_rc_metrics.py"}
        self.assertEqual(classify_paths(sorted(delivery | POLICY_PATHS)),"skip")
        self.assertEqual(classify_paths(sorted(delivery | POLICY_PATHS | {"gway_remote/android_release_status.py"})),"deploy")

    def test_exact_liturgia_client_only_and_mixed_pushes(self):
        expected = {
            "android/app/src/androidTest/java/com/arthexis/gwayremote/AndroidRcLiturgiaContractTest.kt",
            "android/app/src/main/java/com/arthexis/gwayremote/features/liturgia/AuthenticatedLiturgiaSource.kt",
            "android/app/src/main/java/com/arthexis/gwayremote/features/liturgia/DhhLinks.kt",
            "android/app/src/main/java/com/arthexis/gwayremote/features/liturgia/LiturgiaModels.kt",
            "android/app/src/main/java/com/arthexis/gwayremote/features/liturgia/LiturgiaPanel.kt",
            "android/app/src/test/java/com/arthexis/gwayremote/features/liturgia/DhhLinksTest.kt",
        }
        self.assertEqual(ANDROID_LITURGIA_PATHS, expected)
        self.assertEqual(classify_paths(sorted(expected)), "skip")
        self.assertEqual(classify_paths(sorted(expected | POLICY_PATHS)), "skip")
        for p in expected:
            self.assertEqual(classify_paths([p]), "skip")
        for p in ("gway_remote/mobile_liturgia.py", "gway_remote/api.py",
                  "gway_remote/mcp_http.py", "deploy.sh",
                  "scripts/watchtower-auto-deploy.sh",
                  "android/app/src/main/AndroidManifest.xml",
                  "android/app/build.gradle.kts",
                  "android/app/src/main/java/com/arthexis/gwayremote/features/liturgia/Unknown.kt",
                  "android/app/src/main/java/com/arthexis/gwayremote/features/liturgia/DhhLinks.kt/extra"):
            with self.subTest(path=p):
                self.assertEqual(classify_paths(sorted(expected | {p})), "deploy")
                self.assertEqual(classify_paths(sorted(expected | POLICY_PATHS | {p})), "deploy")
        for p in POLICY_PATHS:
            self.assertEqual(classify_paths(sorted(expected | {p})), "deploy")

    def test_reviewed_residual_android_ux_paths(self):
        expected = {
            "android/app/src/androidTest/java/com/arthexis/gwayremote/ModuleNavigationComposeTest.kt",
            "android/app/src/main/java/com/arthexis/gwayremote/CompanionUpdateCheck.kt",
            "android/app/src/main/java/com/arthexis/gwayremote/ui/shell/ModuleShell.kt",
            "android/app/src/test/java/com/arthexis/gwayremote/CompanionUpdateCheckTest.kt",
        }
        self.assertEqual(ANDROID_RESIDUAL_UX_PATHS, expected)
        changed = expected | {
            "android/app/src/androidTest/java/com/arthexis/gwayremote/AndroidRcLiturgiaContractTest.kt",
            "android/app/src/main/java/com/arthexis/gwayremote/features/liturgia/LiturgiaPanel.kt",
        }
        self.assertEqual(classify_paths(sorted(changed)), "skip")
        self.assertEqual(classify_paths(sorted(changed | POLICY_PATHS)), "skip")
        for path in expected:
            self.assertEqual(classify_paths([path]), "skip")
        for path in ("gway_remote/api.py", "gway_remote/mobile_liturgia.py",
                     "gway_remote/mcp_http.py", "deploy.sh",
                     "android/app/src/main/AndroidManifest.xml", "android/app/build.gradle.kts",
                     "android/app/src/main/java/com/arthexis/gwayremote/ui/shell/Unknown.kt",
                     "android/app/src/main/java/com/arthexis/gwayremote/ui/shell/ModuleShell.kt/extra"):
            with self.subTest(path=path):
                self.assertEqual(classify_paths(sorted(changed | {path})), "deploy")
                self.assertEqual(classify_paths(sorted(changed | POLICY_PATHS | {path})), "deploy")
        for path in POLICY_PATHS:
            self.assertEqual(classify_paths(sorted(changed | {path})), "deploy")

    def test_agentops_status_is_exact_client_only(self):
        expected = {
            "android/app/src/main/java/com/arthexis/gwayremote/AgentNativeWait.kt",
            "android/app/src/main/java/com/arthexis/gwayremote/AgentSubmissionStatus.kt",
            "android/app/src/main/java/com/arthexis/gwayremote/features/operations/ModuleResultViews.kt",
            "android/app/src/test/java/com/arthexis/gwayremote/AgentNativeWaitTest.kt",
            "android/app/src/test/resources/native_wait_contract.json",
            "tests/core/test_operator_requests.py",
            "tests/core/test_operator_requests_http.py",
            "tests/mobile/test_operator_notifier_contract.py",
            "android/app/src/main/java/com/arthexis/gwayremote/features/requests/OperatorRequestNotifications.kt",
            "android/app/src/main/java/com/arthexis/gwayremote/features/requests/OperatorRequestModel.kt",
            "android/app/src/main/java/com/arthexis/gwayremote/features/requests/OperatorRequestsPanel.kt",
            "android/app/src/main/java/com/arthexis/gwayremote/features/requests/OperatorRequestTransport.kt",
            "android/app/src/test/java/com/arthexis/gwayremote/OperatorRequestsTest.kt",
        }
        self.assertEqual(deploy_impact.ANDROID_AGENTOPS_STATUS_PATHS, expected)
        self.assertEqual(classify_paths(sorted(expected | POLICY_PATHS)), "skip")
        for path in ("gway_remote/agent_ops_adapter.py", "android/app/src/main/AndroidManifest.xml",
                     "android/app/build.gradle.kts", "android/app/src/main/java/com/arthexis/gwayremote/Unknown.kt"):
            self.assertEqual(classify_paths(sorted(expected | POLICY_PATHS | {path})), "deploy")

    def test_owner_only_https_cutover_tooling_is_not_a_push_deploy(self):
        paths = {
            "scripts/agentops-status-https-cutover.py",
            ".github/workflows/agentops-status-https-cutover.yml",
            "tests/deployment/test_agentops_status_https_cutover.py",
        }
        from gway_remote.deploy_impact import classify_paths
        self.assertEqual(classify_paths(sorted(paths)), "skip")
        self.assertEqual(classify_paths(sorted(paths | {"gway_remote/agentops_status_channel.py"})), "deploy")

    def test_odoo_owner_stage_is_manual_and_does_not_deploy_gway_runtime(self):
        reviewed = deploy_impact.WATCHTOWER_ODOO_STAGE_PATHS | POLICY_PATHS
        self.assertEqual(classify_paths(sorted(reviewed)), "skip")
        self.assertEqual(classify_paths(sorted(reviewed | {"gway_remote/watchtower_odoo_local.py"})), "deploy")

    def test_explicit_odoo_optin_tooling_is_never_a_push_activation(self):
        path = ".github/workflows/watchtower-odoo-local-optin.yml"
        self.assertIn(path, deploy_impact.WATCHTOWER_ODOO_STAGE_PATHS)
        self.assertEqual(classify_paths(sorted({path} | POLICY_PATHS)), "skip")

    def test_policy_changes_require_paired_tests_and_no_runtime_paths(self):
        for path in POLICY_PATHS:
            self.assertEqual(classify_paths([path]), "deploy")
        self.assertEqual(classify_paths(sorted(POLICY_PATHS)), "skip")
        self.assertEqual(classify_paths(sorted(POLICY_PATHS | ANDROID_DELIVERY_PATHS)), "skip")
        self.assertEqual(classify_paths([*POLICY_PATHS, "deploy.sh"]), "deploy")
        self.assertFalse(SAFE_PATHS & POLICY_PATHS)

    def test_odoocommerce_navigation_cache_is_client_only(self):
        paths = deploy_impact.ANDROID_ODOO_NAVIGATION_PATHS
        self.assertEqual(classify_paths(sorted(paths | POLICY_PATHS)), "skip")
        for runtime in ("gway_remote/mobile_odoo_opportunities.py",
                        "gway_remote/mobile_odoo_quotations.py", "gway_remote/api.py"):
            self.assertEqual(classify_paths(sorted(paths | POLICY_PATHS | {runtime})), "deploy")

    def test_missing_or_malformed_evidence_fails_closed(self):
        for paths in ([], (), ["", "docs/development-evidence-v1.md"],
                      ["/docs/development-evidence-v1.md"], ["bad\x00name"]):
            with self.subTest(paths=paths), self.assertRaises(ValueError):
                classify_paths(paths)
        for before, after in (("0" * 40, "a" * 40),
                              ("a" * 40, "a" * 40),
                              ("main", "b" * 40)):
            with self.assertRaises(ValueError):
                classify_push(before, after)

    def test_full_git_range_rename_and_operational_change(self):
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            def git(*args):
                return subprocess.run(["git", "-C", d, *args], capture_output=True,
                                      check=True, text=True).stdout.strip()
            def put(name, content):
                p = root / name
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(content)
            git("init", "-q")
            git("config", "user.email", "test@example.invalid")
            git("config", "user.name", "Hermetic test")
            put("README.md", "baseline")
            git("add", ".")
            git("commit", "-qm", "base")
            base = git("rev-parse", "HEAD")
            put("docs/development-evidence-v1.md", "v1")
            git("add", ".")
            git("commit", "-qm", "offline")
            offline = git("rev-parse", "HEAD")
            def runner(argv, **kwargs):
                return subprocess.run(["git", "-C", d, *argv[1:]], **kwargs)
            self.assertEqual(classify_push(base, offline, runner=runner), "skip")
            put("deploy.sh", "changed")
            git("add", ".")
            git("commit", "-qm", "runtime")
            runtime = git("rev-parse", "HEAD")
            self.assertEqual(classify_push(base, runtime, runner=runner), "deploy")
            with self.assertRaises(subprocess.CalledProcessError):
                classify_push(runtime, base, runner=runner)
            git("mv", "docs/development-evidence-v1.md", "docs/renamed.md")
            git("commit", "-qm", "rename")
            renamed = git("rev-parse", "HEAD")
            self.assertEqual(classify_push(runtime, renamed, runner=runner), "deploy")

    def test_exact_hold_removal_only_does_not_deploy(self):
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            def runner(argv, **kwargs):
                return subprocess.run(["git","-C",d,*argv[1:]], **kwargs)
            def git(*args):
                return runner(["git",*args],capture_output=True,check=True).stdout.decode().strip()
            git("init","-q")
            git("config","user.email","test@example.invalid")
            git("config","user.name","Hermetic test")
            path=root/".github/workflows/android.yml"
            path.parent.mkdir(parents=True)
            marker="# ANDROID_PUBLICATION_HOLD_718: preserve the staged CRM rollout.\n"
            old="name: Android APK\n"+marker+"# LEGACY_ANDROID_PUBLISHER_RETIRED\n"
            path.write_text(old)
            git("add",".");git("commit","-qm","base")
            before=git("rev-parse","HEAD")
            path.write_text(old.replace(marker,""))
            git("commit","-qam","hold removal")
            after=git("rev-parse","HEAD")
            self.assertEqual(classify_push(before,after,runner=runner),"skip")
            (root/"gway_remote").mkdir()
            (root/"gway_remote/api.py").write_text("runtime")
            git("add",".");git("commit","-qm","mixed")
            self.assertEqual(classify_push(before,git("rev-parse","HEAD"),runner=runner),"deploy")
            path.write_text(old.replace(marker,"")+"# other edit\n")
            git("commit","-qam","other")
            self.assertEqual(classify_push(before,git("rev-parse","HEAD"),runner=runner),"deploy")

    def test_observer_node_only_requires_exact_transition_and_complete_push(self):
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            def runner(argv, **kwargs):
                return subprocess.run(["git", "-C", d, *argv[1:]], **kwargs)
            def git(*args):
                return runner(["git", *args], capture_output=True, check=True).stdout.strip()
            def commit(message):
                git("add", ".")
                git("commit", "-qm", message)
                return git("rev-parse", "HEAD").decode()
            paths = deploy_impact._OBSERVER_CLI_PUSH_PATHS
            cli = deploy_impact._OBSERVER_CLI_PATH
            git("init", "-q")
            git("config", "user.email", "test@example.invalid")
            git("config", "user.name", "Hermetic test")
            for name in paths:
                p = root / name
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text("baseline")
            before = commit("baseline")
            for name in paths:
                (root / name).write_text("reviewed")
            after = commit("node-only review")
            old, new = (git("rev-parse", rev + ":" + cli) for rev in (before, after))
            self.assertEqual(classify_push(before, after, runner=runner), "deploy")
            with patch.object(deploy_impact, "_OBSERVER_CLI_TRANSITION", (old, new)):
                self.assertEqual(classify_push(before, after, runner=runner), "node-only")
                (root / "deploy.sh").write_text("mixed change")
                mixed = commit("mixed push")
                self.assertEqual(classify_push(before, mixed, runner=runner), "deploy")
                git("reset", "--hard", after)
                git("update-index", "--chmod=+x", cli)
                git("commit", "-qm", "mode changed")
                mode = git("rev-parse", "HEAD").decode()
                self.assertEqual(classify_push(before, mode, runner=runner), "deploy")
                git("reset", "--hard", after)
                (root / cli).write_text("future code")
                changed = commit("different code")
                self.assertEqual(classify_push(before, changed, runner=runner), "deploy")
                self.assertEqual(classify_push(after, changed, runner=runner), "deploy")

    def test_admission_runs_before_any_self_hosted_job(self):
        workflow = (ROOT / ".github/workflows/deploy-backend.yml").read_text()
        self.assertIn("runs-on: ubuntu-latest", workflow)
        self.assertIn("fetch-depth: 0", workflow)
        self.assertIn("python3 scripts/authorize-backend-release.py", workflow)
        self.assertIn("needs: admission", workflow)
        self.assertIn("WATCHTOWER_DEPLOY: ", workflow)
        self.assertEqual(workflow.count("needs.admission.outputs.deploy == 'true'"), 1)
        admission, execution = workflow.split("\n  watchtower-baseline:\n", 1)
        self.assertNotIn("self-hosted", admission)
        self.assertIn("needs.admission.outputs.deploy == 'true'", execution)
        self.assertIn("needs.admission.outputs.watchtower_deploy", execution)
        self.assertIn("needs: admission", execution)
        self.assertIn("needs: [admission, plan]", execution)
        self.assertIn("needs: [admission, watchtower-baseline]", execution)
        self.assertIn("needs.admission.result == 'success'", execution)
        self.assertNotIn("github.event.before", workflow)
        self.assertIn("github.sha", workflow)
        # The guard must not classify changes to itself as safe.
        self.assertNotIn(".github/workflows/deploy-backend.yml", SAFE_PATHS)


if __name__ == "__main__":
    unittest.main()


class AndroidRcHealthImpactTests(unittest.TestCase):
    def test_exact_workflow_only_paths_do_not_deploy(self):
        paths = ["gway_remote/android_rc_health.py", "tests/infrastructure/test_android_rc_health.py",
                 "gway_remote/android_release_candidate.py"]
        self.assertEqual(classify_paths(paths), "skip")
        self.assertEqual(classify_paths(paths+["gway_remote/mcp_android.py"]), "deploy")

    def test_exact_acceptance_and_promotion_helpers_are_delivery_only(self):
        paths = [".github/workflows/android-release-candidate-accept.yml",
                 ".github/workflows/android-release-candidate-promote.yml",
                 "gway_remote/android_rc_acceptance.py","gway_remote/android_rc_promotion.py",
                 "tests/infrastructure/test_android_rc_acceptance.py",
                 "tests/infrastructure/test_android_rc_promotion.py"]
        self.assertEqual(classify_paths(paths),"skip")
        self.assertEqual(classify_paths(paths+["gway_remote/mcp_android.py"]),"deploy")
        self.assertEqual(classify_paths(paths+[".github/workflows/android.yml"]),"deploy")

class AeonDeliveryImpactTests(unittest.TestCase):
    def test_aeon_delivery_only_does_not_restart_backend(self):
        self.assertEqual(classify_paths(sorted(AEON_DELIVERY_PATHS)), "skip")
        self.assertEqual(classify_paths(sorted(AEON_DELIVERY_PATHS | POLICY_PATHS)), "skip")
        self.assertEqual(classify_paths([*AEON_DELIVERY_PATHS, "gway_remote/mcp_http.py"]), "deploy")

class CoordinatorImpactTests(unittest.TestCase):
    def test_coordinator_is_delivery_only(self):
        paths=["gway_remote/android_rc_coordinator.py","tests/infrastructure/test_android_rc_coordinator.py"]
        self.assertEqual(classify_paths(paths),"skip")
        self.assertEqual(classify_paths(paths+["gway_remote/mobile_http.py"]),"deploy")


class AndroidFeedPickerImpactTests(unittest.TestCase):
    def test_app_only_changes_do_not_admit_backend_but_runtime_change_does(self):
        from gway_remote.deploy_impact import ANDROID_FEED_PICKER_PATHS, POLICY_PATHS
        changed = sorted(ANDROID_FEED_PICKER_PATHS | POLICY_PATHS)
        self.assertEqual(len(ANDROID_FEED_PICKER_PATHS), 6)
        self.assertEqual(classify_paths(changed), "skip")
        self.assertEqual(classify_paths(changed + ["gway_remote/mobile_api.py"]), "deploy")
        self.assertEqual(classify_paths(changed + ["android/app/src/main/AndroidManifest.xml"]), "deploy")


class AndroidFleetDestinationImpactTests(unittest.TestCase):
    def test_fleet_ui_scope_does_not_admit_runtime_deployment(self):
        from gway_remote.deploy_impact import ANDROID_FLEET_DESTINATION_PATHS, POLICY_PATHS
        mobile_layout_test = "tests/mobile/test_android_panel_host_structure.py"
        self.assertIn(mobile_layout_test, ANDROID_FLEET_DESTINATION_PATHS)
        self.assertEqual(classify_paths([mobile_layout_test]), "skip")
        self.assertEqual(classify_paths(["tests/mobile/test_unreviewed_panel.py"]), "deploy")
        changed = sorted(ANDROID_FLEET_DESTINATION_PATHS | POLICY_PATHS)
        self.assertEqual(classify_paths(changed), "skip")
        for runtime in ("gway_remote/deployment_policy.py", "gway_remote/mobile_deploy_dispatch.py"):
            self.assertEqual(classify_paths(changed + [runtime]), "deploy")



class AssignmentNodeOnlyImpactTests(unittest.TestCase):
    def test_scope_is_pinned_to_both_runtime_blobs_and_all_paths(self):
        self.assert_pinned_transition(deploy_impact._ASSIGNMENTS_NODE_PUSH_PATHS,
                                      deploy_impact._ASSIGNMENTS_NODE_TRANSITION)

    def test_lab_review_status_changes_only_001(self):
        self.assert_pinned_transition(deploy_impact._LAB_REVIEW_PATHS,
                                      deploy_impact._LAB_REVIEW_TRANSITION)

    def test_physical_harness_does_not_roll_out_runtime(self):
        self.assert_pinned_transition(deploy_impact._ASSIGNMENT_HARNESS_PATHS,
                                      deploy_impact._ASSIGNMENT_HARNESS_TRANSITION,
                                      expected="skip")

    def assert_pinned_transition(self, paths, transition, expected="node-only"):
        from types import SimpleNamespace
        before, after = "1"*40, "2"*40
        paths = sorted(paths)
        blobs = {path: {before: old, after: new} for path, old, new in transition}

        def classify(changed, runtime):
            def run(command, **kwargs):
                op = command[1]
                if op == "diff":
                    value = b"\0".join(p.encode() for p in changed) + b"\0"
                elif op == "ls-tree":
                    ref, path = command[2], command[-1]
                    value = b"100644 blob " + runtime[path][ref] + b"\t" + path.encode() + b"\n"
                else:
                    assert op in ("cat-file", "merge-base"), command
                    value = b""
                return SimpleNamespace(stdout=value)
            return classify_push(before, after, runner=run)

        self.assertEqual(classify(paths, blobs), expected)
        self.assertEqual(classify(paths + ["gway_remote/mcp_bridge_gateway_dispatch.py"], blobs), "deploy")
        self.assertEqual(classify(paths[1:], blobs), "deploy")
        for path in blobs:
            with self.subTest(path=path):
                drift = blobs | {path: blobs[path] | {after: b"f"*40}}
                self.assertEqual(classify(paths, drift), "deploy")


class OdooReadNodeOnlyTests(unittest.TestCase):
    def check_exact_push(self, prefix):
        paths = getattr(deploy_impact, prefix + "_PATHS")
        path, old, new = getattr(deploy_impact, prefix + "_BLOB")
        before, after = "1" * 40, "2" * 40

        def classify(changed, *, old_blob=old, new_blob=new, mode=b"100644"):
            def runner(argv, **kwargs):
                if argv[1] == "diff":
                    data = b"".join(p.encode() + b"\x00" for p in sorted(changed))
                elif argv[1] == "ls-tree":
                    data = (mode + b" blob " + (old_blob if argv[2] == before else new_blob)
                            + b"\t" + path.encode() + b"\n")
                else:
                    data = b""
                return subprocess.CompletedProcess(argv, 0, stdout=data)
            return classify_push(before, after, runner=runner)

        self.assertEqual(classify(paths), "node-only")
        self.assertEqual(classify(paths | {"gway_remote/api.py"}), "deploy")
        self.assertEqual(classify(paths - {next(p for p in paths if p.startswith("tests/mobile/"))}), "deploy")
        self.assertEqual(classify(paths, old_blob=b"3" * 40), "deploy")
        self.assertEqual(classify(paths, new_blob=b"4" * 40), "deploy")
        self.assertEqual(classify(paths, mode=b"100755"), "deploy")

    def test_opportunities_exact_push_on_001(self):
        self.check_exact_push("_OPPORTUNITIES_NODE")

    def test_odoocopy_navigation_exact_push_on_001(self):
        self.check_exact_push("_ODOO_COPY_NAV_NODE")

    def test_quotations_exact_push_on_001(self):
        self.check_exact_push("_QUOTATIONS_NODE")
