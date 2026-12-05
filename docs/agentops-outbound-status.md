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
