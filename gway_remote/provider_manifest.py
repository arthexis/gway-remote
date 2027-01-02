"""Offline structural preflight for the Remote Rust provider manifest v1.

This is not an installer or a runtime catalog. Nothing in the supplied
manifest can be executed or added to live discovery by this module.
"""
import hashlib
import json
import math
import re
from pathlib import PurePosixPath

LIMIT = 512 * 1024
SCHEMA_LIMIT = 16 * 1024
SOURCE = re.compile(r"[a-z][a-z0-9_]{0,38}[a-z0-9]\Z")
TOOL = re.compile(r"[a-z][a-z0-9_]{0,63}\Z")
SHA = re.compile(r"[a-f0-9]{40}\Z")
DIGEST = re.compile(r"[a-f0-9]{64}\Z")
TYPES = {"object", "array", "string", "integer", "number", "boolean", "null"}
BOUNDED_CURSOR = r"^[A-Za-z0-9_-]+$"
PATTERNS = {
    r"^arthexis/(?!\.{1,2}$)[A-Za-z0-9_.-]{1,100}$",
    r"^[0-9a-f]{64}$", r"^[0-9a-f]{32}$",
    r"^v1\.[0-9a-f]{16}\.[0-9a-f]{32}$", BOUNDED_CURSOR,
}
MAX_I64 = 2**63 - 1
SAFE_NUMBER = 2**53 - 1
ANN = {"readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint"}


def _require(condition):
    if not condition:
        raise ValueError("invalid provider manifest")


def _pairs(items):
    row = dict(items)
    _require(len(row) == len(items))
    return row


def _reject_constant(_):
    raise ValueError("invalid provider manifest")


def _bounded(value, depth=0):
    _require(depth <= 32)
    if type(value) is dict:
        for child in value.values():
            _bounded(child, depth + 1)
    elif type(value) is list:
        for child in value:
            _bounded(child, depth + 1)


def _json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def _text(value, maximum, *, required=False):
    return (type(value) is str and len(value.encode("utf-8")) <= maximum
            and "\x00" not in value and (not required or bool(value)))


def _fields(row, required, optional=()):
    _require(type(row) is dict and set(required) <= row.keys()
             and row.keys() <= set(required) | set(optional))


def _numeric(value, kind):
    # Keep integer declarations exact; do not round GitHub IDs through floats.
    if kind == "integer":
        return type(value) is int and -MAX_I64 - 1 <= value <= MAX_I64
    return (type(value) in (int, float) and math.isfinite(value)
            and abs(value) <= SAFE_NUMBER)


def _schema(value, depth=0):
    _require(depth <= 24 and type(value) is dict)
    kind = value.get("type")
    _require(type(kind) is str and kind in TYPES)
    specific = {"object": {"properties", "required", "additionalProperties"},
                "array": {"items", "minItems", "maxItems", "uniqueItems"},
                "string": {"minLength", "maxLength", "pattern", "format"},
                "integer": {"minimum", "maximum"},
                "number": {"minimum", "maximum"}}
    _fields(value, {"type"}, {"title", "description", "enum", "default"} | specific.get(kind, set()))
    if "title" in value:
        _require(_text(value["title"], 256))
    if "description" in value:
        _require(_text(value["description"], 1024))
    if "enum" in value:
        enum = value["enum"]
        _require(type(enum) is list and 1 <= len(enum) <= 64)
        _require(all(type(x) in (int, str, bool, type(None)) for x in enum))
        _require(len({_json(x) for x in enum}) == len(enum))
        types = {"integer": (int,), "number": (int,), "string": (str,),
                 "boolean": (bool,), "null": (type(None),)}
        _require(kind in types and all(type(x) in types[kind] for x in enum))
    if kind in ("integer", "number"):
        for field in ("minimum", "maximum"):
            if field in value:
                _require(_numeric(value[field], kind))
        if "minimum" in value and "maximum" in value:
            _require(value["minimum"] <= value["maximum"])
    if "uniqueItems" in value:
        _require(type(value["uniqueItems"]) is bool)
    if "pattern" in value:
        _require(type(value["pattern"]) is str and value["pattern"] in PATTERNS)
        if value["pattern"] == BOUNDED_CURSOR:
            low, high = value.get("minLength"), value.get("maxLength")
            _require(type(low) is int and type(high) is int and 1 <= low <= high <= 768)
    if "format" in value:
        _require(value["format"] == "uuid")
    # JSON Schema default is an annotation. Preserve it without applying it.
    if "default" in value:
        _json(value["default"])
    if kind == "object":
        props = value.get("properties", {})
        _require(type(props) is dict and len(props) <= 128)
        for name, child in props.items():
            _require(_text(name, 256, required=True))
            _schema(child, depth + 1)
        required = value.get("required", [])
        _require(type(required) is list and len(required) <= 128
                 and all(type(x) is str for x in required))
        _require(len(set(required)) == len(required) and set(required) <= set(props))
        extra = value.get("additionalProperties", True)
        # Existing workflow input metadata: a homogeneous string map only.
        # Do not permit arbitrary nested schemas or reinterpret it as true.
        _require(type(extra) is bool or (
            extra == {"type": "string"} and not props and not required
        ))
    if kind == "array" and "items" in value:
        _schema(value["items"], depth + 1)
    suffix = {"array": "Items", "string": "Length"}.get(kind)
    if suffix:
        low, high = value.get("min" + suffix, 0), value.get("max" + suffix, 65536)
        _require(type(low) is int and type(high) is int and 0 <= low <= high <= 65536)


