"""Per-test storage for offline deployment broker contracts."""
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch


@contextmanager
def isolated_broker(broker):
    """Use real private job storage and simulate the installed package check."""
    with TemporaryDirectory() as directory:
        jobs = broker.Jobs(Path(directory) / "jobs.sqlite3")
        with patch.object(broker, "Jobs", return_value=jobs), patch.object(
            broker, "_require_current_package"
        ):
            yield
