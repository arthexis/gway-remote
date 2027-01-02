"""Read-only GitHub source selection, independent of deployment admission.

The injected client has the existing authenticated GitHub read interface.
This module never fetches a checkout, executes an installer, registers a provider,
writes a receipt or grants permission to deploy the selected source.
"""
from __future__ import annotations

import re
from urllib.parse import quote


def repository_name(value):
    """Canonical owner/name metadata (not a URL or filesystem location)."""
    if (type(value) is str and len(value) <= 140
            and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9-]{0,38}/[a-zA-Z0-9_.-]{1,100}", value)
            and value.split("/", 1)[1] not in (".", "..")):
        return value.lower()
    return None


def _sha(value):
    if type(value) is not str or not re.fullmatch(r"[a-fA-F0-9]{40}", value):
        raise ValueError("invalid resolved commit")
    return value.lower()


def _ref(value):
    if (type(value) is not str or not re.fullmatch(r"[a-zA-Z0-9._+/-]{1,255}", value)
            or value.startswith("-") or value.endswith(".") or ".." in value
            or any(not part or part.startswith(".") or part.endswith(".lock")
                   for part in value.split("/"))):
        raise ValueError("invalid Git ref")
    return value


def _identity(row, requested):
    if (type(row) is not dict or repository_name(row.get("full_name")) != requested
            or type(row.get("id")) is not int or not 0 < row["id"] < 2**63):
        raise ValueError("repository identity unconfirmed")
    return row["id"]


def _object(row):
    if type(row) is not dict or type(row.get("object")) is not dict:
        raise ValueError("invalid Git object")
    obj = row["object"]
    if obj.get("type") not in ("commit", "tag"):
        raise ValueError("ref does not identify a commit")
    return obj["type"], _sha(obj.get("sha"))


def resolve_source(client, repository, *, kind="default", ref=None):
    """Resolve one public or credential-readable repo/ref through bounded GETs.

    kind=default (or latest) means the repository's actual default branch.
    branch and tag are explicit to avoid ambiguous names; commit requires a
    complete SHA. Identity is checked before and after resolution. The result
    is source metadata, not evidence that anything is installed or authorized.
    """
    canonical = repository_name(repository)
    if canonical is None:
        raise ValueError("invalid repository identity")
    if kind in ("default", "latest"):
        if ref is not None:
            raise ValueError("default selector must not contain a ref")
    elif kind in ("branch", "tag"):
        ref = _ref(ref)
    elif kind == "commit":
        ref = _sha(ref)
    else:
        raise ValueError("unsupported source selector")

    prefix = "repos/" + canonical
    first = client.get(prefix)
    identity = _identity(first, canonical)
    if kind in ("default", "latest", "branch"):
        branch = _ref(first.get("default_branch")) if kind in ("default", "latest") else ref
        row = client.get(prefix + "/branches/" + quote(branch, safe=""))
        if type(row) is not dict or row.get("name") != branch or type(row.get("commit")) is not dict:
            raise ValueError("branch identity unconfirmed")
        selected = _sha(row["commit"].get("sha"))
        resolved_ref = "refs/heads/" + branch
    elif kind == "tag":
        resolved_ref = "refs/tags/" + ref
        row = client.get(prefix + "/git/ref/tags/" + quote(ref, safe=""))
        if type(row) is not dict or row.get("ref") != resolved_ref:
            raise ValueError("tag identity unconfirmed")
        object_type, selected = _object(row)
        visited = set()
        # Peel only bounded annotated tags; never follow a returned URL.
        while object_type == "tag":
            if selected in visited or len(visited) >= 8:
                raise ValueError("tag chain unconfirmed")
            visited.add(selected)
            tag = client.get(prefix + "/git/tags/" + selected)
            if type(tag) is not dict or _sha(tag.get("sha")) != selected:
                raise ValueError("tag object identity unconfirmed")
            object_type, selected = _object(tag)
    else:
        selected = ref
        resolved_ref = None
    commit = client.get(prefix + "/commits/" + selected)
    if type(commit) is not dict or _sha(commit.get("sha")) != selected:
        raise ValueError("commit identity unconfirmed")
    if _identity(client.get(prefix), canonical) != identity:
        raise ValueError("repository identity changed during selection")
    return {"repository": canonical, "repository_id": identity, "selector_kind": kind,
            "selector_ref": ref, "resolved_ref": resolved_ref, "selected_revision": selected}
