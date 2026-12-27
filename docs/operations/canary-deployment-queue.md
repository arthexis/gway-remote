# Deployment admission on gway-001

Each backend target checks the active revision against its admitted checkout
inside its local transaction. A stale publisher cannot replace a newer
revision. The Watchtower gateway has no Actions queue.
Its backend, HTTPS and Odoo configuration publishers and routing trial
start use the existing Watchtower operator descriptor locally. A busy
transaction fails before configuration changes. The autonomous cleanup
waits on that descriptor and checks the trial marker before removing it.
No descriptor is held during measurement. A restart can interrupt the
sample, which covers only the reported service invocation. Odoo stage and opt-in share
only the destination reader directory transaction. No Actions queue
orders either application. Worker changes use the node's
local Remote transaction.

Odoo staging and the supervised Watchtower MCP playbook retain the existing
transaction descriptor in a dedicated Linux child subreaper. On timeout or
cancellation it stops the playbook group and reaps detached descendants.
If a privileged task cannot be signalled, release waits for exit. A timeout
does not certify rollback. A second subreaper holds the same descriptor if the supervisor dies.
Loss of either process cancels the attempt. The existing publisher also adopts
descendants and waits for them before releasing its descriptor if both
supervisors die. This requires the publisher to survive that double loss. The Watchtower systemd unit also stops
its control group. Odoo staging reloads unit definitions without starting
a service. Watchtower gateway, OAuth and monitor processes outlive the
playbook. Their strict filesystem protection confines persistent writes
to their own state, outside release and unit paths. The installed policy checks systemd's merged write paths before
activation and rollback. Services check their effective policy at startup.
Restoration accepts a previous fragment without the startup check only
after validating its effective sandbox. A privileged administrator who
removes or replaces the enforcement itself is outside this guarantee.
New independent writers must protect their own resources. No process-tree cleanup can
control arbitrary external jobs. The hosted Linux fixture runs a
real local playbook and compares a late write before and after supervision.

The system-health task has a separate group. Appliance Report uses
no deployment queue. Each invocation writes its own private directory,
omits live installer output and skips shared cache publication. A report is
a set of observations. It cannot authorize a deployment or certify a backup.

The satellite receiver plan and passive Watchtower journal report use the
unique workflow run ID. They neither wait for nor delay deployment jobs.
Receiver writes queue by target. Gateway profile writes use the policy file transaction.
A plan cannot certify that a later installation is safe. Apply repeats the
revision and resource checks.

Appliance Deploy has one Actions queue per target, including when dispatching
all targets. It validates the same host, inventory, revision and power policy.
Component receipts use separate transactions. Backend and broker transactions
remain separate from this path. The report directory includes the run and
attempt IDs.

The 15-minute limit starts when the operator requests the local lock, after
GitHub queue and runner scheduling. It is independent of the installation
budget. The outer installer holds `~/.local/state/gway-remote/deploy.lock`
through the synchronous deployment. Nested backend processes reuse fd 9.
Application and provider locks remain inside this boundary. Other repositories
must dispatch through these entry points or participate in the same operator
lock. Arbitrary commands are outside this guarantee.

After admission, workflow checkout HEAD must match the event SHA and current
GWay Remote main. Keep gh authenticated for a read of the main branch.
Application installers retain their source and CI checks. Managed provider
workers verify the pinned revision and declaration before invoking the runner.

## Before rollout

Verify the operator power sampler from PR #1201 is running and produces a
private `/run/user/<uid>/gway-power-monitor/summary.json` on this boot.
An absent or invalid report blocks installation. The initial policy requires
at least five samples, a report at most 15 seconds old, no missing readings,
no active firmware alarms or undervoltage, gaps at most 4.5 seconds, at least
256 MiB available memory, temperature below 80 °C and watchdog margin at least
5 seconds. A peak of 95% SD utilization triggers a two-second live check.
The check reads watchdog time remaining without changing its configuration.

## Recovery

On timeout, inspect the holder and wait for completion. Never unlink a busy
lock. On supersession, submit the current reviewed revision. On an unhealthy
sample, inspect the monitor and allow the rolling window to clear before a
fresh request. A rejected admission ends the attempt without installing.
