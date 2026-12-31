"""Executable design examples only. No node, broker, workflow or filesystem adapter."""
from dataclasses import dataclass, replace
from hashlib import sha256
import json
import unittest

REV = "a" * 40
REQUEST = "b" * 32
BRIDGE = "scripts/drive-provider-bridge.py"
DEPENDENCY = ".venv/lib/python3.12/site-packages/example.py"


def digest(value):
    return sha256(json.dumps(value, separators=(",", ":"), sort_keys=True).encode()).hexdigest()


@dataclass(frozen=True)
class File:
    path: str
    data: bytes
    mode: int = 0o644


def content(files):
    # Only synthetic regular files. Production requires a trusted full-tree reader.
    rows = sorted((f.path, f.mode, sha256(f.data).hexdigest()) for f in files)
    names = {path for path, _, _ in rows}
    if len(names) != len(rows) or not {BRIDGE, DEPENDENCY} <= names:
        raise ValueError("incomplete or ambiguous fixture")
    return digest(["arthexis-content-fixture-v1", rows])


@dataclass(frozen=True)
class Receipt:
    request: str = REQUEST
    application: str = "arthexis"
    revision: str = REV
    installed_revision: str = REV
    state: str = "succeeded"
    cleanup_verified: bool = True
    health: bool = True
    exit_code: int = 0


@dataclass(frozen=True)
class Seal:
    # In production the reader must authenticate this independent activation record.
    revision: str
    request: str
    release_digest: str
    receipt_digest: str


@dataclass(frozen=True)
class Snapshot:
    files: tuple
    receipts: tuple
    main: str = REV
    active: str = REV
    marker: str = REV
    healthy: bool = True
    pending: bool = False
    worker_busy: bool = False


def observe(before, after, seal):
    """Classify immutable inputs. Even a match cannot grant repair authority."""
    if seal is None or before != after or before.pending or before.worker_busy:
        return "unknown"
    if before.healthy is not True or not (
        before.main == before.active == before.marker == seal.revision
    ):
        return "mismatch"
    if len(before.receipts) != 1:
        return "unknown"
    row = before.receipts[0]
    if (row.state != "succeeded" or row.cleanup_verified is not True
            or row.health is not True or type(row.exit_code) is not int or row.exit_code != 0
            or row.application != "arthexis" or row.request != seal.request
            or row.revision != seal.revision or row.installed_revision != seal.revision
            or digest(vars(row)) != seal.receipt_digest):
        return "unknown"
    try:
        measured = content(before.files)
    except ValueError:
        return "unknown"
    return "match" if measured == seal.release_digest else "mismatch"


class InstalledContentContract(unittest.TestCase):
    def setUp(self):
        # Model an earlier successful activation. No sealing in the observation path.
        files = (File(BRIDGE, b"fixture bridge", 0o755), File(DEPENDENCY, b"fixture dependency"))
        receipt = Receipt()
        self.seal = Seal(REV, REQUEST, content(files), digest(vars(receipt)))
        self.state = Snapshot(files, (receipt,))

    def test_valid_snapshot_is_observed_without_mutation(self):
        original = repr(self.state)
        self.assertEqual(observe(self.state, self.state, self.seal), "match")
        self.assertEqual(repr(self.state), original)
        self.assertEqual(content(self.state.files[::-1]), self.seal.release_digest)

    def test_bridge_and_venv_tampering_preserves_legacy_evidence(self):
        for path in (BRIDGE, DEPENDENCY):
            with self.subTest(path=path):
                files = tuple(replace(f, data=b"altered") if f.path == path else f
                              for f in self.state.files)
                changed = replace(self.state, files=files)
                self.assertEqual(changed.marker, self.state.marker)
                self.assertEqual(changed.receipts, self.state.receipts)
                self.assertEqual(observe(changed, changed, self.seal), "mismatch")

    def test_no_retroactive_seal_or_partial_measurement(self):
        self.assertEqual(observe(self.state, self.state, None), "unknown")
        for files in (self.state.files[:1], self.state.files * 2):
            partial = replace(self.state, files=files)
            self.assertEqual(observe(partial, partial, self.seal), "unknown")

    def test_interruption_contention_and_ambiguous_receipts(self):
        for change in (dict(pending=True), dict(worker_busy=True), dict(receipts=()),
                       dict(receipts=self.state.receipts * 2)):
            changed = replace(self.state, **change)
            self.assertEqual(observe(changed, changed, self.seal), "unknown")
        for change in (dict(state="running"), dict(state="uncertain"), dict(request="c" * 32),
                       dict(cleanup_verified=False), dict(health=False), dict(exit_code=False)):
            row = replace(self.state.receipts[0], **change)
            changed = replace(self.state, receipts=(row,))
            self.assertEqual(observe(changed, changed, self.seal), "unknown")

    def test_changed_snapshot_or_binding(self):
        for change in (dict(main="f" * 40), dict(active="f" * 40), dict(healthy=False)):
            changed = replace(self.state, **change)
            self.assertEqual(observe(self.state, changed, self.seal), "unknown")
            self.assertEqual(observe(changed, changed, self.seal), "mismatch")
        for key in ("receipt_digest", "release_digest"):
            seal = replace(self.seal, **{key: "0" * 64})
            self.assertNotEqual(observe(self.state, self.state, seal), "match")
