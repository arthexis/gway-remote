"""gway-remote workload executor."""

# Resolve the package once, before any submodule import. An atomic installation
# pointer switch must not change the modules used by an already-running process.
from pathlib import Path

PACKAGE_DIRECTORY = Path(__file__).resolve().parent
__path__ = [str(PACKAGE_DIRECTORY)]

# Same nonzero epoch means old and new workers use the same ledger and receipt
# contracts. Change this only for an incompatible transition.
LIVE_PACKAGE_COMPATIBILITY = 2
