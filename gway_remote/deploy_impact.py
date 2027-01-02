"""Conservative push impact gate for GWay Remote's existing auto-deploy.

Only exact, reviewed, non-runtime evidence and Android delivery tooling are safe.
Everything else requires the existing gway-001 and Watchtower deployment path.
The exact reviewed observer CLI addition is node-only. Unverifiable history
raises and blocks both jobs rather than silently skipping.
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess

_SHA = re.compile(r"[0-9a-f]{40}\Z")
EVIDENCE_PATHS = frozenset({
    "scripts/reconcile-backend-runs.py",
    "tests/deployment/test_backend_reconciliation.py",
    "tests/deployment/test_prepared_recovery_1031.py",
    "scripts/test-watchtower-supervisor-systemd.sh",
    "docs/operations/backend-deployment.md",
    "docs/development-evidence-v1.md",
    "tests/deployment/test_development_evidence.py",
    "gway_remote/development_evidence.py",
})
# These are trusted workflow entrypoints/helpers/tests, not the running
# Mobile API, MCP provider, Watchtower, deploy scripts or configuration.
ANDROID_DELIVERY_PATHS = frozenset({
    ".github/workflows/android-canary-certificate.yml",
    ".github/workflows/android-canary-install.yml",
    ".github/workflows/android-canary.yml",
    ".github/workflows/android-release-candidate-sign.yml",
    ".github/workflows/android-release-candidate-install.yml",
    ".github/workflows/android-release-candidate-accept.yml",
    ".github/workflows/android-release-candidate-promote.yml",
    ".github/workflows/android-release-candidate.yml",
    "docs/android-single-release-candidate.md",
    # #1157 changed only this checklist and two release-channel tests.
    "docs/android-bridge-acceptance.md",
    "tests/infrastructure/test_android_rc_external.py",
    "tests/infrastructure/test_android_rc_external_promotion.py",
    "gway_remote/android_canary_certificate.py",
    "gway_remote/android_release_candidate.py",
    "gway_remote/android_rc_health.py",
    "gway_remote/android_rc_acceptance.py",
    "gway_remote/android_rc_promotion.py",
    "gway_remote/android_rc_coordinator.py",
    "gway_remote/android_rc_metrics.py",
    "gway_remote/android_rc_contracts.py",
    "gway_remote/android_rc_compatibility.py",
    "tests/infrastructure/test_android_rc_metrics.py",
    ".github/workflows/android-release-candidate-coordinate.yml",
    ".github/workflows/android-release-candidate-coordinate-split.yml",
    "gway_remote/android_rc_split.py",
    "tests/infrastructure/test_android_rc_split.py",
    "tests/infrastructure/test_android_rc_coordinator.py",
    "tests/infrastructure/test_android_rc_promotion.py",
    "tests/infrastructure/test_android_rc_acceptance.py",
    "gway_remote/android_release_gate.py",
    "tests/infrastructure/test_android_canary_certificate.py",
    "tests/infrastructure/test_android_canary_install_workflow.py",
    "tests/infrastructure/test_android_canary_workflow.py",
    "tests/infrastructure/test_android_release_candidate.py",
    "tests/infrastructure/test_android_rc_health.py",
    "tests/mobile/test_android_release_gate.py",
})
AEON_DELIVERY_PATHS = frozenset({
    ".github/workflows/aeon-score-deploy.yml",
    "scripts/deploy-aeon-score.py",
    "tests/deployment/test_aeon_score_deploy.py",
})
# Dedicated owner-dispatched inactive timer runtime recipe; no backend
# runtime, inventory, broker or automatic application activation changes.
GWAY_BOX_TIMER_DELIVERY_PATHS = frozenset({
    ".github/workflows/gway-box-timer-deploy.yml",
    "scripts/deploy-gway-box-timer.py",
    "tests/deployment/test_gway_box_timer_deploy.py",
    "docs/operations/gway-box-timer-deploy.md",
})
# Reviewed client-only Liturgia Kotlin sources and tests (#795/#802).
# Do not use an Android directory prefix: manifests, build configuration and
# unreviewed files retain the conservative deploy decision.
ANDROID_LITURGIA_PATHS = frozenset({
    "android/app/src/androidTest/java/com/arthexis/gwayremote/AndroidRcLiturgiaContractTest.kt",
    "android/app/src/main/java/com/arthexis/gwayremote/features/liturgia/AuthenticatedLiturgiaSource.kt",
    "android/app/src/main/java/com/arthexis/gwayremote/features/liturgia/DhhLinks.kt",
    "android/app/src/main/java/com/arthexis/gwayremote/features/liturgia/LiturgiaModels.kt",
    "android/app/src/main/java/com/arthexis/gwayremote/features/liturgia/LiturgiaPanel.kt",
    "android/app/src/test/java/com/arthexis/gwayremote/features/liturgia/DhhLinksTest.kt",
})
# Reviewed residual Android UI sources and tests (#673/#803).
ANDROID_RESIDUAL_UX_PATHS = frozenset({
    "android/app/src/androidTest/java/com/arthexis/gwayremote/ModuleNavigationComposeTest.kt",
    "android/app/src/main/java/com/arthexis/gwayremote/CompanionUpdateCheck.kt",
    "android/app/src/main/java/com/arthexis/gwayremote/ui/shell/ModuleShell.kt",
    "android/app/src/test/java/com/arthexis/gwayremote/CompanionUpdateCheckTest.kt",
})
# P4.2 read-only client presentation; no runtime/backend change.
ANDROID_AGENTOPS_STATUS_PATHS = frozenset({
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
})
# Exact app-only Activity Feed and deployment picker paths (PR #884).
ANDROID_FEED_PICKER_PATHS = frozenset({
    "android/app/src/main/java/com/arthexis/gwayremote/features/feed/ActivityFeedPanel.kt",
    "android/app/src/main/java/com/arthexis/gwayremote/features/deployments/DeploymentsPanel.kt",
    "android/app/src/androidTest/java/com/arthexis/gwayremote/ActivityFeedComposeTest.kt",
    "android/app/src/androidTest/java/com/arthexis/gwayremote/DeploymentConfirmationTest.kt",
    "android/app/src/androidTest/java/com/arthexis/gwayremote/AndroidRcOpportunityContractTest.kt",
    "android/app/src/main/java/com/arthexis/gwayremote/features/odoo/OdooOpportunitiesPanel.kt",
})
# Reviewed Android-only Watchtower deployment destination presentation.
ANDROID_FLEET_DESTINATION_PATHS = frozenset({
    "android/app/src/main/java/com/arthexis/gwayremote/features/watchtower/WatchtowerDeploymentSection.kt",
    "android/app/src/main/java/com/arthexis/gwayremote/features/watchtower/WatchtowerFleet.kt",
    "android/app/src/test/java/com/arthexis/gwayremote/WatchtowerLinkTest.kt",
    "tests/mobile/test_android_panel_host_structure.py",
})
ANDROID_ODOO_NAVIGATION_PATHS = frozenset({
    "android/app/src/androidTest/java/com/arthexis/gwayremote/OdooQuotationRefreshTest.kt",
    "android/app/src/main/java/com/arthexis/gwayremote/ApiClient.kt",
    "android/app/src/main/java/com/arthexis/gwayremote/features/odoo/OdooOpportunitiesPanel.kt",
    "android/app/src/main/java/com/arthexis/gwayremote/features/odoo/OdooQuotationsPanel.kt",
    "android/app/src/main/java/com/arthexis/gwayremote/features/odoo/OdooScreenReadCache.kt",
    "android/app/src/main/java/com/arthexis/gwayremote/ui/shell/CompanionScreen.kt",
    "android/app/src/test/java/com/arthexis/gwayremote/OdooReadCacheTest.kt",
    "android/app/src/test/java/com/arthexis/gwayremote/OdooReadCancellationTest.kt",
})
WATCHTOWER_TIMING_OPERATOR_PATHS = frozenset({
    ".github/workflows/watchtower-routing-window.yml",
    "scripts/watchtower-routing-window.sh",
    "tests/deployment/test_watchtower_routing_window.py",
})
# Owner-dispatched activation only: a merge of these files cannot start the worker.
_AGENTOPS_HTTPS_CUTOVER_PATHS = frozenset({
    ".github/workflows/agentops-status-https-cutover.yml",
    "scripts/agentops-status-https-cutover.py",
    "tests/deployment/test_agentops_status_https_cutover.py",
    "tests/core/test_task_status_cutover.py",
})
WATCHTOWER_ODOO_STAGE_PATHS = frozenset({
    ".github/workflows/watchtower-odoo-stage.yml",
    "scripts/watchtower-odoo-stage.py",
    "tests/deployment/test_watchtower_odoo_stage.py",
    "docs/operations/watchtower-local-odoo.md",
    ".github/workflows/watchtower-odoo-local-optin.yml",
    "scripts/watchtower-odoo-local-optin.py",
    "tests/deployment/test_watchtower_odoo_local_optin.py",
})
ARTHEXIS_ABB_DELIVERY_PATHS = frozenset({
    ".github/workflows/arthexis-abb-auto.yml",
    "scripts/arthexis-main-admission.py",
    "scripts/reconcile-arthexis-main.sh",
    "scripts/stage-abb-deployments.py",
    "tests/deployment/test_arthexis_main_admission.py",
    "docs/operations/arthexis-abb-auto.md",
    "deploy/abb/arthexis-ingress.py",
    "deploy/abb/arthexis.com.conf",
    "docs/operations/arthexis-ingress.md",
    "tests/deployment/test_arthexis_ingress.py",
    "deploy/abb/arthexis.yml",
    "deploy/abb/arthexis-activate.py",
    "deploy/abb/arthexis-acquire.sh",
    "deploy/abb/arthexis-drive.yml",
    "deploy/abb/arthexis-drive.socket",
    "deploy/abb/arthexis-drive@.service",
    "tests/deployment/test_abb_deployment_recipes.py",
})
# Owner-dispatched ABB Reports delivery; no backend or receiver runtime changes.
REPORTS_ABB_DELIVERY_PATHS = frozenset({
    ".github/workflows/ocpp-abb-deploy.yml",
    "scripts/reconcile-reports-main.sh",
    "scripts/abb-reports-request.py",
    "tests/deployment/test_abb_reports_reconcile.py",
    "docs/abb-scoped-deployment.md",
})
# Explicit runner diagnostics maintenance, never activated by backend install.
RUNNER_DIAGNOSTICS_PATHS = frozenset({
    ".github/workflows/runner-diagnostics.yml",
    "ansible/playbooks/gway001-runner-diagnostics.yml",
    "deploy/runner-diagnostics/home-arthe-actions\\x2drunner-_diag.mount",
    "deploy/runner-diagnostics/gway-runner-diagnostics.service",
    "deploy/runner-diagnostics/90-gway-ram-diagnostics.conf",
    "scripts/runner-diag-guard.py",
    "scripts/runner-diag-maintenance.sh",
    "tests/deployment/test_runner_diag_guard.py",
    "tests/deployment/runner_diag_tmpfs_acceptance.py",
    "docs/operations/runner-diagnostics-ram.md",
})
# Standalone mail process is installed separately, not by the backend deploy.
GWAY_MAIL_DELIVERY_PATHS = frozenset({
    "gway_remote/mail_daemon.py",
    "gway_remote/mail_http.py",
    "gway_remote/mail_service.py",
    "gway_remote/mail_smtp.py",
    "deploy/mail/gway-mail.service",
    "deploy/mail/gway-mail-abb-tunnel.service",
    "deploy/mail/install.sh",
    "docs/operations/gway-mail.md",
    "tests/infrastructure/test_mail_http.py",
    "tests/infrastructure/test_mail_service.py",
})
# Standalone Box recovery inputs (#1178, #1180). No online installer,
# service registration or implicit activation belongs in this set.
BOX_OFFLINE_RECOVERY_PATHS = frozenset({
    "recovery/README.md",
    "recovery/group-artifact-recovery.py",
    "recovery/group-remote-continuation.py",
    "recovery/group-mail-replay.py",
    "recovery/mail-replay.md",
    "tests/test_recovery_mail.py",
    "tests/test_recovery_owner_profiles.py",
})
# Kotlin UI and instrumentation mirrored for signing (#1182, #1184).
# Android release status also consumes Python helpers, which stay out.
ANDROID_SIGNING_MIRROR_PATHS = frozenset({
    "android/app/src/androidTest/java/com/arthexis/gwayremote/ComposePanelsTest.kt",
    "android/app/src/main/java/com/arthexis/gwayremote/features/liturgia/FixedCalendarView.kt",
    "android/app/src/main/java/com/arthexis/gwayremote/features/operations/OperationModulePage.kt",
})
SAFE_PATHS = (RUNNER_DIAGNOSTICS_PATHS | GWAY_BOX_TIMER_DELIVERY_PATHS | GWAY_MAIL_DELIVERY_PATHS | ARTHEXIS_ABB_DELIVERY_PATHS | REPORTS_ABB_DELIVERY_PATHS | WATCHTOWER_ODOO_STAGE_PATHS | _AGENTOPS_HTTPS_CUTOVER_PATHS | WATCHTOWER_TIMING_OPERATOR_PATHS | ANDROID_FLEET_DESTINATION_PATHS | ANDROID_FEED_PICKER_PATHS | ANDROID_AGENTOPS_STATUS_PATHS | EVIDENCE_PATHS | ANDROID_DELIVERY_PATHS | AEON_DELIVERY_PATHS
              | BOX_OFFLINE_RECOVERY_PATHS | ANDROID_SIGNING_MIRROR_PATHS
              | ANDROID_LITURGIA_PATHS | ANDROID_RESIDUAL_UX_PATHS | ANDROID_ODOO_NAVIGATION_PATHS)
# The classifier runs from the reviewed checkout in the hosted admission job.
# Updating its policy requires accompanying regression tests. It is not a
# runtime backend change. A policy-only change without tests remains deploy.
POLICY_PATHS = frozenset({
    "gway_remote/deploy_impact.py",
    "tests/deployment/test_deploy_impact.py",
})


# #859 is an operator CLI change local to gway-001. This is a single
# reviewed transition, not an exemption for future edits to security.py,
# deployment policy, or the workflow. Mixed pushes retain normal deployment.
_OBSERVER_CLI_PATH = "gway_remote/cli/security.py"
_OBSERVER_CLI_TRANSITION = (
    b"a2750c30410e00fdfb16eb4358941b7307a60196",
    b"d03d3d691352a1ff4a4108fbb369a1e7ac611946",
)
_OBSERVER_CLI_PUSH_PATHS = POLICY_PATHS | {
    ".github/workflows/deploy-backend.yml",
    _OBSERVER_CLI_PATH,
    "docs/operations/mcp-health.md",
    "tests/core/cli_deploy_a2_golden.json",
    "tests/core/cli_local_a4_golden.json",
    "tests/core/cli_operations_a1_golden.json",
    "tests/core/cli_registry_a5_golden.json",
    "tests/core/cli_security_a3_golden.json",
    "tests/core/test_cli_security_a3.py",
    "tests/deployment/test_watchtower_auto_deploy.py",
}


# The exact Assignments read API transition is local to 001. Watchtower only
# forwards these mobile requests; it does not run this API. Both runtime blobs
# and the complete push path set are pinned: future edits use normal admission.
_ASSIGNMENTS_NODE_PUSH_PATHS = frozenset({
    "android/app/src/androidTest/java/com/arthexis/gwayremote/AgentAssignmentRefreshTest.kt",
    "android/app/src/androidTest/java/com/arthexis/gwayremote/DeploymentConfirmationTest.kt",
    "android/app/src/main/java/com/arthexis/gwayremote/AgentAssignmentsData.kt",
    "android/app/src/main/java/com/arthexis/gwayremote/AgentOpsViewModel.kt",
    "android/app/src/main/java/com/arthexis/gwayremote/OperationViewModel.kt",
    "android/app/src/main/java/com/arthexis/gwayremote/features/deployments/DeploymentsPanel.kt",
    "android/app/src/main/java/com/arthexis/gwayremote/features/operations/AgentNodeHealth.kt",
    "android/app/src/main/java/com/arthexis/gwayremote/features/operations/AgentNodeHealthSection.kt",
    "android/app/src/main/java/com/arthexis/gwayremote/features/operations/ModuleOperationViewModel.kt",
    "android/app/src/main/java/com/arthexis/gwayremote/features/operations/ModuleResultViews.kt",
    "android/app/src/main/java/com/arthexis/gwayremote/features/operations/OperationModulePage.kt",
    "android/app/src/main/java/com/arthexis/gwayremote/features/watchtower/WatchtowerDeploymentSection.kt",
    "android/app/src/main/java/com/arthexis/gwayremote/features/watchtower/WatchtowerFleet.kt",
    "android/app/src/main/java/com/arthexis/gwayremote/panels/AgentAssignmentsSection.kt",
    "android/app/src/main/java/com/arthexis/gwayremote/ui/shell/CompanionScreen.kt",
    "android/app/src/test/java/com/arthexis/gwayremote/AgentAssignmentsDataTest.kt",
    "android/app/src/test/java/com/arthexis/gwayremote/AgentOpsRequestsTest.kt",
    "android/app/src/test/java/com/arthexis/gwayremote/WatchtowerLinkTest.kt",
    "android/app/src/test/java/com/arthexis/gwayremote/features/operations/AgentNodeHealthTest.kt",
    "gway_remote/agent_ops_adapter.py",
    "gway_remote/android_rc_acceptance.py",
    "gway_remote/api.py",
    "gway_remote/deploy_impact.py",
    "gway_remote/mobile.py",
    "tests/deployment/test_deploy_impact.py",
    "tests/infrastructure/test_android_rc_acceptance.py",
    "tests/mobile/test_agent_assignments_paging.py",
    "tests/mobile/test_android_panel_host_structure.py",
    "tests/mobile/test_mobile_command_contract.py",
})
_ASSIGNMENTS_NODE_TRANSITION = (
    ("gway_remote/agent_ops_adapter.py", b"12193e7746855bfd5b5f38c1b9955e8f30365fc6", b"4391e7836f23584cfe6d7a9a49568964172b3f87"),
    ("gway_remote/api.py", b"94e7dc85d78f6fac10f64f9811eb0e0ed70cb79e", b"a93127da2ba71286c9533588ba8b7f50f40bc92a"),
    ("gway_remote/mobile.py", b"14e59f6d93f7d8e0ad0935e8200f82133ee9937f", b"2feb9f7e225d555ee8854e591a40b35656055aee"),
)

# The exact tested-APK change updates release status on gway-001 only.
# Preserve the ordinary deployment decision for any unreviewed runtime change.
_LAB_REVIEW_TRANSITION = (
    ("gway_remote/android_rc_acceptance.py", b"cf5ebddc10e1bc2fdbb89fb624700a826a271a3b", b"aab8629d7c83e68ae7a63151779cbfd5b90a0abd"),
    ("gway_remote/android_rc_coordinator.py", b"63d82b973d49ad5df524fd7b49fe259b1d1a03c8", b"6919b8aa0a8120f7f5ec9a90fdc12d124fbce35b"),
    ("gway_remote/android_rc_promotion.py", b"400b351f15e96b0c86e2e343843413c7dad5ce08", b"f267ad5eec8b3d89bbce409c63af2ba7252c5c47"),
    ("gway_remote/android_release_candidate.py", b"1c59ceba09281f156ad38750ca51a056c2d21a0d", b"7cb8f018379c1ecaf92df2e7cb9a6e2a70496769"),
    ("gway_remote/android_release_status.py", b"fb6e9f772fcf06ddf4d9164e01a7c82a6590e7dd", b"c6cc8467f408ee3cb78014c08c31c347bcab4d88"),
)
_LAB_REVIEW_PATHS = POLICY_PATHS | frozenset(path for path, _, _ in _LAB_REVIEW_TRANSITION) | {
    ".github/workflows/android-release-candidate-promote.yml",
    "docs/android-single-release-candidate.md",
    "tests/infrastructure/test_android_rc_promotion.py",
}


# Anonymous app controls are opt-in only for the checked-out hardware
# runner; this exact transition leaves the installed MCP defaults unchanged.
_ASSIGNMENT_HARNESS_TRANSITION = (
    ("gway_remote/mcp_android.py", b"39ca3b699b8eeecb5b5c6438ad1532c3edeba454", b"9049252ffe6c360debdbd4e83cb65143844b9e6d"),
)
_ASSIGNMENT_HARNESS_PATHS = POLICY_PATHS | {
    "gway_remote/mcp_android.py",
    "gway_remote/android_rc_acceptance.py",
    "gway_remote/android_rc_health.py",
    "tests/infrastructure/test_android_rc_acceptance.py",
}


# Exact reviewed Mobile API push for opportunities; Watchtower is only its relay.
_OPPORTUNITIES_NODE_PATHS = POLICY_PATHS | frozenset({
    'android/app/src/androidTest/java/com/arthexis/gwayremote/AndroidRcOpportunityContractTest.kt',
    'android/app/src/androidTest/java/com/arthexis/gwayremote/OdooOpportunityCopyTest.kt',
    'android/app/src/main/java/com/arthexis/gwayremote/features/odoo/OdooOpportunitiesPanel.kt',
    'android/app/src/main/java/com/arthexis/gwayremote/features/odoo/OdooOpportunity.kt',
    'android/app/src/test/java/com/arthexis/gwayremote/OdooOpportunityTest.kt',
    'gway_remote/mobile_odoo_opportunities.py',
    'tests/mobile/test_mobile_odoo_opportunities.py',
})
_OPPORTUNITIES_NODE_BLOB = (
    'gway_remote/mobile_odoo_opportunities.py',
    b"b18d34097c7cdeb1d43dd8403417ec6118782956",
    b"11e26afbf09bc3ef8768d30235194eefb2f93ac0",
)

def _matches_odooread_transition(git, before, after, transition):
    path, old, new = transition
    actual = tuple(git("ls-tree", rev, "--", path).stdout for rev in (before, after))
    expected = tuple(b"100644 blob " + sha + b"\t" + path.encode() + b"\n"
                     for sha in (old, new))
    return actual == expected


# Exact reviewed Mobile API push for quotations; Watchtower is only its relay.
_QUOTATIONS_NODE_PATHS = POLICY_PATHS | frozenset({
    'gway_remote/mobile_odoo_quotations.py',
    'tests/mobile/test_mobile_odoo_quotations.py',
})
_QUOTATIONS_NODE_BLOB = (
    'gway_remote/mobile_odoo_quotations.py',
    b"ba9ed45923a57024934ad563509831de3206f302",
    b"f9a02c92b1081cff025e079e117fff2aa3ed2474",
)

# The reviewed Odoo follow-up changes only the Mobile API on gway-001.
# Pin the complete diff and exact runtime blobs; mixed pushes stay conservative.
_ODOO_COPY_NAV_NODE_PATHS = POLICY_PATHS | frozenset({
    "android/app/src/androidTest/java/com/arthexis/gwayremote/OdooOpportunityCopyTest.kt",
    "android/app/src/androidTest/java/com/arthexis/gwayremote/OdooQuotationRefreshTest.kt",
    "android/app/src/main/java/com/arthexis/gwayremote/ApiClient.kt",
    "android/app/src/main/java/com/arthexis/gwayremote/features/odoo/OdooOpportunitiesPanel.kt",
    "android/app/src/main/java/com/arthexis/gwayremote/features/odoo/OdooOpportunity.kt",
    "android/app/src/main/java/com/arthexis/gwayremote/features/odoo/OdooQuotationsPanel.kt",
    "android/app/src/main/java/com/arthexis/gwayremote/features/odoo/OdooScreenReadCache.kt",
    "android/app/src/main/java/com/arthexis/gwayremote/ui/shell/CompanionScreen.kt",
    "android/app/src/test/java/com/arthexis/gwayremote/OdooOpportunityTest.kt",
    "android/app/src/test/java/com/arthexis/gwayremote/OdooReadCacheTest.kt",
    "android/app/src/test/java/com/arthexis/gwayremote/OdooReadCancellationTest.kt",
    "gway_remote/mobile_odoo_opportunities.py",
    "tests/mobile/test_mobile_odoo_opportunities.py",
})
_ODOO_COPY_NAV_NODE_BLOB = (
    "gway_remote/mobile_odoo_opportunities.py",
    b"11e26afbf09bc3ef8768d30235194eefb2f93ac0",
    b"37e4a3df9095f63fed0bde7f7b066049773cc75f",
)

# Exact reviewed transition: this watchdog and its install block run only on 001.
_RUNNER_WATCHDOG_BLOBS = {
    "ansible/roles/gway_remote/tasks/main.yml": b"234dbf2d187cb8b8ab3dab5ac6ad4a09607a5500",
    "deploy/systemd/gway-runner-watchdog.service": b"94a642d8fbb6fe650a4d89ab09b101bf7ea3dfe9",
    "deploy/systemd/gway-runner-watchdog.timer": b"1e00d110b65c4ed2a653e2170d565638a0992839",
    "gway_remote/runner_recovery.py": b"2ccc232fd45b1d461d8635288faa3460f45d3db2",
}
_RUNNER_WATCHDOG_PATHS = POLICY_PATHS | frozenset(_RUNNER_WATCHDOG_BLOBS) | {
    "docs/runner-recovery.md",
    "tests/core/test_runner_recovery.py",
}


def classify_paths(paths):
    """Skip only explicitly reviewed non-runtime paths, never a directory prefix."""
    if not isinstance(paths, (tuple, list)) or not paths:
        raise ValueError("missing changed-file evidence")
    if any(not isinstance(path, str) or not path or
           path.startswith("/") or "\x00" in path for path in paths):
        raise ValueError("invalid changed-file evidence")
    changed = frozenset(paths)
    if changed & POLICY_PATHS:
        return "skip" if POLICY_PATHS <= changed <= (SAFE_PATHS | POLICY_PATHS) else "deploy"
    return "skip" if changed <= SAFE_PATHS else "deploy"


def classify_push(before, after, *, runner=subprocess.run):
    """Compare full before/after commits; reject missing/rewritten histories.

    All git commands operate on the checked-out local repository. The full
    push range, not a paginated PR file list, is the unit of impact.
    """
    if not all(isinstance(s, str) and _SHA.fullmatch(s) and s != "0" * 40
               for s in (before, after)) or before == after:
        raise ValueError("invalid push revisions")
    def git(*args):
        return runner(["git", *args], capture_output=True, check=True)
    git("cat-file", "-e", before + "^{commit}")
    git("cat-file", "-e", after + "^{commit}")
    git("merge-base", "--is-ancestor", before, after)
    data = git("diff", "--no-ext-diff", "--no-renames", "--name-only",
               "-z", before, after, "--").stdout
    if not isinstance(data, bytes) or not data.endswith(b"\x00"):
        raise ValueError("empty or malformed push diff")
    try:
        paths = tuple(path.decode("utf-8") for path in data[:-1].split(b"\x00"))
    except UnicodeDecodeError as exc:
        raise ValueError("non-UTF8 diff path") from exc
    if frozenset(paths) == _RUNNER_WATCHDOG_PATHS and all(
            git("ls-tree", after, "--", path).stdout ==
            b"100644 blob " + sha + b"\t" + path.encode() + b"\n"
            for path, sha in _RUNNER_WATCHDOG_BLOBS.items()):
        return "node-only"
    if len(paths) == len(_OBSERVER_CLI_PUSH_PATHS) and set(paths) == _OBSERVER_CLI_PUSH_PATHS:
        entries = tuple(git("ls-tree", revision, "--", _OBSERVER_CLI_PATH).stdout
                        for revision in (before, after))
        expected = tuple(b"100644 blob " + sha + b"\t" + _OBSERVER_CLI_PATH.encode() + b"\n"
                         for sha in _OBSERVER_CLI_TRANSITION)
        if entries == expected:
            return "node-only"
    if frozenset(paths) == _ASSIGNMENTS_NODE_PUSH_PATHS:
        for path, old, new in _ASSIGNMENTS_NODE_TRANSITION:
            entries = tuple(git("ls-tree", revision, "--", path).stdout
                            for revision in (before, after))
            expected = tuple(b"100644 blob " + sha + b"\t" + path.encode() + b"\n"
                             for sha in (old, new))
            if entries != expected:
                break
        else:
            return "node-only"
    if frozenset(paths) == _LAB_REVIEW_PATHS:
        for path, old, new in _LAB_REVIEW_TRANSITION:
            entries = tuple(git("ls-tree", revision, "--", path).stdout
                            for revision in (before, after))
            expected = tuple(b"100644 blob " + sha + b"\t" + path.encode() + b"\n"
                             for sha in (old, new))
            if entries != expected:
                break
        else:
            return "node-only"
    if frozenset(paths) == _ASSIGNMENT_HARNESS_PATHS:
        for path, old, new in _ASSIGNMENT_HARNESS_TRANSITION:
            entries = tuple(git("ls-tree", revision, "--", path).stdout
                            for revision in (before, after))
            expected = tuple(b"100644 blob " + sha + b"\t" + path.encode() + b"\n"
                             for sha in (old, new))
            if entries != expected:
                break
        else:
            return "skip"
    if (frozenset(paths) == _OPPORTUNITIES_NODE_PATHS
            and _matches_odooread_transition(git, before, after, _OPPORTUNITIES_NODE_BLOB)):
        return "node-only"
    if (frozenset(paths) == _QUOTATIONS_NODE_PATHS
            and _matches_odooread_transition(git, before, after, _QUOTATIONS_NODE_BLOB)):
        return "node-only"
    if (frozenset(paths) == _ODOO_COPY_NAV_NODE_PATHS
            and _matches_odooread_transition(git, before, after, _ODOO_COPY_NAV_NODE_BLOB)):
        return "node-only"
    # The only safe change to the legacy APK workflow is removal of the
    # exact publication hold comment; other edits still require deployment.
    workflow = ".github/workflows/android.yml"
    if workflow in paths:
        old = git("show", before + ":" + workflow).stdout
        new = git("show", after + ":" + workflow).stdout
        marker = b"# ANDROID_PUBLICATION_HOLD_718: preserve the staged CRM rollout.\n"
        old_mode = git("ls-tree", before, "--", workflow).stdout.split(b" ", 1)[0]
        new_mode = git("ls-tree", after, "--", workflow).stdout.split(b" ", 1)[0]
        if (old_mode == new_mode == b"100644" and old.splitlines(keepends=True).count(marker) == 1
                and old.replace(marker, b"", 1) == new):
            remainder = [p for p in paths if p != workflow]
            return classify_paths(remainder) if remainder else "skip"
    return classify_paths(paths)


def main():
    # Exceptions intentionally fail admission; deploy jobs require successful
    # admission. Never convert errors into a silent skip.
    decision = classify_push(os.environ["PUSH_BEFORE"], os.environ["PUSH_SHA"])
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as f:
        f.write("deploy=" + ("true" if decision in ("deploy", "node-only") else "false") + "\n")
        f.write("watchtower_deploy=" + ("true" if decision == "deploy" else "false") + "\n")
    print("Deployment impact:", decision)


if __name__ == "__main__":
    main()
