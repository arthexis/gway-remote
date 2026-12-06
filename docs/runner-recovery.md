# GWAY Actions runner recovery

Issue #964 exposed a runner that remained online and idle while a matching job
was queued. Restarting restored assignment, but did not establish the cause.
This opt-in check provides a bounded recovery, not a root-cause fix.

The checker uses the GitHub read-only token in `GITHUB_TOKEN` and checks only
`arthexis/gway-remote`, runner `gway-001`, and jobs requesting exactly
`self-hosted`, `Linux`, `ARM64`, and `gway-001`. A queued job must be at least
10 minutes old. GitHub must report the runner online and idle, the local systemd
unit must be active, and no local `Runner.Worker` may exist. The complete checks
are repeated after 10 seconds, and the same job must still qualify. Errors,
incomplete pagination, and changing evidence fail closed. `--apply` attempts at
most one restart per hour, including failed or uncertain attempts. Logs include
job IDs and outcomes, not token values or raw API responses. Failures attempt a best-effort GWAY Remote warning notification and also exit
nonzero; notification queueing does not prove device delivery. The timer may
repeat warnings while a failure persists.

**Race:** GitHub can assign a job after the final idle checks and before
systemd stops the runner. There is no atomic GitHub admission lock here, so an
in-flight job could be interrupted. Enabling automation accepts this risk and
allows already queued jobs to run. Use the read-only mode if that is not
acceptable. A runner restart is not a fix for a label, permission, network, or
GitHub scheduling error.

Run a read-only check in the installed Python environment:

```sh
python3 -m gway_remote.runner_recovery
```

To opt in, an operator must first provision a private read-only token with
repository Actions read access in `~/.config/gway-remote/github-health.env`,
verify the installed Python module and the exact runner service, and ensure
`sudo -n systemctl restart actions.runner.arthexis-gway-remote.gway-001.service`
is permitted. The user-service templates under `systemd/` are examples; they
are not installed or enabled automatically. Review the timer and service, then
install them in `~/.config/systemd/user/`, reload user systemd, and explicitly
enable the timer. No broad sudo rule is supplied by this change. Disable with
`systemctl --user disable --now gway-runner-recovery.timer`. A failed run exits
nonzero and requires operator review; inspect `journalctl --user -u
gway-runner-recovery.service`. After restarting, the check waits 30 seconds and verifies that GitHub assigned
a qualifying job to this runner. Assignment is not proof of job success; a
slow assignment may trigger a warning even if the runner later recovers.
