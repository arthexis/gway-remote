#!/usr/bin/env python3
"""Aggregate-only shell demand audit. Never executes or expands shell input."""
from dataclasses import dataclass
import re

from tree_sitter import Language, Parser
import tree_sitter_bash

PARSER = Parser(Language(tree_sitter_bash.language()))
VERSION = "2026-12-29.1"
MAX_COMMAND = 256 * 1024
MAX_AST = 40_000
MAX_DEPTH = 96
SAFE = re.compile(rb"[A-Za-z0-9_./,:=@+%-]+")
ENV = re.compile(rb"[A-Z][A-Z0-9_]*")
DENY_ENV = {b"PWD", b"OLDPWD", b"PATH", b"IFS", b"ENV", b"BASH_ENV", b"SHELLOPTS", b"CDPATH"}
FAMILIES = frozenset("awk bash cat curl date df du echo find gh git grep head hostname id ip ls lsblk make mkdir mv node printf ps pwd python python3 rg sed sh sleep sort sqlite3 ssh stat systemctl tail tar tee test touch tr uname wc whoami xargs".split())
# Conservative subset whose common form can be a new argv process. Shell
# aliases, function overrides, executable resolution and semantics of the
# arguments still require confirmation before converting a measured request.
EXTERNAL = frozenset("cat date df du gh git grep head hostname id ip ls lsblk ps sed sleep sort stat systemctl tail tr uname wc whoami".split())
STATUS = frozenset("succeeded failed timed_out cancelled expired reserved dispatching dispatched uncertain unknown rejected queued running".split())
COMPLEX = {
    "if_statement": "branch", "case_statement": "branch",
    "for_statement": "loop", "c_style_for_statement": "loop",
    "while_statement": "loop", "until_statement": "loop",
    "function_definition": "function", "subshell": "block",
    "compound_statement": "block", "command_substitution": "substitution",
    "process_substitution": "substitution", "heredoc_redirect": "heredoc",
    "herestring_redirect": "redirection", "file_redirect": "redirection",
    "test_command": "guard", "negated_command": "guard",
    "pipeline": "pipeline", "simple_expansion": "expansion", "expansion": "expansion",
    "arithmetic_expansion": "expansion",
}
UNKNOWN_CARDINALITY = {"branch", "loop", "function", "block", "substitution", "background"}


@dataclass(frozen=True)
class Shape:
    outcome: str
    steps: str = "unknown"
    sequence: str = "unknown"
    reducibility: str = "unclassified"
    flags: tuple = ()
    combo: tuple = ()


def raw(node, source):
    return source[node.start_byte:node.end_byte]


def literal(node, source):
    value = raw(node, source)
    if node.type in {"word", "number"} and SAFE.fullmatch(value):
        return value
    if node.type == "raw_string" and value.startswith(b"'") and value.endswith(b"'") and b"\n" not in value:
        return value[1:-1]
    if node.type == "string" and value.startswith(b'"') and value.endswith(b'"') and not any(
        token in value[1:-1] for token in (b"$", b"\x60", b"\\", b"\n")
    ):
        return value[1:-1]
    return None


def command_name(node, source):
    field = node.child_by_field_name("name")
    if node.type != "command" or field is None or len(field.named_children) != 1:
        return None
    return literal(field.named_children[0], source)


def family(node, source):
    name = command_name(node, source)
    if name is None:
        return "other"
    tag = name.rsplit(b"/", 1)[-1].decode("ascii", errors="ignore")
    return tag if tag in FAMILIES else "other"


def scan(root):
    flags = set()
    pending = [(root, 0)]
    count = 0
    while pending:
        node, depth = pending.pop()
        count += 1
        if count > MAX_AST or depth > MAX_DEPTH:
            return None
        if node.type in COMPLEX:
            flags.add(COMPLEX[node.type])
        if node.type == "&":
            flags.add("background")
        pending.extend((child, depth + 1) for child in node.children)
    return flags


def flatten(node, source):
    if node.type not in {"program", "list"}:
        return [node], []
    units, links, separator = [], [], None
    for child in node.children:
        if child.type == "comment":
            continue
        if not child.is_named:
            if child.type in {"&&", "||", ";", "&"}:
                separator = child.type
            continue
        extra, inside = flatten(child, source)
        if not extra:
            continue
        if units:
            # Newlines are usually implicit in the grammar. Never split
            # inside child nodes, quoted strings or heredoc bodies.
            gap = source[units[-1].end_byte:extra[0].start_byte]
            links.append(separator or ("newline" if b"\n" in gap else "implicit"))
        units.extend(extra)
        links.extend(inside)
        separator = None
    return units, links


