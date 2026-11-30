"""Bounded source hints for selective live discovery; never authorization."""
import re

_SOURCE = re.compile(r"^[a-z][a-z0-9_]{1,39}$")
_NAME = re.compile(r"^[a-z][a-z0-9_]{1,39}__[a-z][a-z0-9_]{0,63}$")


def validate_selection(values):
    if (type(values) is not list or not 1 <= len(values) <= 33
            or any(type(v) is not str or not _SOURCE.fullmatch(v) for v in values)
            or len(set(values)) != len(values)):
        raise ValueError("invalid_provider_selection")
    return tuple(values)


def source_candidates(name, nodes):
    if type(name) is not str or not _NAME.fullmatch(name):
        raise ValueError("invalid_provider_selection")
    # More than one possible separator can be ambiguous because registered
    # source and tool IDs may themselves contain underscores. Keep the full
    # catalog path in that case.
    splits = [i for i in range(len(name)-1) if name[i:i+2] == "__"
              and _SOURCE.fullmatch(name[:i]) and re.fullmatch(r"[a-z][a-z0-9_]{0,63}", name[i+2:])]
    if len(splits) != 1:
        return None
    source = name[:splits[0]]
    candidates = {source}
    for node in nodes:
        prefix = node.replace("-", "_") + "_"
        if source.startswith(prefix) and _SOURCE.fullmatch(source[len(prefix):]):
            # A legacy alias may collide with a canonical source. Probe both
            # across every enrolled node; normal canonical validation decides.
            candidates.add(source[len(prefix):])
    return validate_selection(sorted(candidates))


def validate_tool_hint(selection, tool):
    """A narrow Odoo routing hint, never a provider permission."""
    if tuple(validate_selection(selection)) != ("odoo",):
        raise ValueError("invalid_targeted_provider")
    if type(tool) is not str or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", tool):
        raise ValueError("invalid_targeted_tool")
    return tool


def catalog_params(registration, tool):
    """Only Odoo understands this internal optional tools/list parameter."""
    if registration.source_id == "odoo" and tool is not None:
        return {"gway_requested_tool": validate_tool_hint(["odoo"], tool)}
    return {}
