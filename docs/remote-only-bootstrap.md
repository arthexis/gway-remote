> Draft #1361 transition: the immutable `remote-only-v1` installation recipe below includes WireGuard. The proposed public name `remote-wireguard` selects that exact recipe; the new `remote-only` (existing Watchtower-attested connectivity) has a draft install-only contract; it must not be activated before independent review and migration approval. No production activation is implied.

# Managed remote-only bootstrap (`remote-only-v1`)

Use the existing privileged Watchtower registration command for a **fresh**, explicitly
approved numbered `gway-NNN` Linux node (not gway-001 or Watchtower). The supported
installer uses APT on x86_64 or aarch64 and the existing canonical Ansible role.
Set the target's hostname and connect it to the Internet first.

On Watchtower, issue a short-lived URL:

```sh
sudo gway-remote register gway-014 --profile remote-wireguard --minutes 30
```

Run the printed command locally on that exact node as the intended non-root
operator with sudo. For an explicit existing non-root account, append
`-s -- --executor-user ACCOUNT` to the printed `sudo sh` command. Treat the URL
as a private bearer; do not put it in tickets, logs or chat.

The profile pins the canonical installer Git commit and standalone client digest
at issuance, converges WireGuard and the local executor/relay, verifies the
installed package pointer, then uses the enrolled host key to sign completion.
Watchtower verifies the restricted transport before atomically recording the
session completion and management eligibility. No Collector, OCPP services,
AgentOps, new gateway credentials or repository deployment grants are installed
or issued by this profile. WireGuard-only registration without a profile is unchanged.

Inspect `sudo gway-remote register status gway-014` and
`sudo gway-remote register history gway-014 --json` for enrollment and stage
receipt evidence. A successful completion reports eligibility but **does not**
claim terminal execution. Use existing authenticated execution and the independent
receipt-backed health projection to verify a bounded hostname/id command during
authorized acceptance.

A revoked, expired, mismatched or already-consumed session is rejected. A client
artifact that no longer matches the issue-time digest is not served; issue a
new authorized session before enrollment instead of substituting code. This
profile is fresh-only; do not reset a live node or treat a partially completed
enrollment as a new host. Generic repeat/repair and central grant/revoke
convergence remain tracked under #641 P2/P3. Field canary acceptance is P4.
