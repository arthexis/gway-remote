# Watchtower-local Odoo reads

[Odoo's installation receipt](https://github.com/arthexis/odoo-gelectriic/issues/67)
identifies Watchtower as the Odoo 16 host. The MCP stdio provider is a separate
deployment on 001. A normal opportunity search currently makes the
Watchtower-to-001 trip and the 001 provider then makes an HTTPS Odoo read.

Use a bounded, Odoo-owned service listening on a private Unix socket. The
gateway neither executes shell nor loads an Odoo checkout or credential. It
authenticates callers as usual and optionally forwards the existing
`odoo__crm_opportunity_search` alias without a node argument, keeping the
same typed filters and response shape. Explicit node calls, Odoo writes,
Android Mobile API, PDF and other reads are unchanged in this first increment.
No alternative automatic Odoo host is discovered. If the private socket is
missing or refuses a connection before a read is submitted, use the existing
001 route to the same Odoo server. After submission an uncertain result is
not replayed.

The dedicated manual `Stage Odoo provider on Watchtower` workflow takes
the exact protected Odoo repository main revision. The 001 owner runner reads
only allowlisted Git objects and validates their blob IDs, then sends the
code over the existing strict host-key operator channel. It forwards no
GitHub credential, Odoo credential or data. The Odoo-owned Ansible playbook
stages the release without enabling the socket or changing the native Odoo
server. If an earlier socket is active, the new release remains a prepared
upgrade rather than replacing its current pointer.

Activation requires an operator-provisioned read-only Odoo service identity,
a verified local Odoo XML-RPC listener, and the gateway opt-in
`GWAY_ODOO_WATCHTOWER_LOCAL_READ=1`. Do not reuse the gateway OAuth credential,
copy the 001 Bastion bundle or expose this socket through Nginx. Run matched
read-only tests and compare the same query through both routes without
logging records. Roll back by stopping the dedicated socket before restoring
the gateway switch; the independent 001 route remains available.
