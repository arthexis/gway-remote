# Receiver-only standard runtime profile rollout (#1121)

The SSH targets are gway-005 and gway-002, in that order. The local console path also supports gway-003. This is
maintenance of GWay Remote itself, not appliance/application deployment.
The ordinary 60 s/128 MiB path remains unchanged. No extended opt-in is
added; existing entries for other nodes and scopes remain unchanged.

## Authority and execution boundary

The workflow is manually dispatched by the repository owner on reviewed
current main. Its fixed satellite operation uses only the independently
authorized pinned receiver-only SSH route from the existing
gway-001 deployment runner. Missing owner route, host pin, sudo permission,
or a host mismatch is a hard stop. No new keypair or unrestricted authorization is created,
no SSH host discovery or TOFU is performed, and the restricted MCP relay
is not repurposed. Do not invoke the root maintenance operation from
inside a node_exec transient unit: that unit would be in the installer's
own drain. Do not detach a worker or override the canonical package fence.

The root-local wrapper clones the public canonical source into a private
root-owned directory, verifies exact reviewed main revision, and executes
only the fixed operation. The receiver installer is the existing
gate-aware content-addressed installer with an explicit maintenance
transition. Its journal, ledger, drain, rollback and recovery contract is
unchanged. No ordinary appliance deployment grants, new services or
charging/Reports/SSH/network restarts are introduced.

## Restricted SSH authorization

For the two approved targets only, the owner may bind the existing
gway-001 public key (verify its fingerprint out of band) to the existing
`arthe` SSH account. Stage the exact reviewed `satellite-receiver-ssh-dispatch.py`,
`satellite-runtime-profile-root.sh` and `provision-satellite-receiver-ssh.py`
as root-owned files in `/var/lib/gway-receiver-ssh-stage` (mode 0700).
Verify their contents against reviewed main before invoking the provisioning
helper as root on the specific target with node, public key blob and verified
SHA256 fingerprint. No private key is copied. Existing authorized keys are
preserved; a duplicate or differently scoped binding fails closed.

The new key entry requires source 10.90.0.1 and OpenSSH `restrict`,
with a fixed root-owned dispatcher. The dispatcher checks the actual
source/destination, target hostname and exact command syntax, discards
stdin and environment, and invokes the reviewed root wrapper using the
existing sudo permission. It cannot request gateway-apply, a shell,
arbitrary parameters, forwarding or PTY. The workflow independently
requires a denied general command (exit 126) before plan/apply.
No SSH service restart, new sudoers rule or additional keypair is needed.
Do not use this binding for any other purpose.

## Sequence

1. Dispatch **Reconcile satellite receiver runtime profile** with
   phase `node-plan`, target **gway-005**, and the exact reviewed current
   main SHA. Plan checks local host, root-owned receiver/identity/relay,
   charging and Reports process identity, selected executor user manager,
   policy and capacity. It does not activate the receiver or opt in.
2. Inspect the successful exact plan run. Dispatch `node-apply` with
   the same target and revision and the successful plan run ID. The
   operation repeats the preflight, invokes the canonical guarded package
   installer, verifies the actual immutable installed receiver and
   unchanged charging/Reports process and relay/identity fingerprints.
   Before the receiver job starts, an automatic Watchtower preflight requires
   the exact active revision, current execution eligibility, and the existing
   standard profile. Have the ordinary backend deployment in place first.
   The receiver reads its own existing limits before and after package
   maintenance. Neither job writes a profile. Missing, revoked or conflicting
   standard settings stop the rollout. A successful plan alone grants nothing.
3. The same apply run automatically checks the gateway after receiver success.
   The actual gateway service account queries the pinned receiver, verifies
   correlated v3 capability, 300 s, 512 MiB, two slots and ordinary headroom,
   then rechecks eligibility and policy. There is no second enable dispatch.
   The legacy gateway-apply input is verification only for console deployments
   or rechecking an interrupted verification. It cannot repair a missing grant.
