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
