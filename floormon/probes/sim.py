"""SimProbe — simulated probe for lab scenarios and tests.

Design (AF §5.2, pattern from collectors/eventlog.py SimulatedEventSource):
- Each device_id has a timeline: a list of bool (True=ok, False=fail).
  check() advances the index on each call and wraps around when exhausted.
- Manual overrides (mark_down / mark_up) take priority over the timeline.
  mark_up() removes the override and resumes timeline play.
- Injectable clock (Callable[[], datetime]) so tests never sleep.
  Default: datetime.now(UTC).
- Unknown device_id: return ok=True, detail="sim-unknown-device".
  (Fail-open: absence of a scenario entry ≠ device is down.)
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Callable, Optional

from floormon.probes.base import ProbeResult


class SimProbe:
    """Simulated probe driven by per-device timelines and manual overrides.

    Args:
        timelines:  dict[device_id, list[bool]] — per-device ok/fail sequence.
                    None → all unknown devices default to ok=True.
        clock:      callable that returns the current datetime (UTC).
                    Inject a fixed clock in tests to avoid real time.
        overrides:  initial override map; usually None (overrides start empty).
    """

    def __init__(
        self,
        timelines: Optional[dict[str, list[bool]]] = None,
        clock: Optional[Callable[[], datetime]] = None,
        overrides: Optional[dict[str, bool]] = None,
    ) -> None:
        # Copy so callers can't mutate our internals
        self._timelines: dict[str, list[bool]] = dict(timelines or {})
        # Clock defaults to real UTC; tests inject a fixed/mock callable
        self._clock: Callable[[], datetime] = clock or (
            lambda: datetime.now(timezone.utc)
        )
        # Overrides are keyed device_id → ok (False = DOWN, True = UP)
        self._overrides: dict[str, bool] = dict(overrides or {})
        # Per-device next-index for timeline playback
        self._indices: dict[str, int] = {}

    # ------------------------------------------------------------------
    # Manual control — used by the lab CLI and scenario runner
    # ------------------------------------------------------------------

    def mark_down(self, device_id: str) -> None:
        """Force device to DOWN regardless of timeline."""
        self._overrides[device_id] = False

    def mark_up(self, device_id: str) -> None:
        """Remove override and let device resume its timeline (or default ok)."""
        self._overrides.pop(device_id, None)

    def set_timeline(self, device_id: str, timeline: list[bool]) -> None:
        """Replace or add a per-device timeline at runtime."""
        if not timeline:
            raise ValueError(f"timeline for {device_id!r} must not be empty")
        self._timelines[device_id] = timeline
        # Reset index so it starts from the beginning of the new timeline
        self._indices.pop(device_id, None)

    # ------------------------------------------------------------------
    # Probe interface (AF §5.2)
    # ------------------------------------------------------------------

    def check(self, device_id: str) -> ProbeResult:
        """Return next simulated result for device_id.  Never raises."""
        ts = self._clock()

        # Manual overrides take priority over timelines
        if device_id in self._overrides:
            ok = self._overrides[device_id]
            detail = f"sim-override-{'up' if ok else 'down'}"
            return ProbeResult(ok=ok, detail=detail, ts=ts)

        # Timeline-based result
        timeline = self._timelines.get(device_id)
        if timeline is None:
            # Device not in scenario — treat as ok (fail-open)
            return ProbeResult(ok=True, detail="sim-unknown-device", ts=ts)

        idx = self._indices.get(device_id, 0)
        ok = bool(timeline[idx % len(timeline)])
        self._indices[device_id] = idx + 1
        detail = "sim-timeline-ok" if ok else "sim-timeline-fail"
        return ProbeResult(ok=ok, detail=detail, ts=ts)
