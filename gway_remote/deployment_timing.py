"""Monotonic deployment timing with explicit, observable interruption boundaries.

The critical interval is intentionally unknown until a real MCP session turnover
and a successful post-turnover health probe have both been observed.
"""
from dataclasses import dataclass, field
from datetime import datetime, timezone
import time


def _stamp():
    return datetime.now(timezone.utc).isoformat()


@dataclass
class DeploymentTiming:
    started_monotonic: float = field(default_factory=time.monotonic)
    started_at: str = field(default_factory=_stamp)
    critical_started_monotonic: float | None = None
    critical_started_at: str | None = None
    critical_finished_monotonic: float | None = None
    critical_finished_at: str | None = None
    finished_monotonic: float | None = None
    finished_at: str | None = None
    healthy: bool = False

    def begin_critical(self, *, now=None, at=None):
        if self.critical_started_monotonic is not None:
            raise ValueError("critical interval already started")
        if self.finished_monotonic is not None:
            raise ValueError("deployment already finished")
        start = time.monotonic() if now is None else now
        if start < self.started_monotonic:
            raise ValueError("critical interval precedes deployment start")
        self.critical_started_monotonic = start
        self.critical_started_at = _stamp() if at is None else at

    def confirm_recovered(self, *, healthy, now=None, at=None):
        if not healthy:
            raise ValueError("cannot mark recovery without successful MCP health probe")
        if self.critical_started_monotonic is None or self.critical_finished_monotonic is not None:
            raise ValueError("critical interval not open")
        end = time.monotonic() if now is None else now
        if end < self.critical_started_monotonic:
            raise ValueError("clock moved backwards")
        self.critical_finished_monotonic = end
        self.critical_finished_at = _stamp() if at is None else at
        self.healthy = True

    def finish(self, *, now=None, at=None):
        if self.finished_monotonic is not None:
            raise ValueError("deployment already finished")
        end = time.monotonic() if now is None else now
        if end < self.started_monotonic:
            raise ValueError("clock moved backwards")
        self.finished_monotonic = end
        self.finished_at = _stamp() if at is None else at

    def receipt(self):
        total = (round(self.finished_monotonic - self.started_monotonic, 3)
                 if self.finished_monotonic is not None else None)
        critical = (round(self.critical_finished_monotonic - self.critical_started_monotonic, 3)
                    if self.critical_finished_monotonic is not None and self.healthy else None)
        return {
            "schema": 1,
            "total_seconds": total,
            "critical_seconds": critical,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "critical_started_at": self.critical_started_at,
            "critical_finished_at": self.critical_finished_at,
            "critical_definition": "AgentOps MCP session turnover start to confirmed healthy MCP response",
            "critical_status": "recovered" if critical is not None else "unknown",
        }
