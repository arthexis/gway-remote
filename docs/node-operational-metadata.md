# Owner-declared operational node metadata (#1098)

Watchtower enrollment remains the sole registered identity authority. The same
ledger stores an optional operator declaration, bound to the active WireGuard
identity, verified host key and enrollment binding. A reset, identity rotation
or missing/invalid declaration is projected as unclassified; never infer a
purpose from reachability or execution eligibility. A declaration is not a
permission, maintenance reservation, or approval to run tests.

Both existing MCP read tools add `operational_metadata` (status, source,
updated_at, environment, roles, purpose, location, maintenance_policy). Legacy
snapshots and unknown records return explicit nulls/empty roles. No secrets,
private addresses, exact addresses or personal data should be entered in
the reviewed MCP-visible purpose/location labels. Roles are bounded slugs.
Production requires production-protected; lab-eligible requires laboratory.
Even lab-eligible is descriptive, not execution authorization.

After approved rollout, a Watchtower root operator can use the existing
local inventory entrypoint (example classification is fictional):

```sh
sudo /usr/bin/python3 -I /opt/gway-mcp/current/run.py node_inventory --set-metadata NODE --metadata-json '{"environment":"production","roles":["charging"],"purpose":"Production charging","location":"Example site","maintenance_policy":"production-protected"}'
sudo /usr/bin/python3 -I /opt/gway-mcp/current/run.py node_inventory --clear-metadata NODE
```

The existing periodic inventory publisher projects changes; no additional
timer or grants. No MCP write tool, no new source of identity or permissions,
no Ansible targeting groups. Operator must review labels and reconfirm after
identity changes. No real node classifications are committed by this PR.
