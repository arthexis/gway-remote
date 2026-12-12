"""Fixed-origin, explicitly approved satellite plan (no secrets)."""
import json
import re

NODE = "gway-003"
REPOS = ("gway-remote", "ocpp-csms", "ocpp-reports", "gway-agent-ops")
COLLECTOR = "https://collector.gelectriic.com/api/replication"

def validate_plan(node, plan):
    if node != NODE or type(plan) is not dict or set(plan) != {"schema", "node", "site", "revisions", "collector", "source_id", "relay_public_key", "agentops_repositories"}:
        raise ValueError("unsupported satellite plan")
    if type(plan["schema"]) is not int or plan["schema"] != 2 or plan["node"] != node or plan["source_id"] != node or plan["site"] != "Audi San Pedro" or plan["collector"] != COLLECTOR:
        raise ValueError("satellite identity mismatch")
    from .host_identity import validate_public_key
    if validate_public_key(plan["relay_public_key"]) != plan["relay_public_key"]:
        raise ValueError("canonical relay public key required")
    from .satellite_provision import validate_agentops_repositories
    validate_agentops_repositories(plan["agentops_repositories"])
    revisions = plan["revisions"]
    if type(revisions) is not dict or set(revisions) != set(REPOS) or any(not isinstance(v,str) or not re.fullmatch("[0-9a-f]{40}",v) for v in revisions.values()):
        raise ValueError("exact reviewed revisions required")
    return json.dumps(plan, sort_keys=True, separators=(",",":"))