def parse_manifest(raw):
    """Validate and return the declaration with its sanitized structural summary."""
    _require(type(raw) is bytes and 0 < len(raw) <= LIMIT)
    try:
        row = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs,
                         parse_constant=_reject_constant)
        _bounded(row)
        _fields(row, {"schema_version", "source_id", "transport", "tools"}, {"revision"})
        _require(type(row["schema_version"]) is int and row["schema_version"] == 1)
        source = row["source_id"]
        _require(type(source) is str and SOURCE.fullmatch(source) and "__" not in source)
        if "revision" in row:
            _require(type(row["revision"]) is str and SHA.fullmatch(row["revision"]))
        transport = row["transport"]
        _fields(transport, {"type", "executable", "argv", "executable_sha256"})
        exe, argv = transport["executable"], transport["argv"]
        _require(transport["type"] == "stdio" and _text(exe, 1024, required=True))
        # Linux stable declaration grammar only. Never open the supplied path.
        path = PurePosixPath(exe)
        _require(path.is_absolute() and exe != "/" and not exe.startswith("//") and str(path) == exe
                 and ".." not in path.parts and "previous" not in path.parts
                 and "releases" not in path.parts
                 and all(ord(char) >= 32 and ord(char) != 127 for char in exe))
        _require(type(argv) is list and 1 <= len(argv) <= 32
                 and all(_text(arg, 4096, required=True) for arg in argv) and argv[0] == exe)
        _require(type(transport["executable_sha256"]) is str
                 and DIGEST.fullmatch(transport["executable_sha256"]))
        tools = row["tools"]
        _require(type(tools) is list and len(tools) <= 64)
        names = set()
        reads = 0
        for tool in tools:
            _fields(tool, {"name", "description", "inputSchema"}, {"outputSchema", "annotations"})
            name = tool["name"]
            _require(type(name) is str and TOOL.fullmatch(name) and name not in names)
            names.add(name)
            _require(_text(tool["description"], 1024, required=True))
            for field in ("inputSchema", "outputSchema"):
                if field in tool:
                    schema = tool[field]
                    _schema(schema)
                    _require(schema["type"] == "object" and len(_json(schema)) <= SCHEMA_LIMIT)
            annotations = tool.get("annotations", {})
            _fields(annotations, set(), ANN)
            _require(all(type(v) is bool for v in annotations.values()))
            reads += annotations.get("readOnlyHint") is True and not annotations.get("destructiveHint")
        # This is a structural digest, not a canonical authority or a signed
        # package. It intentionally cannot certify path custody or tool effects.
        normalized = {**row, "tools": sorted(tools, key=lambda x: x["name"])}
        digest = hashlib.sha256(_json(normalized)).hexdigest()
    except (UnicodeError, TypeError, RecursionError, ValueError, OverflowError):
        raise ValueError("invalid provider manifest") from None
    return row, {"status": "structurally_valid", "source_id": source,
            "manifest_sha256": digest, "tool_count": len(tools), "read_count": reads,
            "execute_count": len(tools) - reads, "artifact_verification": "not_checked",
            "registered": False, "changed": False}


def validate(raw):
    """Return a sanitized structural summary, never an artifact attestation."""
    return parse_manifest(raw)[1]
