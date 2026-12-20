# Receiver-only standard runtime profile rollout (#1121)

The approved targets are gway-005 and gway-002, in that order. This is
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
   Only then atomically add `standard` to the existing local policy and
   verify the actual selected executor advertises v3, 300 s, 512 MiB,
   two slots and spare ordinary capacity.
3. Verify the ordinary Watchtower backend deployment for the same main
   revision. Dispatch `gateway-apply` for that node. The dedicated
   Watchtower runner invokes the fixed local operator action; Watchtower
   is not a shell target. The operation checks the active immutable
   gateway runtime and uses its actual service identity and the existing
   pinned, eligible node protocol to query runtime_profiles. A valid
   correlated v3 capability is mandatory before publishing the central
   policy. Verify the effective policy as the gateway service user.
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

## Failure and recovery

A failed gate-aware install can retain the canonical transaction journal
and frozen ledger. Follow [executor-package-activation-981.md](executor-package-activation-981.md);
do not remove journal, edit package pointers or retry uncertain work.
An unchanged package or prior policy is not operational acceptance.
If the local profile is ready but gateway verification fails, do not
claim end-to-end enablement.

The profile policy file is root-owned, trusted and atomically replaced
under a root-owned writer lock; existing policy entries and file mode
are preserved. Do not concurrently hand-edit the policy while using the
operator action. No restart is needed for policy reads.