def setup(node, source, following, used):
    name = command_name(node, source)
    if name == b"cd":
        args = node.children_by_field_name("argument")
        target = literal(args[0], source) if len(args) == 1 else None
        equivalent = bool(target and target.startswith(b"/") and not target.startswith(b"//")
                          and not any(c in target for c in b"\x00\r\n") and following == "&&"
                          and "cwd_seen" not in used and len(node.named_children) == 2)
        used.add("cwd_seen")
        return "cwd_prefix", equivalent
    if node.type == "declaration_command":
        children = node.named_children
        keyword = next((ch.type for ch in node.children if not ch.is_named), "")
        if keyword != "export":
            return None
        names = []
        for ch in children:
            key, value = ch.child_by_field_name("name"), ch.child_by_field_name("value")
            if ch.type != "variable_assignment" or key is None or value is None:
                return "env_prefix", False
            k = raw(key, source)
            if k == b"PWD":
                return "pwd_prefix", False
            if not ENV.fullmatch(k) or k in DENY_ENV or k in names or k in used or literal(value, source) is None:
                return "env_prefix", False
            names.append(k)
        used.update(names)
        return "env_prefix", bool(names and following == "&&")
    if node.type in {"variable_assignment", "variable_assignments"}:
        tag = "pwd_prefix" if raw(node, source).startswith(b"PWD=") else "assignment_prefix"
        return tag, False
    if name == b"set" and node.children_by_field_name("argument"):
        return "set_prefix", False
    return None


def argv_candidate(node, source):
    if node.type != "command" or family(node, source) not in EXTERNAL:
        return False
    args = node.children_by_field_name("argument")
    named = [c for c in node.named_children if c.type != "comment"]
    return len(named) == len(args) + 1 and all(literal(arg, source) is not None for arg in args)


def bucket(count):
    return str(count) if count <= 3 else "4-8" if count <= 8 else "9+"


def analyze(command, dialect):
    if dialect not in {"bash", "posix-sh"}:
        return Shape("unsupported_dialect")
    if not isinstance(command, str):
        return Shape("missing_command")
    try:
        source = command.encode("utf-8")
    except UnicodeError:
        return Shape("invalid_encoding")
    if len(source) > MAX_COMMAND:
        return Shape("command_limit")
    if b"\0" in source:
        return Shape("invalid_encoding")
    root = PARSER.parse(source).root_node
    if root.has_error:
        return Shape("parser_error")
    flags = scan(root)
    if flags is None:
        return Shape("ast_limit")
    units, links = flatten(root, source)
    consumed, used = 0, set()
    # Background and short-circuit fallback can alter even initial setup.
    while consumed < len(units):
        following = links[consumed] if consumed < len(links) else None
        result = setup(units[consumed], source, following, used)
        if result is None or following == "&":
            break
        tag, equivalent = result
        flags.add(tag)
        if not equivalent or "||" in links or "&" in links:
            flags.add("setup_review")
        consumed += 1
    units, links = units[consumed:], links[consumed:]
    for u in units:
        name = command_name(u, source)
        if name in {b"sudo", b"doas", b"su"}:
            flags.add("privilege_wrapper")
        if name in {b"test", b"[", b"true", b"false", b"!", b"/usr/bin/test"}:
            flags.add("guard")
        if name in {b"cd", b"set", b"eval", b"exec", b"source", b".", b"trap", b"read", b"export", b"unset", b"sh", b"bash"} or u.type in {"declaration_command", "variable_assignment", "variable_assignments"}:
            flags.add("shell_state")
    if dialect == "posix-sh":
        # Bash parses a common subset, but does not validate POSIX grammar.
        flags.add("posix_grammar_unverified")
    if flags & UNKNOWN_CARDINALITY or "heredoc" in flags:
        seq, steps = "opaque", "unknown"
    elif len(units) < 2:
        seq, steps = ("single" if units else "no_operation"), bucket(len(units))
    else:
        types = set(links)
        steps = bucket(len(units))
        if "||" in types:
            seq = "fallback" if types == {"||"} else "mixed_conditional"
        elif types == {"&&"}:
            seq = "and_chain"
        elif types <= {";", "newline"}:
            seq = "continuation_list"
        else:
            seq = "mixed_or_implicit"
    flags.update("link_" + tag for token, tag in (("&&", "and"), ("||", "or"), (";", "semicolon"), ("newline", "newline")) if token in links)

    semantic_flags = set(COMPLEX.values()) | {
        "background", "privilege_wrapper", "shell_state", "setup_review",
    }
    if seq in {"and_chain", "continuation_list"} and len(units) <= 8 and not flags & semantic_flags and all(argv_candidate(u, source) for u in units):
        reducibility = "stop_candidate" if seq == "and_chain" else "continue_candidate"
    elif seq in {"single", "no_operation"} and not flags & semantic_flags:
        reducibility = "no_array_needed"
    elif seq == "opaque":
        reducibility = "complex_or_unknown"
    else:
        reducibility = "shell_or_manual_review"
    combo = tuple(family(u, source) for u in units) if 2 <= len(units) <= 8 and seq != "opaque" else ()
    return Shape("parsed", steps, seq, reducibility, tuple(sorted(flags)), combo)
