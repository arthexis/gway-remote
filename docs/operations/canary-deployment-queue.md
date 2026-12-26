# Deployment admission on gway-001

Only paired backend releases use `remote-backend-pair` to keep baseline,
publication and verification ordered. Both Watchtower publish jobs also
use `watchtower-gateway-service` during the service transition. Routing
experiments, HTTPS gateway changes and Odoo opt-in share that service
scope. Worker-only writes use the local Remote transaction. Odoo stage and
reader changes use `watchtower-odoo-reader`. Opt-in needs both because
prepare and upgrades also stage systemd overrides that a concurrent
gateway restart could load before compensation completes.
These scopes queue writers without cancelling active work. A concurrent
restart can invalidate an observation. Repeat the read to obtain evidence.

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
