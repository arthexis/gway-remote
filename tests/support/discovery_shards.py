"""Partition the existing unittest discovery by module and verify its full inventory."""
import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import sys
import unittest


SHARDS = 3


def flatten(suite):
    for child in suite:
        if isinstance(child, unittest.TestSuite):
            yield from flatten(child)
        else:
            yield child


def plan(tests):
    """Keep module fixtures together; balance by size, preserving discovery order."""
    entries = [(type(test).__module__, test.id()) for test in tests]
    modules = defaultdict(list)
    for index, (module, _) in enumerate(entries):
        modules[module].append(index)
    selection = [[], [], []]
    for module in sorted(modules, key=lambda name: (-len(modules[name]), name)):
        target = min(range(SHARDS), key=lambda n: (len(selection[n]), n))
        selection[target].extend(modules[module])
    return entries, [sorted(indices) for indices in selection]


def digest(entries, selection):
    wire = json.dumps([entries, selection], separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(wire.encode("ascii")).hexdigest()


def proof(entries, selection, shard):
    return {"version": 1, "shard": shard, "total": len(entries),
            "plan_sha256": digest(entries, selection),
            "indices": selection[shard]}


def verify(proofs):
    """Require three independent inventory reports and exactly one assignment per occurrence."""
    if len(proofs) != SHARDS or {p["shard"] for p in proofs} != set(range(SHARDS)):
        raise ValueError("missing or duplicate shard")
    first = proofs[0]
    total = first["total"]
    fingerprint = first["plan_sha256"]
    if type(total) is not int or total <= 0:
        raise ValueError("empty discovery")
    indices = []
    for report in proofs:
        if (report["version"] != 1 or report["total"] != total
                or report["plan_sha256"] != fingerprint or not report["indices"]):
            raise ValueError("inconsistent or empty discovery shard")
        if any(type(index) is not int for index in report["indices"]):
            raise ValueError("invalid occurrence index")
        indices.extend(report["indices"])
    if sorted(indices) != list(range(total)):
        raise ValueError("missing or duplicate test occurrences")
    return total


def discover():
    # Same start directory and default discovery rules as the old CLI.
    loader = unittest.TestLoader()
    tests = list(flatten(loader.discover("tests")))
    if loader.errors:
        raise ValueError("unittest discovery failed:\n" + "\n".join(loader.errors))
    return tests


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="operation", required=True)
    run = sub.add_parser("run")
    run.add_argument("--shard", type=int, choices=range(SHARDS), required=True)
    run.add_argument("--proof", type=Path, required=True)
    check = sub.add_parser("verify")
    check.add_argument("directory", type=Path)
    args = parser.parse_args(argv)
    if args.operation == "verify":
        reports = [json.loads(path.read_text()) for path in
                   sorted(args.directory.glob("discovery312-*/inventory.json"))]
        print(f"Verified full discovery: {verify(reports)} test occurrences across {SHARDS} shards")
        return 0
    tests = discover()
    entries, selection = plan(tests)
    indices = selection[args.shard]
    if not indices:
        raise ValueError("empty shard")
    # Preserve occurrence order and all duplicates present in the original discovery.
    # Full module membership keeps TestCase/module fixtures local to one runner.
    suite = unittest.TestSuite(tests[index] for index in indices)
    options = {"verbosity": 2}
    if sys.version_info >= (3, 12):
        options["durations"] = 25
    result = unittest.TextTestRunner(**options).run(suite)
    if not result.wasSuccessful() or not result.testsRun:
        return 1
    args.proof.write_text(json.dumps(proof(entries, selection, args.shard)) + "\n")
    print(f"Shard {args.shard}: selected {len(indices)} of {len(entries)}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
