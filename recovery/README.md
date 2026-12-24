# Remote recovery profiles

These are offline release inputs for GWay Box issue 3. Build both sources
with the Box recovery_release.py tool using separate reviewed source pins
and capacity bounds. Keep private selectors and measured evidence local.

The Remote profile accepts normalized ledger entries under an owner-held
reservation. Only explicitly selected pending jobs may enter the restart
plan. Compare independently measured capture and restore projections before
releasing the reservation. The artifact helper expects streams opened from
isolated restored payloads and the independently measured required index.
Review any omitted payloads through the existing owner evidence gate.

No import at service startup, live queue access, replay, or deployment is
enabled by these inputs.
