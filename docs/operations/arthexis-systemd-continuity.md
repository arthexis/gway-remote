# Owner lock continuity through systemd cleanup

Opt-in extension to the [activation rehearsal](arthexis-activation-lab.md).
No worker launch, live systemd unit, deployment recipe, workflow, manifest,
admission or permission changes. The existing default snapshot still opens
and acquires its own independent locks.

## Ownership protocol

Use continuous(evidence, root, vault, jobs, owner_fds) in the trusted
supervisor after authenticating both senders with borrow. Retain the context
across new_release, worker termination, verified kernel cleanup, terminal
request publication, finish and observation. The context duplicates each
received open file description before the original processes exit. Linux
flock survives closing the sender's copies. Closing a process-local duplicate
does not unlock the other references. Never call LOCK_UN on a shared
description. The context closes its duplicates on every exit and invalidates
the session. Other holders must close their own references too.

The independent probe must name the same private inode and conflict with the
lock. An exclusive flock on the retained description must succeed. Reopening
the same inode independently fails this second check. Snapshot entry and
exit repeat the checks without dropping the locks. This assumes trusted,
cooperating owners. A malicious sender could explicitly unlock and relock
between checks. No observational test proves absence of such behavior.
There is no automatic reacquisition on loss or retry after interruption.

The two owner locks remain continuous. SQLite admission, provider, worker,
activation and directory locks retain their narrower scopes. Extending those
across worker cleanup would prevent the broker from completing its own
receipt. This is not authorization for a manifest write.

## Disposable VM test

Use a fresh, networkless Debian 13 x86-64 guest with systemd as PID 1,
system bus, unified cgroup v2 and Python 3.13. Copy the checkout to /lab.
Only in that disposable VM, create the empty opt-in marker as guest root.
Run the helper from /lab as a disposable user with an active systemd user
manager, XDG_RUNTIME_DIR and user bus. Guest root exercises the system
manager instead.

```sh
sudo touch /run/isolated-arthexis-vm
/usr/bin/python3 -IB tests/deployment/arthexis_systemd_vm.py
```

Destroy the guest after the test. No persistent host configuration is
needed. The helper is outside automatic test discovery. It uses transient
units and kills only a child test supervisor. Never run on a node.

The test uses broker accept, worker, run, _capture_cgroup, _cleanup_evidence
and request_status with a private test database. The separate supervisor
receives the deploy lock from the actual transient worker via an inherited
SOCK_SEQPACKET stdin using systemd-run --pipe. SCM_CREDENTIALS must match
systemd MainPID and UID, as well as the expected role and request label.
The reconcile lock comes from a separate child. The test requires cleanup
to fail while populated and succeed after exit, then checks both locks
still exclude independent probes before terminal publication. The normal
path observes a match and rejects active pointer substitution. The crash
path kills the supervisor after confirmation. A fresh process verifies
locks are released, evidence is unknown and the request cannot be enrolled.

Observed on QEMU 10.0.13 TCG, Linux 6.12.117 cloud-amd64, systemd 257.13,
1 GiB RAM, no NIC. Both transient workers exited successfully under
systemd-run --user with UID 1000. The system manager was also exercised
in a separate first run.
Expected final lines are VM RESTART QUARANTINED and VM BARRIER PASS.
The VM uses the small release fixture and activation main. Host checks,
application service, component health, package and canary gates are fixtures.
This test does not repeat the optional wheel installation.

## Operational decision

The descriptor handoff works under systemd. The production launcher uses
detached stdio and another service boundary for privileged
activation. Do not assume that an inherited socket survives that launcher.
Before rollout, rehearse the exact unprivileged user manager and isolated
trusted supervisor with explicit descriptor delivery, existing service users,
real activation unit and target wheels in an ABB-equivalent disposable guest.
Keep the supervisor outside the worker cgroup. It must be the only custodian
of the key and live witness. Do not expose a listener or grant new privileges.

If that boundary cannot carry authenticated descriptors, prefer a separate
single manual operation holding both locks from preflight through readback,
rollback and durable receipt. It still needs the original live witness,
fresh single-use owner approval bound to the exact revision, receipt and
manifest digest, live main and health checks, and exclusion of other writers
throughout mutation. A restarted supervisor cannot authorize it. Neither
route is enabled by this change.
