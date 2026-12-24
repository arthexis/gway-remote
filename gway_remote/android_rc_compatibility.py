"""Fail-closed compatibility of immutable Android source and reviewed delivery revisions.

Only the Android tree is built from the candidate. Delivery code runs at a
separately pinned protected-main revision. Between delivery stages, the entire
.github tree and the Android delivery modules must remain byte-identical.
"""
from gway_remote.android_release_candidate import SHA, require


def _entries(gate, sha):
    require(isinstance(sha, str) and SHA.fullmatch(sha), "invalid_compatibility_revision")
    data = gate.api(f"git/trees/{sha}")
    rows = data.get("tree")
    require(data.get("truncated") is False and isinstance(rows, list)
            and all(isinstance(x, dict) and isinstance(x.get("path"), str)
                    and isinstance(x.get("sha"), str) and SHA.fullmatch(x["sha"]) for x in rows)
            and len({x["path"] for x in rows}) == len(rows), "compatibility_tree_incomplete")
    return {x["path"]: x for x in rows}


def _subtree(entries, name):
    row = entries.get(name, {})
    require(row.get("type") == "tree", "compatibility_subtree_missing")
    return row["sha"]


def ancestor(gate, source, revision):
    require(all(isinstance(x, str) and SHA.fullmatch(x) for x in (source, revision)),
            "invalid_compatibility_revision")
    if source == revision:
        return
    row = gate.api(f"compare/{source}...{revision}")
    require(row.get("status") == "ahead"
            and (row.get("merge_base_commit") or {}).get("sha") == source,
            "candidate_not_ancestor")


def source_compatible(gate, candidate, revision):
    ancestor(gate, candidate.source_sha, revision)
    require(gate.api(f"git/commits/{candidate.source_sha}")["tree"]["sha"] == candidate.source_tree,
            "source_tree_mismatch")
    if candidate.source_sha != revision:
        require(_subtree(_entries(gate, candidate.source_sha), "android") ==
                _subtree(_entries(gate, revision), "android"), "android_tree_changed")


def delivery_fingerprint(gate, revision):
    root = _entries(gate, revision)
    modules = _entries(gate, _subtree(root, "gway_remote"))
    selected = {name: (row["type"], row["sha"]) for name, row in modules.items()
                if name.startswith("android_") or name == "__init__.py"}
    require(all(name in selected for name in (
        "android_release_candidate.py", "android_release_gate.py",
        "android_rc_coordinator.py", "android_rc_contracts.py", "android_rc_promotion.py",
        "android_rc_compatibility.py", "__init__.py")),
        "delivery_policy_incomplete")
    require(all(kind == "blob" for kind, _ in selected.values()), "delivery_policy_invalid")
    return (_subtree(root, "android"), _subtree(root, ".github"), selected)


def delivery_compatible(gate, baseline, revision):
    ancestor(gate, baseline, revision)
    if baseline != revision:
        require(delivery_fingerprint(gate, baseline) == delivery_fingerprint(gate, revision),
                "android_delivery_policy_changed")


def reviewed_delivery(gate, candidate, revision):
    """Both the immutable source and the executing policy are admitted by protected CI."""
    source_compatible(gate, candidate, revision)
    if revision != candidate.source_sha:
        from gway_remote.android_release_candidate import Candidate
        from gway_remote.android_rc_contracts import premerge_review
        tree = gate.api(f"git/commits/{revision}")["tree"]["sha"]
        premerge_review(gate, Candidate(revision, tree, candidate.version_code, candidate.version_name))


def actual_delivery_revision(gate, workflow, run_id, requested, *, run=None):
    """Read the actual immutable Actions head after a compatible dispatch race."""
    if run is None:
        run = gate.api(f"actions/runs/{run_id}")
    gate.verify_run_identity(run, workflow, run_id, "workflow_dispatch")
    require(run.get("run_attempt") == 1
            and (run.get("actor") or {}).get("login") == gate.OWNER
            and (run.get("triggering_actor") or {}).get("login") == gate.OWNER,
            "workflow_owner_or_attempt_unverified")
    actual = run["head_sha"]
    delivery_compatible(gate, requested, actual)
    return actual


def candidate_build_runs(gate, candidate):
    """Bounded complete listing since source creation, across all main revisions."""
    from datetime import datetime
    from urllib.parse import quote
    stamp = gate.api(f"git/commits/{candidate.source_sha}")["committer"]["date"]
    require(isinstance(stamp, str) and datetime.fromisoformat(stamp.replace("Z","+00:00")).tzinfo is not None,
            "source_date_unverified")
    created = quote(">=" + stamp, safe="")
    data = gate.api(f"actions/workflows/android-release-candidate.yml/runs?event=workflow_dispatch&created={created}&per_page=100")
    rows = data.get("workflow_runs")
    require(isinstance(rows, list) and data.get("total_count") == len(rows) < 100,
            "candidate_build_listing_incomplete")
    suffix = f" version {candidate.version_code}"
    matches = [r for r in rows if isinstance(r.get("display_title"),str)
               and r["display_title"].endswith(suffix)]
    require(all(r["display_title"] == f"Android RC build {candidate.source_sha}{suffix}" for r in matches),
            "candidate_version_conflict")
    return matches
