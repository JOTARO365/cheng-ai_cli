"""PortEventBuffer — optional SNMP/syslog port event data (MAC flap, broadcast, STP).

Purpose (AF §5.4, T-10 output 5):
- Collect structured port events from managed switches when available.
- In SimProbe mode this buffer is populated via inject_event().
- Read-only: consuming events never issues write/port-change commands.

Port event kinds recognised:
  mac_flap     — same MAC seen on multiple ports (loop indicator)
  stp_change   — STP topology change (loop indicator)
  broadcast_hi — broadcast counter spike (storm indicator)

This module deliberately has no SNMP client code — the SimProbe in lab mode
calls inject_event() with synthetic data, while the real SNMP collector
(out of T-10 scope) would call the same inject_event() interface.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional


PORT_EVENT_KINDS = frozenset({"mac_flap", "stp_change", "broadcast_hi"})

# PLACEHOLDER-THRESHOLD: how long port events are retained.
DEFAULT_RETENTION_SEC: float = 300.0


@dataclass
class PortEvent:
    """One structured port event from a switch."""
    kind: str            # mac_flap | stp_change | broadcast_hi
    device_id: str       # switch device_id
    port: Optional[str]  # e.g. "GigabitEthernet0/1"; None if unknown
    ts: datetime
    detail: dict = field(default_factory=dict)


class PortEventBuffer:
    """Buffer of recent port events from managed switches.

    Read-only: no method in this class issues network write commands.

    Args:
        retention_sec:  How long to retain events before eviction.
        clock:          Injectable UTC clock for tests.
    """

    def __init__(
        self,
        retention_sec: float = DEFAULT_RETENTION_SEC,
        clock: Optional[Callable[[], datetime]] = None,
    ) -> None:
        self._retention_sec = retention_sec
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._events: list[PortEvent] = []

    # ------------------------------------------------------------------
    # Injecting events (called by SNMP collector or SimProbe)
    # ------------------------------------------------------------------

    def inject_event(
        self,
        kind: str,
        device_id: str,
        port: Optional[str] = None,
        detail: Optional[dict] = None,
        ts: Optional[datetime] = None,
    ) -> None:
        """Add a port event.  Raises ValueError for unknown kind."""
        if kind not in PORT_EVENT_KINDS:
            raise ValueError(f"Unknown port event kind {kind!r}")
        event = PortEvent(
            kind=kind,
            device_id=device_id,
            port=port,
            ts=ts if ts is not None else self._clock(),
            detail=detail or {},
        )
        self._events.append(event)
        self._evict()

    # ------------------------------------------------------------------
    # Queries (read-only)
    # ------------------------------------------------------------------

    def recent_events(
        self,
        kind: Optional[str] = None,
        device_id: Optional[str] = None,
    ) -> list[PortEvent]:
        """Return retained events, optionally filtered by kind and/or device."""
        self._evict()
        result = self._events
        if kind is not None:
            result = [e for e in result if e.kind == kind]
        if device_id is not None:
            result = [e for e in result if e.device_id == device_id]
        return list(result)

    def has_mac_flap(self, device_id: Optional[str] = None) -> bool:
        return bool(self.recent_events("mac_flap", device_id))

    def has_stp_change(self, device_id: Optional[str] = None) -> bool:
        return bool(self.recent_events("stp_change", device_id))

    # ------------------------------------------------------------------
    # Private
    # ------------------------------------------------------------------

    def _evict(self) -> None:
        cutoff = self._clock() - timedelta(seconds=self._retention_sec)
        self._events = [e for e in self._events if e.ts >= cutoff]
