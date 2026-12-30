# Independent review of 1fe16f896542ce66d96afc199f80c56366259917

Hold maintenance. scripts/watchtower-enrollment-maintenance.sh requires a
non-root ubuntu process (line 9). The privileged preflight creates and
verifies a root-owned 0600 drop-in (enrollment_maintenance_preflight.py
lines 162–188). Line 79 then invokes systemctl cat as the unprivileged
runner and requires a line from that file. The local client opens the files
itself. Under ordinary permissions it cannot read the condition and grep
fails before the stop. For an already-current schema, cleanup can leave
the fence armed, preventing a future reboot start.

See [systemctl cat](https://github.com/systemd/systemd/blob/v257/src/systemctl/systemctl-edit.c#L97)
and [client file open](https://github.com/systemd/systemd/blob/v257/src/shared/pretty-print.c#L183-L191).
The mocked systemctl prints the condition whenever the file exists, hiding
the permission mismatch. Keep the protected file and verify the condition
through the privileged helper or a narrowly scoped privileged unit read.
Model both callers in the regression and verify cleanup before stop.

The 124 original and 138 prior candidate IDs were retained. All 141 selected
tests and 172 subtests passed. The independent current-drain regression
also passed all six subcases. Ansible syntax for release and refresh, sh -n
and git diff --check passed. In the cloud fixture systemd-analyze 257
condition with a negated temporary path returned 1 when present and 0
when absent. No system manager was reloaded and no host was rebooted.
The owner stop, TERM, SIGKILL and activation tests use simulated commands.
No production state or credentials were accessed.
