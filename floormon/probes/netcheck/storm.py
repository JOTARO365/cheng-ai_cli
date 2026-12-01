"""StormDetector — detect broadcast storm / loop from mass simultaneous failures.

Purpose (AF §5.4, T-10 output 4):
- Watch the RATIO of devices that failed within a short window.
- If >= storm_ratio of tracked devices fail within window_sec, we suspect
  a loop or broadcast storm rather than individual outages.
- Emits 'loop_suspected' kind (AF §5.4).

IMPORTANT: This detector reads probe results only.  It NEVER issues any
write, port-change, or switch-configuration command.  Tests verify this.

THRESHOLDS are PLACEHOLDERS until measured on real data.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Callable, Optional


# PLACEHOLDER-THRESHOLD: fraction of devices that must fail to suspect storm.
DEFAULT_STORM_RATIO: float = 0.5

# PLACEHOLDER-THRESHOLD: window in which simultaneous failures are counted.
DEFAULT_WINDOW_SEC: float = 30.0

# PLACEHOLDER-THRESHOLD: minimum devices tracked before storm logic fires.
MIN_DEVICES_FOR_STORM: int = 3


class StormDetector:
    """Detect broadcast storm / loop from simultaneous multi-device failures.

    Args:
        storm_ratio:  Fraction of tracked devices that must fail.
        window_sec:   Window (seconds) in which failures are considered simultaneous.
        min_devices:  Minimum devices required before storm logic is active.
        clock:        Injectable UTC clock.
    """

    def __init__(
        self,
        storm_ratio: float = DEFAULT_STORM_RATIO,
        window_sec: float = DEFAULT_WINDOW_SEC,
        min_devices: int = MIN_DEVICES_FOR_STORM,
        clock: Optional[Callable[[], datetime]] = None,
    ) -> None:
        self._storm_ratio = storm_ratio
        self._window_sec = window_sec
        self._min_devices = min_devices
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        # device_id -> UTC of last FAIL probe
        self._last_fail: dict[str, datetime] = {}
        # all device IDs we have ever seen
        self._known: set[str] = set()

    # ------------------------------------------------------------------
    # Recording
    # ------------------------------------------------------------------

    def record(self, device_id: str, ok: bool) -> None:
        """Feed one probe result."""
        now = self._clock()
        self._known.add(device_id)
        if not ok:
            self._last_fail[device_id] = now

    # ------------------------------------------------------------------
    # Queries
    # ------------------------------------------------------------------

    def is_storm_suspected(self) -> bool:
        """True iff simultaneous failure ratio exceeds the threshold.

        Returns False when too few devices are tracked (min_devices check).
        """
        if len(self._known) < self._min_devices:
            return False
        now = self._clock()
        cutoff = now - timedelta(seconds=self._window_sec)
        recent_fail_count = sum(
            1 for ts in self._last_fail.values() if ts >= cutoff
        )
        ratio = recent_fail_count / len(self._known)
        return ratio >= self._storm_ratio

    def recent_fail_ratio(self) -> float:
        """Return current recent-fail ratio (0.0–1.0) for diagnostics."""
        if not self._known:
            return 0.0
        now = self._clock()
        cutoff = now - timedelta(seconds=self._window_sec)
        recent_fail_count = sum(
            1 for ts in self._last_fail.values() if ts >= cutoff
        )
        return recent_fail_count / len(self._known)

    def tracked_count(self) -> int:
        return len(self._known)
