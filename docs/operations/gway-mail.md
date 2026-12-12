# GWay Mail (draft)
A separate, opt-in service on 001. It receives a bounded v1 JSON envelope
over mutually authenticated HTTPS. The verified certificate fingerprint
selects an instance policy; the sender, recipient allowlist and purpose
are controlled on 001. The receipt identifies the request and state only.
Accepted means SMTP accepted the message, not mailbox delivery. Uncertain
and interrupted attempts must not be replayed. The request ID is scoped
to the client. No bodies, subject lines, recipient addresses, recovery
tokens or SMTP values are stored in the relay ledger.

The daemon is disabled by default. Deployment requires independently
authorized certificate issuance, private route, root-owned policy and
service-local authenticated SMTP settings. Do not copy the bastion store
to the destination or expose message submission through generic MCP
execution. No live credentials, certificates or service activation are
included in this PR. Before enabling, validate private network reachability,
service sandboxing, rotation/revocation, quota and denial tests, and SMTP
acceptance with a designated recipient.

## ABB1 routing review

The current GWay interface addresses on ABB1 and 001 do not have a
verified direct route. Do not publish the SMTP relay on a public listener.
The candidate path is a dedicated, narrowly scoped, supervised SSH reverse
forward from 001 to ABB1, listening on loopback at both ends, with strict
host identity checks and independent mutual TLS identity at the application
layer. A tunnel failure must not affect Arthexis or OCPP. Before enabling
this route, verify the existing SSH authorization and forwarding policy,
supervision, reconnect behavior, denial of external access, destination
identity, and service isolation. Do not change existing SSH routing or
broaden generic execution permissions.