4. Separately make a real MCP standard-profile request, poll that same
   receipt to terminal state and verify negotiated 300 s/512 MiB,
   cgroup memory, ordinary execution and the next periodic probe. An
   activation/capability receipt is not a command result or real-duration
   soak. Repeat steps 1–4 on **gway-002**, leaving its separate OCPP
   physical acceptance hold in place.

For an approved **independent local console** where no pinned owner
route is available, run the same reviewed root wrapper with node-plan,
inspect, then node-apply; the fixed wrapper requires the exact node and
main SHA. After successful local apply, use the same gateway workflow
step. Never use the wrapper through node_exec. No root-owned key, config,
or source path is supplied by the requester.

## gway-003 console procedure

Keep the SSH targets unchanged. For gway-003 the workflow accepts only
`gateway-apply`. Use an independent operator console on the Pi for both
node phases. Check the effective memory controller and delegation first
as described below. Keep boot changes and reboots separately approved.
Use the reviewed root-owned wrapper at the exact current main revision.

```sh
sudo /bin/bash scripts/satellite-runtime-profile-root.sh node-plan gway-003 "$REVISION"
```

Inspect the plan and confirm the charging station remains idle before running

```sh
sudo /bin/bash scripts/satellite-runtime-profile-root.sh node-apply gway-003 "$REVISION"
```

Follow steps 3 and 4 for gway-003. Keep the 300-second deployments separate
from passive OCPP reconnection checks. The 1 GiB extended budget exceeds
half the observed RAM on this Pi. Do not change the memory guard.

## Failure and recovery

A failed gate-aware install can retain the canonical transaction journal
and frozen ledger. Follow [executor-package-activation-981.md](executor-package-activation-981.md);
do not remove journal, edit package pointers or retry uncertain work.
An unchanged package or prior policy is not operational acceptance.
If the local profile is ready but gateway verification fails, do not
claim end-to-end enablement.

### Migration and rollback

Keep the existing root-owned policy files on both sides byte-for-byte.
There is no policy conversion or automatic enrollment. Repeated verification
is read-only with respect to policy. If only one endpoint admits standard,
stop and reconcile the source of the discrepancy outside this workflow.
Never copy a positive entry over a local denial. Runtime negotiation and
resource enforcement remain mandatory on every request.

For rollback, suspend new dispatches, reconcile the current install receipt,
and follow the guarded package recovery procedure above if needed. Revert
the workflow and scripts together by reviewed source change. No profile
restore is needed. Do not rerun older mutating phases or overwrite a newer
revocation. A failed final check does not imply the package rolled back.

### P1.3 acceptance and recovery (#1124, #775)

Run the existing node plan before application. The selected user's systemd
manager must have the unified memory controller and delegated subtree control.
The receiver withholds experimental profiles if either check fails. A worker
checks its own bound unit's memory.max before spawning the payload. Missing,
unlimited or mismatched values produce memory_limit_unverified and a failed
result after cleanup. Default jobs and periodic probes retain their existing
memory policy. Never enable an additional profile as a recovery shortcut.

On a Pi, inspect /proc/cmdline, /sys/fs/cgroup/cgroup.controllers and the
selected user manager's cgroup.controllers and cgroup.subtree_control ownership.
If disabled, back up the active boot command line before an approved change.
Remove a conflicting cgroup_disable=memory and set cgroup_enable=memory.
Keep the original single-line format. Obtain explicit reboot approval and
arrange local recovery first. After reboot, verify the effective controller
and delegation, repeat the plan and check memory.max inside a short, approved
worker. Expect 536870912 for standard and 1073741824 for extended. A configured
policy alone does not establish enforcement. Restore the backup under an
approved maintenance window if recovery fails.

Only a correlated ordinary capacity_exhausted receipt proves that no job
was admitted. Wait for a slot before starting new work with a new ID.
Use the original ID for result and diagnostic reads after any lost reply.
A capability refresh can reconnect once inside the original start deadline.
Neither submit nor credential issuance is retried. The existing weighted
capacity bounds the queue. A late worker past the runtime plus stale margin
fails before starting the command. For ineligible nodes inspect registration,
then pinned identity, then execution eligibility before requesting changes.
