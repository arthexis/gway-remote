# ABB direct execution (#770)

Approved exception to #645: `ocpp-abb-1` only, existing `ubuntu` identity,
standard submit/result/cancel/limits and periodic health. The notification-only
exception (#844) adds the existing private feed provisioning status/install RPCs.
All other RPCs remain denied at both ends.
The ubuntu account already has administrative sudo; this is administrative
execution, not a sandbox protecting production from arbitrary shell callers.
No AgentOps, Codex, managed deployment inventory or new credentials.

## Field acceptance after CI and release convergence

1. Use the existing strict Bastion route; compare live ABB ED25519 host public
   key with active Watchtower attestation. No keyscan or new enrollment. Check
   OCPP baseline, user bus and absence of conflicting relay artifacts.
2. Retrieve existing Watchtower relay public key from supported operator CLI
   for an eligible node; verify shared identity. Stage the approved clean Git
   commit on ABB, then run `ansible-playbook ansible/abb-relay.yml -i localhost, -e @REVIEWED_PUBLIC_VARS_FILE`.
   Supply only `gway_abb_relay_authorize: true` and `gway_exec_relay_public_key`.
   Never override hostname, identity, install root or journal. No private key
   movement. Check worker readiness, SSH policy and production health.
3. The journal `/var/lib/gway-abb-relay-provision.json` blocks partial retries.
   First-install rescue removes the new authorized key. A crash may leave
   partial files/accounts: keep central eligibility revoked; reconcile only
   positively identified new artifacts; preserve credentials and ledgers.
   Completed same-revision reruns verify without changes. A different release
   requires a separately reviewed package update.
4. After local relay checks, install the independently verified public host key
   at `/etc/gway-remote/verified-ocpp-abb-1-host.pub` on Watchtower. Use the
   existing grant CLI and `gway_remote.watchtower_pin_002` transaction with
   `--node ocpp-abb-1 --service-uid VERIFIED_UID`; apply with the distinct
   `I_ACCEPT_ABB_WATCHTOWER_PIN` approval and `--relay-confirmed` only after
   verification. See `watchtower-gway002-pin-transaction.md`. ABB journal:
   `/var/lib/gway-remote/watchtower-pin-abb`. On failure revoke ABB and recover
   with `--node ocpp-abb-1 --approval I_ACCEPT_ABB_PIN_ROLLBACK`. Preserve all
   existing nodes and reload only gateway if required.
5. Verify strict-pinned limits (1), direct MCP hostname/id, async result/cancel,
   duplicate binding, revoke and regrant, deployment preview/discovery denial,
   and unchanged OCPP services and other nodes. No charger traffic or restarts.


## Notification-only publisher upgrade (#844)

This is a separately reviewed update to the existing relay, not generic
managed application deployment. The old relay first-install journal is
unchanged. After protected CI passes and the exact release has converged on
Watchtower, use the existing strict Bastion administrative route, verify ABB's
live ED25519 key against the active attestation, capture charging-service
health/PIDs, and stage a clean, root-owned checkout of the reviewed revision
on ABB. Do not use the generic node deployment API or invoke administrative
sudo through node_exec to evade its policy.

From the verified local checkout, run the root-local Ansible playbook with
only the explicit authorization and protected revision:

```sh
sudo ansible-playbook ansible/abb-notification-cli.yml -i localhost, \
  -e gway_abb_notification_authorize=true \
  -e gway_abb_expected_revision=REVIEWED_40_CHARACTER_SHA
```

The upgrade uses the existing immutable package installer and global CLI
zipapp installer; it does not run the appliance role, change SSH, create
deployment declarations, or touch OCPP services. A root-owned receipt
binds the installed package and CLI checksum to the exact commit. Same
revision reruns verify without reinstalling; partial receipts or unowned
executables fail closed. A different revision after successful installation
requires a reviewed upgrade path. Check the existing MCP execution and
charging-service health/PIDs again; no charger commands or restarts.

After both receiver and Watchtower converge, an operator at the existing
interactive Watchtower root console may run:

```sh
gway-remote feed-provision ocpp-abb-1 --notifications
```

This is a feed-only grant, restricted to ABB's node and two exact event types
(`feed.provisioned` and `notification.requested`), no repositories or
execution grants. No credential is exposed to MCP. As the existing ubuntu
installation account, use the existing `scripts/provision-activity-feed.py
--activate` from the reviewed checkout to enable the existing user-level
flush timer; do not install new daemon infrastructure. Verify configuration,
send an explicitly labeled test and reconcile the delivery receipt. Do not
treat queued output as phone delivery. Generic deployment discovery/preview
and unrelated provider calls remain intentionally denied.
