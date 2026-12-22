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

## Candidate read-only OCPP federation extension (#716, separate acceptance)

The original relay-only grant remains the baseline. The proposed protocol
extension admits only authenticated `provider_list` and
`provider_read` for the live read-only CSMS catalog on
`ocpp-abb-1`. The receiver filters its root-owned manifest registry to the
exact CSMS immutable-release executable and schema-8 data directory already
owned by ubuntu. The manifest must not enable execute or contain a managed
deployment declaration. With no valid manifest, no ABB provider is exposed.
Both endpoints reject other providers and the receiver checks each requested
tool against its live declaration. CSMS may add or remove read tools without
a Remote change. Even an execute-scoped MCP principal uses the read RPC for ABB.
Canonical discovery introduces no new ABB aliases. Legacy discovery keeps ABB excluded. Neither selector optimization is advertised, so repeated reads continue to use the single admitted discovery verb. Existing generic execution,
periodic health, pinning, keys, other nodes and deployment denials remain intact.

This candidate is **not a deployment authorization or upgrade procedure**.
The initial provisioning journal is revision-bound and must not be edited,
deleted or bypassed to install a new receiver. Before rollout:

1. Finish Stage 1's independent authorization and sanitized-rejection
   acceptance (#716, existing PR #732) without disturbing other release holds.
2. Review a separate receiver package upgrade and rollback transaction that
   preserves the original SSH key, attestation, fixed command, sudoers,
   service identities, active job ledger and original provisioning receipt.
   Gate on no active execution jobs, verify exact package and previous
   package, and retain the existing relay grant. Receiver first, gateway second;
   an old receiver still denies new RPCs. Watchtower omits ABB by default;
   canonical routing and explicit `GWAY_MCP_ABB_CSMS_READ_ENABLED=1` are both
   required, through separately reviewed gateway configuration. Rolling back
   the setting must exclude ABB again without altering the relay grant. No new SSH keys or general deployment
   inventory. A gateway-only rollout cannot enable the old receiver.
3. Provision the CSMS read-only manifest through the repository-owned
   installer on the exact active CSMS release (`ocpp_csms_mcp_enabled=true`,
   `ocpp_csms_mcp_execute=false`) only within the approved CSMS maintenance
   gate. Do not handwrite an alternate provider registry or grant shell access.
   Verify the actual writer, provider revision, root-owned manifest and
   absence of execute. Do not restart a charging CSMS merely to register it.
4. Validate the installed provider’s canonical read tools against real stored evidence with
   independently authorized read and execute-scoped sessions; both must
   use only the read RPC for ABB. Verify missing/invalid manifest,
   wrong node, unknown tool, other provider, owner RPC, provider_call and
   managed deployment denial, with no charger traffic. Check other nodes'
   catalogs and periodic execution health. Keep #716 open until native
   and externally authenticated acceptance are independently attested.

### Owner-local package transition

After the preceding approval and field gates, stage the **protected merged
revision** in a clean root-owned checkout under a root-only path on ABB.
Record the exact prior receiver package digest from both the official previous
archive and the notification-install receipt. Verify the existing Bastion
host-key attestation independently. Start with a plan as local root:

```sh
python3 -B scripts/abb-relay-package-transition.py \
  --expected-revision REVIEWED_MERGED_REVISION \
  --previous-package-sha256 PREVIOUS_VERIFIED_ARCHIVE_SHA256
```

The plan does not switch the package. Only explicitly scoped maintenance may
repeat that exact command with `--apply`. The transition refuses queued or
running relay jobs and reserves the existing job database against new writes
during the atomic switch. It verifies the prior notification install and the
new receiver import and checks that the CSMS writer did not restart.
It does not rewrite the original receipt, CLI, grants, key, CSMS, deployment
inventory, or job rows. A separate root-owned transaction receipt is retained.
On a failed check the prior pointer is restored when possible; a pending
receipt blocks further automatic applies and requires reconciliation.

The same owner-only action is available through **Manage ABB CSMS read
receiver**, using the existing pinned Bastion route and approved main
revision. Dispatch `plan` before `apply`. Its GitHub entry point requires the
exact current main SHA. If main has advanced and rollback is needed, use the
same original reviewed source from the local administrator path above.

Keep centralized ABB discovery disabled until the exact new receiver and
CSMS read registration pass live checks. For rollback, disable centralized
ABB discovery first. Then use the same checkout and reviewed inputs with
`--rollback`; this accepts only a completed, matching transaction. Never
manually repoint on a guessed digest or use generic node shell for this root
action.

No production authorization or rollout is implied by this document.

### Arthexis Drive candidate (#1034)

The canonical Arthexis Admin and SQLite database are on ocpp-abb-1.
The installed Arthexis provider has an owner-bound read/execute grant,
not a legacy provider_call or a general execute grant. Existing OCPP read
and deployment scopes are unchanged. Both relay validation boundaries and
the authenticated catalog filter admit only the fixed Arthexis source and
its live declaration scopes. Discovery still requires the existing ABB
canonical provider discovery setting; no additional credential or scope.

The ordinary application deployment stages the revision-pinned bridge,
private Unix socket and bounded service only if the accepted application
release includes the bridge. The private service runs as arthexis with
the canonical database; the root-owned socket accepts the existing ubuntu
relay UID. Neither a database permission change nor a second database is
required. The existing web-service stop also drains socket units before
schema migration. Pending activation and mismatched release pins fail
closed. The manifest is published only after successful application
activation. On interruption or rollback, do not retry an uncertain Drive
write; reconcile its command receipt. A rollback may leave the provider
offline until the exact accepted release is reconciled.

No live installation or account association is made by this candidate.
For the initial transition, coordinate receiver and gateway deployment before
changing either provider catalog. Subsequent provider releases own their tool
contracts without editing Remote; verify Admin/MCP parity with a real owner
principal after activation.
