"""Shared types: Status, ProbeResult, Probe.

Design decisions (AF §5.1–§5.2):
- Status enum matches the four states defined in §5.1 with explicit severity.
  Room status = worst of its critical devices.
- ProbeResult is intentionally a plain dataclass (no ORM) — simple, testable,
  serialisable. ts is always timezone-aware UTC (from the injected clock or
  datetime.now(timezone.utc)).
- Probe is a Protocol so both SimProbe and RealProbe satisfy it without
  inheriting from a common base class (structural typing).
  Contract: check(device_id) never raises; return ProbeResult with ok=False
  and an informative detail on any error.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Optional, Protocol, runtime_checkable


class Status(str, Enum):
    """Network/device status values ordered by severity (AF §5.1)."""

    OK = "OK"
    WARN = "WARN"
    DOWN = "DOWN"
    UNKNOWN = "UNKNOWN"

    # Severity order: DOWN > WARN > UNKNOWN > OK (§5.1)
    _SEVERITY: dict  # type: ignore[assignment]  # filled after class body

    def severity(self) -> int:
        return _SEVERITY_MAP[self]

    def __lt__(self, other: "Status") -> bool:  # type: ignore[override]
        return self.severity() < other.severity()

    def __le__(self, other: "Status") -> bool:  # type: ignore[override]
        return self.severity() <= other.severity()

    def __gt__(self, other: "Status") -> bool:  # type: ignore[override]
        return self.severity() > other.severity()

    def __ge__(self, other: "Status") -> bool:  # type: ignore[override]
        return self.severity() >= other.severity()

    @staticmethod
    def worst(statuses: list["Status"]) -> "Status":
        """Return the most severe status from a list (§5.1 room aggregation)."""
        if not statuses:
            return Status.UNKNOWN
        return max(statuses, key=lambda s: s.severity())


# Severity map (DOWN > WARN > UNKNOWN > OK — §5.1)
_SEVERITY_MAP: dict[Status, int] = {
    Status.OK: 0,
    Status.UNKNOWN: 1,
    Status.WARN: 2,
    Status.DOWN: 3,
}


@dataclass
class ProbeResult:
    """Result returned by any probe implementation.

    Fields match AF §5.2:
      ok          — True iff the target responded correctly
      detail      — human-readable note (error message, latency string, etc.)
      ts          — UTC timestamp from the probe's clock
      latency_ms  — round-trip time in milliseconds; None when not applicable
    """

    ok: bool
    detail: str
    ts: datetime
    latency_ms: Optional[int] = None

    def status(self) -> Status:
        """Derive the two-state status from ok.

        Returns OK or DOWN only.  WARN/UNKNOWN are determined by higher-level
        logic (consecutive-fail counters live in the collector runner, not here).
        """
        return Status.OK if self.ok else Status.DOWN


@runtime_checkable
class Probe(Protocol):
    """Interface that every probe type must satisfy (AF §5.2).

    check(device_id) -> ProbeResult
      device_id  — the logical key from floor.json / fm_device.
                   Resolution of device_id → IP happens at the collector
                   runner level (T-07/T-89), not here (A-67).
      Returns ProbeResult.  MUST NOT raise.
    """

    def check(self, device_id: str) -> ProbeResult:
        ...
