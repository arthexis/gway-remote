# Opt-in 001 runner diagnostics in RAM (#1218)

The current runner (2.338.2) writes diagnostic traces; its supported
`RUNNER_LOGSIZE`, `WORKER_LOGSIZE` (MiB) and `*_LOGRETENTION` (days) rotate pages,
but do not cap aggregate storage. The dedicated operator-owned mount overlays
`/home/arthe/actions-runner/_diag` with a 128 MiB noswap tmpfs. It does not move,
truncate or delete the 211 MiB of historical files underneath; it never changes
runner registration, source, work directory or GitHub job receipts.

Page sizes are 4 MiB and native retention is one day. The observer wakes on
inotify events (periodic metadata fallback only), reads newly appended bytes,
and emits only rate-limited fixed error/critical/pressure messages at journal
error priority. It never copies raw traces, payloads, URLs or tokens into the
durable fault store. At 80 MiB it discards only fully read, old, closed
recognizable Runner/Worker pages, aiming for 56 MiB. It preserves the newest
page of each kind, open inodes, symlinks, hardlinks and other files. If ownership
evidence is unavailable or no closed page can safely be reclaimed, it reports
pressure rather than unlinking an active page.

**Limit:** upstream HostTraceListener does not guarantee continued operation
on ENOSPC. The guard's headroom and small rotating pages reduce risk, but an
unbounded individual message or abnormal active output can still defeat a hard
cap. The disposable pressure fixture proves recovery from full-ish storage
with closed pages, not arbitrary live runner throughput; production first
requires successful idle admission and a low-risk normal job observation.
Never perform a stress test on 001. If pressure cannot be contained, wait for
idle and roll back rather than restarting an active job or silently increasing
the cap. Kernel 6.4+ noswap support is required (001 uses 6.12).

## Operator procedure

This playbook is standalone: ordinary backend deployment and CI will never
activate the mount. Run the default `plan` first, using the canonical reviewed
checkout. Check the repository runner API (online, busy=false, no queued
eligible jobs) and local no Worker, memory available, and no ongoing node
maintenance. Recheck just before the requested transition. No claim that a
point-in-time idle observation is an atomic drain; schedule a quiet window.

```
ansible-playbook ansible/playbooks/gway001-runner-diagnostics.yml -i localhost, -c local
ansible-playbook ansible/playbooks/gway001-runner-diagnostics.yml -i localhost, -c local -e runner_diag_mode=apply -e runner_diag_idle_verified=true
```

Check exact tmpfs size and noswap, guard and runner readiness, unchanged node
health/registration, actual open trace files in tmpfs, and a subsequent normal
job receipt. Record passive before/after SD writes. Rollback in an idle
verified window uses the same command with `runner_diag_mode=rollback`;
it stops the runner/guard, unmounts the overlay, removes only its exact
configuration and starts the incumbent runner. Historical disk logs become
visible unchanged. Never unmount a live runner or prune historical diagnostics
as part of this deployment. Reboot and runner upgrade are accepted separately
using controlled idle checks and exact installed configuration/receipt.
