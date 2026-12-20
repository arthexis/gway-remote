# Backend deployment order

The protected main push first classifies the complete revision range. The
dedicated Watchtower runner checks its own baseline before the gway-001 runner
classifies compatibility using its local baseline and the Watchtower job output.
GitHub Actions alone schedules the installations; the Python planner never runs
installers or opens SSH connections. Missing or unhealthy baseline evidence
selects sequential execution. The gway-001 runner installs its local backend.
The dedicated Watchtower runner (labels self-hosted, Linux, watchtower) runs
as the existing ubuntu operator and invokes the pinned installer locally.
The obsolete SSH installation fallback is retired; the independent read-only
SSH check in joint verification remains unchanged.
No new deployment credentials or sudo rules are required. Restrict runner
access to trusted workflows; a label alone is not an authorization boundary.
The existing verified installers still own their local locks and rollback.

For an orchestration-only change, if both live installations point to the
healthy pre-push revision, the two installs can overlap: the executable and
protocol sources are unchanged in either mixed-version order. Any runtime or
unknown path, missing baseline, or mismatch uses the previous order (001,
then Watchtower, even if 001 failed). A node-only push never contacts Watchtower.

Joint verification runs only after both installers succeed and still checks the
exact active 001 backend plus the authenticated public Feed. Separate Actions jobs expose local installation, Watchtower installation and
joint verification. Each job checks that the requested SHA is still main
before checkout. Retry failed jobs only while that SHA remains current;
inspect pending recovery journals before retrying a failed transaction.
The workflow-level concurrency group serializes main-push releases.
Keep production changes serial unless mixed-version compatibility is proven;
there is no operator override that bypasses this guard.

All operator paths validate the same effective-account deployment lock and
revalidate the original inode after supervisor handoff. Both the operator
wrapper and the main-push installer source the same
Watchtower MCP transaction function in the shell holding descriptor 9.
It prepares the supervisor under the ordinary lock, closes that descriptor
while systemd owns the transaction, then reacquires the lock. The remaining
Watchtower playbooks run only after the selected revision matches and the
journal is clear. Pending preparations require recovery before another
push can proceed. The push path no longer requests automatic supersession.

MCP staging imports its artifact helper without writing bytecode: the
supervisor's detached checkout belongs to the operator, while staging runs
as root. A failed supervised transaction reports only allowlisted phase
markers scoped to that attempt from the systemd journal, never raw Ansible
output or exception text. A last phase of `cleanup` means Ansible returned
successfully but checkout cleanup or the subsequent phase did not complete;
verify the current revision and recovery journal before retrying. The phase
markers are diagnostic, not a successful deployment receipt.

## Deployment authority and retries

GitHub Actions is the exclusive production deployment authority. Manual deployments
are not supported. The workflow concurrency group serializes automatic releases;
existing installer locks and recovery journals remain authoritative. Admission is
rechecked immediately before installation. Retry failed jobs only for current main;
reuse existing verified controller receipts and idempotent Watchtower convergence.
An active MCP revision alone does not prove that all follow-on playbooks completed.
Joint acceptance independently checks both target revisions and service health.

The hosted execution summary runs after all deployment jobs, including failed or
skipped jobs. It reports the target SHA, selected mode, baseline evidence and
individual job outcomes without accessing either production host. A baseline
not evaluated by the planner is reported as not-checked.

## Operator entrypoint

`deploy.sh` delegates argument validation, Ansible version checks, ordinary
profile selection, installed-byte and CLI/worker verification, and atomic hint
publication to `gway_remote/deploy_entrypoint.py`. It retains the existing
shell-owned descriptor 9, mode dispatch, Ansible orchestration and supervised
Watchtower handoff. Preview and stage-only modes cannot enter the ordinary
Watchtower path. The worker import is isolated from the checkout and depends
on an explicit protected executor identity. The local deployed-commit hint
is not a protected controller receipt or a guarantee of authenticated service
health; managed deployment still verifies and records those independently.

The [Ansible deployment profiles](../ansible-deployment-profiles.md) describe
the common CLI, managed receiver, controller, Watchtower and ABB entrypoints
and their preflight, activation and verification boundaries.
