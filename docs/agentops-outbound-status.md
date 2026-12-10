# Outbound HTTPS for AgentOps status on 001

Related: [#918](https://github.com/arthexis/gway-remote/issues/918).

The first increment changes only the transport for the canonical
`agentops__status({"node":"gway-001"})` read. Watchtower continues to admit
the caller using public MCP OAuth, resolve the enrolled node and then hand the
read to an authenticated poll from 001. The 001 worker accepts no arguments,
provider or tool names; it builds the existing `provider_read` request locally.
The existing execution account, installed manifest and live read-only tool
declaration are rechecked by the node dispatcher. There is no provider process
cache and no SSH multiplexing change.

Two outbound HTTPS connections are sufficient for the initial canary. Each
connection long-polls for the next fixed read and posts the correlated result
back on the same TLS socket. Watchtower has no backlog; when both workers
are busy or no worker is polling it uses the existing pinned SSH read, before
sending any work over HTTPS. After a read is assigned, timeout, disconnect,
late reply, bad reply or provider rejection never cause SSH replay. No
credentials, call arguments or status payloads are logged by this channel.
Other nodes, catalog queries and writes keep their existing routing.

## Activation contract (off by default)

Use only after scoped review of the Watchtower ingress and the replacement
trust boundary. No public location is reserved by this change. The production
registration endpoint used in the egress experiment is not a status receiver
and should not be repurposed. First test over an already allowed, operator-owned
path to a staged Watchtower listener. If using an ingress proxy, require TCP
TLS passthrough so the listener itself authenticates 001; do not trust forwarded
HTTP identity headers or relax certificate verification. Do not open an inbound
port on 001.

1. Provision an operator-controlled server trust anchor and a server certificate
   matching the chosen DNS name. Separately provision a dedicated, short-lived
   001 client certificate. The gateway must validate its chain **and** its leaf
   SHA-256 fingerprint; the worker validates the server name and chain. Keep
   private key files service-owned/readable only where needed. Replacing or
   revoking a key requires stopping the corresponding service/channel and
   replacing the configured pin, not accepting a second identity implicitly.
2. On Watchtower, opt in via a reviewed gateway unit drop-in:
   `GWAY_AGENTOPS_STATUS_CHANNEL=1`,
   `GWAY_AGENTOPS_STATUS_BIND=<explicit IPv4>:<unprivileged port>` (default
   `127.0.0.1:19443`), `GWAY_AGENTOPS_STATUS_SERVER_CERT`,
   `GWAY_AGENTOPS_STATUS_SERVER_KEY`, `GWAY_AGENTOPS_STATUS_CLIENT_CA`, and
   `GWAY_AGENTOPS_STATUS_CLIENT_PIN` (lowercase SHA-256 of the DER leaf).
   An invalid configuration leaves MCP on SSH and emits a sanitized startup
   diagnostic. The HTTPS listener lives in the existing gateway process.
3. On 001 supervise the following as the **existing configured node execution
   account**. It accepts no caller-provided commands. Stop/restart it on a
   runtime update or certificate rotation so it does not run stale worker code.

   ```sh
   gway-remote agentops-status-channel --origin https://<reviewed-ingress> \
     --server-ca <trusted-server-ca.pem> --cert <001-client.pem> --key <001-client.key>
   ```

4. Compare identical status calls on SSH and HTTPS at concurrency 1, 4 and 8.
   Count HTTPS dispatches and SSH fallbacks separately, and report p50/p95,
   timeouts, reconnect latency and CPU on 001. The optional existing
   `GWAY_MCP_ROUTE_TIMING=1` also emits sanitized HTTPS dispatch timings.
   Confirm certificate rejection, loss/reconnect, no SSH replay after handoff,
   and read-scope parity. An HTTPS probe or in-process TLS test does not measure
   Watchtower-to-AgentOps latency on the live path.
5. To roll back, stop the 001 worker, remove the gateway opt-in and restart the
   gateway in the approved window. Remove any dedicated ingress and revoke the
   pilot credential. SSH remains the default independent of this feature.

The in-repo tests generate temporary loopback certificates. They do not add
credentials, reach the Internet, configure Nginx or restart either host.

## First live opt-in: 001 only

The [canary](https://github.com/arthexis/gway-remote/actions/runs/47582250782)
proved 001 could initiate a mutually authenticated connection to a temporary
Watchtower listener on the existing private WireGuard path. It passed all 58
reads with median fresh SSH / HTTPS-first times of 2.770 / 0.681 seconds at
concurrency 1, 4.226 / 2.432 at 4, and 6.425 / 5.075 at 8. The last two include
4 of 8 and 12 of 16 SSH fallbacks. Keep the initial cap at two HTTPS workers
and monitor real overlap before changing it. Normal status traces label the
chosen transport without adding arguments, credentials or result contents.

For permanent opt-in, review a fixed Watchtower WireGuard IPv4 address and
port 19443, restricted to the verified gway-001 WireGuard IPv4. Use the
certificate's IP SAN for that exact private address. No listener is installed
on 001, and no changes to routing, firewall, Nginx, public DNS or SSH are
required if the existing route permits that port. Stop rather than widening
network access if it does not. The gateway refuses a non-loopback bind unless
it owns the private address on active WireGuard `gway`, and the return route
to the peer uses the same address and interface. Connections from any other
source are rejected independently of the certificate.

- Stage the exact same released MCP runtime on both hosts. Operator-provisioned
  TLS files live in separate root-controlled directories and must be readable
  only as needed by the existing services. Confirm validity and the intended
  address/SAN and peer pin before enabling. The Watchtower environment file
  supplies the bind, `GWAY_AGENTOPS_STATUS_NODE_PEER`, certificate paths,
  client leaf pin and `GWAY_AGENTOPS_STATUS_CHANNEL=1`.
- The reference Watchtower drop-in and 001 service in `deploy/mcp-bearer/`
  are **not installed by the normal deploy**. For the worker unit,
  `worker.env` sets `GWAY_AGENTOPS_STATUS_ORIGIN=https://<private-IPv4>:19443`
  and `GWAY_AGENTOPS_STATUS_LOCAL_WG=<001-private-IPv4>`. The unit starts
  only on gway-001 and uses the existing `arthe` execution account.
- In an approved gateway maintenance window, install the dedicated drop-in
  and restart only the MCP gateway. Verify the existing authenticated Feed
  and MCP health. On 001, run the same installed worker command with
  `--probe` as the execution account for TCP/TLS preflight; the probe does
  not invoke AgentOps. Start the worker without enabling it at boot, then
  verify recent successful HTTPS AgentOps status and deliberately stop the
  worker briefly to verify pre-dispatch SSH fallback. Enable the worker only
  after restoring it and re-verifying status. Later code updates require a
  controlled restart of the worker so it loads the active staged revision.
- Emergency rollback: stop and disable the worker on 001. Watchtower falls
  back to pinned SSH for new reads without a gateway restart. A read already
  handed off may fail and is not replayed. To remove the private listener,
  remove its dedicated drop-in and restart the gateway in the next approved
  window, verify Feed and SSH, and retire the dedicated certificates. Never
  remove unrelated drop-ins or rotate existing SSH credentials.

## Additional reads over v2

The optional v2 wire reuses the same pinned 001 certificate and private
listener. The only added routes are explicitly directed to `gway-001`:

| MCP tool | Accepted arguments besides the node |
| --- | --- |
| `android__status` | None. Observation only; no input, wake request or capture. |
| `repo__github_workflow_status` | One exact `owner/repo` and one positive run ID. |

Watchtower still makes the public MCP admission decision and only uses
existing direct-read routes. A small typed operation selector goes over the
private channel, never a provider override, forwarded principal, shell
command or caller-supplied scope. 001 validates the request independently and
uses its existing `provider_read` path with fresh declaration and provider
checks. A v2 result is bounded to 256 KiB; the v1 limit is unchanged. Two
HTTPS workers remain the upper limit in production and only one extended read
may be outstanding, keeping capacity for AgentOps status. When eligible
capacity is unavailable, use pinned SSH before handing off work. Once a
request is assigned, do not replay it over SSH.

`GWAY_AGENTOPS_STATUS_EXTENDED_READS=1` is required on **both** hosts.
This is independent of the existing AgentOps status feature and off by
default. Deploy and verify both runtimes before changing either flag.
In the approved maintenance window, set it in Watchtower's dedicated
`watchtower.env` and 001's `worker.env`, restart the gateway and just this
worker, and verify each named read as well as the original AgentOps status.
The existing v1 workers can still serve AgentOps status on a newer gateway,
and a v2-configured worker can return to v1 only when its initial v2 poll
was rejected by an old gateway. No request is retried by that downgrade.
Removing the switches and restarting restores v1; stopping the worker reverts
new calls to SSH immediately. No certificate rotation or firewall change is
needed for this expansion.

Compare the same GitHub repository/run ID and passive Android status snapshot
through the old and new transport. Record failures, p50/p95, SSH fallback and
whether AgentOps status remained responsive under overlap. No other Android
interaction, repository write, Odoo read, other node or catalog request is
in scope for this increment.

## Bounded reads over v3

The next tier adds only `agentops__assignment_candidates`, for a bounded page
and opaque cursor explicitly directed to 001. GitHub commit checks and Odoo
routing are outside this change. AgentOps execution and state remain on 001.

Stage the independent `GWAY_AGENTOPS_STATUS_PAGE_READS=1` opt-in on both hosts.
It requires the existing `GWAY_AGENTOPS_STATUS_EXTENDED_READS=1`, which stays
unchanged. Older running software ignores the independent flag.
A v3 worker advertises the exact allowlisted reads its installed runtime
understands. Watchtower intersects that offer with its own fixed policy after
normal MCP admission; the node independently validates each request. v1/v2
sessions cannot take the new reads, and may still serve the calls they know.
A compatible worker can try an older wire on a new TLS session only after the
first poll was rejected; it never replays a handed-off read. New pages share
the existing single additional-read slot and 256 KiB result cap. SSH fallback
happens only when no eligible worker has been assigned the read.

A rollout can stage the new tier before the approved Watchtower runtime
restart and then restart only the 001 worker after both hosts verify. Keep
the original tier for rollback; neither credentials nor routing change.

### Exact AgentOps task receipt lookup (separate opt-in)

`GWAY_AGENTOPS_STATUS_TASK_READS=1` adds `agentops__task_status` to v3 only when
enabled on both Watchtower and the gway-001 worker. It is off by default.
Use it only after verifying the installed AgentOps provider contains the
non-creating task lookup in arthexis/gway-agent-ops#195. Deploying this
gateway code does not enable the route or install the provider.

The call must already be admitted by the normal provider catalog, be read
scoped and explicitly name `gway-001`. The wire argument is only an exact
lowercase 32-hex task ID. The ID is a locator, not an authorization token.
The node still checks the installed provider's read declaration and invokes
the same provider. Owner-bound routes, implicit nodes, other nodes, and
execute-shaped calls keep their original transport. An unavailable v3 offer
uses the original SSH read only before handoff; never replay after delivery.
Only per-operation outcome and elapsed time are logged, not IDs or receipts.

Before enabling: verify the exact installed provider revision and execution
identity, including the same private task root and result visibility as SSH.
Use the same explicitly targeted read-scoped request on both paths. Compare
success and not-found envelopes locally with synthetic fixtures; run a live
comparison only with an approved existing synthetic receipt, without creating
tasks or logging receipt values. Report p50, p95 if the sample is large enough,
errors and actual transport. A missing-ID-only test is not a success-path
benchmark. Removing the task opt-in restores the original route without
changing existing v3 operations.

The owner-only cutover workflow uses the exact merged #960 runtime for
`enable-task-status`, `verify-task-status` and `rollback-task-status`. It
checks the #195 release on 001 before setting the task flag and restarts only
the Watchtower gateway and the 001 HTTPS worker to load it. It leaves the
two existing v3 drop-ins and certificates unchanged. Verification requires
a returned HTTPS task-read receipt; a service restart alone is not evidence.

### Exact schedule lookup pilot

With `GWAY_AGENTOPS_STATUS_SCHEDULED_GET=1` on both the Watchtower listener
and the agent worker, v3 may carry the live read-declared
`agentops__scheduled_get` route for an explicit `gway-001` and a single
64-character lowercase hexadecimal `schedule_id`. The flag is off by default,
independent of task status and cancellation. Scheduling mutations, lists and
recurring reads are unchanged. The existing AgentOps provider is authoritative
for its response and errors. SSH is eligible only before HTTPS handoff.

A read of the active SQLite ledger can create ordinary WAL coordination files
even though it does not mutate schedule records. Verify with a disposable WAL
fixture under the actual worker identity and bundled Python on 001 before
activation. The fresh worker read must observe an uncheckpointed committed
update. Verify the normal writable directory case with initially absent
sidecars. No permission changes, immutable mode, production fixtures or
forced checkpoints. Compare equivalent SSH and HTTPS calls on 001 for result
parity and latency before keeping the flag on; remove both flags to roll back.
