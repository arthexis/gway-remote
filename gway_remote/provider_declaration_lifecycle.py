"""Product-neutral declaration lifecycle planning, without runtime authority.

The planner compares inert structural metadata supplied by an offline caller.
It never opens an artifact, reads or writes the installed provider registry,
invokes a provider, or approves a tool. Its results are not deployment or
registration receipts.
"""
from dataclasses import dataclass

from .provider_manifest import parse_manifest


@dataclass(frozen=True)
class Declaration:
    source_id: str
    revision: str
    manifest_sha256: str
    read_count: int
    execute_count: int

    @classmethod
    def from_manifest(cls, raw):
        row, summary = parse_manifest(raw)
        if "revision" not in row:
            raise ValueError("revision required for lifecycle planning")
        return cls(summary["source_id"], row["revision"], summary["manifest_sha256"],
                   summary["read_count"], summary["execute_count"])


def _index(declarations):
    result = {}
    for declaration in declarations:
        if not isinstance(declaration, Declaration):
            raise ValueError("invalid declaration metadata")
        if declaration.source_id in result:
            raise ValueError("ambiguous declaration metadata")
        result[declaration.source_id] = declaration
    return result


def _result(action, declaration):
    return {"action": action, "source_id": declaration.source_id,
            "revision": declaration.revision, "manifest_sha256": declaration.manifest_sha256,
            "authority_changed": False, "registered": False,
            "runtime_catalog_verification": "not_checked"}


def plan_registration(raw, declarations=()):
    """Classify a requested declaration; no installed-state or authority claim."""
    candidate = Declaration.from_manifest(raw)
    previous = _index(declarations).get(candidate.source_id)
    if previous is None:
        action = "publication_required"
    elif candidate == previous:
        action = "declaration_unchanged"
    else:
        action = "conflict_requires_review"
    return _result(action, candidate)


def plan_withdrawal(raw, declarations=()):
    """Compare the exact requested declaration, allowing absent metadata."""
    candidate = Declaration.from_manifest(raw)
    previous = _index(declarations).get(candidate.source_id)
    if previous is None:
        action = "declaration_absent"
    elif candidate == previous:
        action = "withdrawal_requires_review"
    else:
        action = "conflict_requires_review"
    return _result(action, candidate)


def list_declarations(declarations):
    """Return only inert metadata, not invocation details or installation evidence."""
    return tuple(_result("declared", item) for _, item in sorted(_index(declarations).items()))
