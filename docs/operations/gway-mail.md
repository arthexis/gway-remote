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
