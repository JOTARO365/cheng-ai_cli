"""SeenTracker — tracks last_seen timestamps per device.

Purpose (AF §5.4, T-10 output 1):
- Distinguish devices that have NEVER been seen from those seen then gone.
- 'never_seen' devices are NEVER reported as lost (that belongs to T-90/S27).
- Provides last_seen for use in flapping and loss rules.

Design decisions:
- Pure in-memory; no DB dependency. The caller (AnomalyDetector) owns
  persistence if needed.  T-10 is stateless across restarts — hysteresis
  windows are short enough that re-learning is acceptable.
- Injectable clock for deterministic tests.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Callable, Optional


class SeenTracker:
    """Record when each device was last seen responding OK.

    Args:
        clock: callable returning current UTC datetime (inject in tests).
    """

    def __init__(
        self,
        clock: Optional[Callable[[], datetime]] = None,
    ) -> None:
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        # device_id -> UTC datetime of last OK probe
        self._last_seen: dict[str, datetime] = {}

    # ------------------------------------------------------------------
    # Recording results
    # ------------------------------------------------------------------

    def record(self, device_id: str, ok: bool) -> None:
        """Update tracking for one probe result.

        Only OK results advance last_seen; failures leave the previous
        timestamp intact so we can compute how long a device has been down.
        """
        if ok:
            self._last_seen[device_id] = self._clock()

    # ------------------------------------------------------------------
    # Queries
    # ------------------------------------------------------------------

    def last_seen(self, device_id: str) -> Optional[datetime]:
        """Return UTC datetime of last OK probe, or None if never seen."""
        return self._last_seen.get(device_id)

    def never_seen(self, device_id: str) -> bool:
        """True iff we have never received an OK probe for this device.

        IMPORTANT: never-seen devices must NOT be reported as 'device_lost'
        — that logic belongs to T-90.  Callers must skip lost-reporting
        for never_seen devices.
        """
        return device_id not in self._last_seen

    def seen_device_ids(self) -> set[str]:
        """Return all device IDs that have been seen at least once."""
        return set(self._last_seen.keys())

    def seconds_since_seen(self, device_id: str) -> Optional[float]:
        """Return seconds elapsed since last OK, or None if never seen."""
        ts = self._last_seen.get(device_id)
        if ts is None:
            return None
        return (self._clock() - ts).total_seconds()
