"""FlappingCounter — count state transitions; hysteresis prevents brief flaps.

Purpose (AF §5.4, T-10 output 3):
- Track OK/FAIL transitions per device.
- Hysteresis: a device must transition N times within window_sec before
  the incident is opened.  A single brief blip is absorbed.
- Once an incident is raised, further transitions are ignored until the
  device has been stable (all OK) for cool_sec.

THRESHOLDS are PLACEHOLDERS until measured on real data.
"""
from __future__ import annotations

from collections import deque
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional


# PLACEHOLDER-THRESHOLD: transitions in the window to call it flapping.
DEFAULT_FLAP_COUNT: int = 3

# PLACEHOLDER-THRESHOLD: window in which transitions are counted (seconds).
DEFAULT_WINDOW_SEC: float = 120.0

# PLACEHOLDER-THRESHOLD: cooldown after declaring an incident (seconds).
# Device must stay up this long before the flap counter resets.
DEFAULT_COOL_SEC: float = 180.0


class FlappingCounter:
    """Counts OK↔FAIL transitions; emits flapping signal after threshold.

    Args:
        flap_count:   Minimum transitions before flagging.
        window_sec:   Rolling window for counting transitions.
        cool_sec:     Stable period required to reset the counter.
        clock:        Injectable UTC clock.
    """

    def __init__(
        self,
        flap_count: int = DEFAULT_FLAP_COUNT,
        window_sec: float = DEFAULT_WINDOW_SEC,
        cool_sec: float = DEFAULT_COOL_SEC,
        clock: Optional[Callable[[], datetime]] = None,
    ) -> None:
        self._flap_count = flap_count
        self._window_sec = window_sec
        self._cool_sec = cool_sec
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        # device_id -> deque of transition timestamps
        self._transitions: dict[str, deque[datetime]] = {}
        # device_id -> last-known ok state (None = never seen)
        self._last_ok: dict[str, Optional[bool]] = {}
        # device_id -> UTC time when incident was raised (None = not raised)
        self._incident_raised_at: dict[str, Optional[datetime]] = {}
        # device_id -> UTC time of last OK (for cooldown)
        self._last_ok_ts: dict[str, Optional[datetime]] = {}

    # ------------------------------------------------------------------
    # Recording
    # ------------------------------------------------------------------

    def record(self, device_id: str, ok: bool) -> None:
        """Feed one probe result.  Call before querying is_flapping()."""
        now = self._clock()
        prev = self._last_ok.get(device_id)

        # Detect state change (transition)
        if prev is not None and ok != prev:
            buf = self._transitions.setdefault(device_id, deque())
            buf.append(now)
            self._evict(device_id, now)

        self._last_ok[device_id] = ok
        if ok:
            self._last_ok_ts[device_id] = now

        # Reset incident + counter if device has been stable long enough
        raised_at = self._incident_raised_at.get(device_id)
        if raised_at is not None:
            last_ok_ts = self._last_ok_ts.get(device_id)
            if last_ok_ts is not None and ok:
                stable_secs = (now - last_ok_ts).total_seconds()
                # Only reset when we have been continuously OK for cool_sec
                # (approximate: last_ok_ts advances each OK tick)
                if stable_secs <= 0:
                    # This is the first OK after the incident — start cooldown
                    pass
                elif (now - raised_at).total_seconds() >= self._cool_sec:
                    # Cooldown elapsed: clear incident + transitions
                    self._incident_raised_at[device_id] = None
                    buf = self._transitions.get(device_id)
                    if buf:
                        buf.clear()

    # ------------------------------------------------------------------
    # Queries
    # ------------------------------------------------------------------

    def is_flapping(self, device_id: str) -> bool:
        """True iff the device is currently considered to be flapping."""
        now = self._clock()
        self._evict(device_id, now)
        buf = self._transitions.get(device_id)
        count = len(buf) if buf else 0
        if count >= self._flap_count:
            # Raise (or keep) the incident
            if self._incident_raised_at.get(device_id) is None:
                self._incident_raised_at[device_id] = now
            return True
        return self._incident_raised_at.get(device_id) is not None

    def transition_count(self, device_id: str) -> int:
        """Return number of transitions currently in the window."""
        now = self._clock()
        self._evict(device_id, now)
        buf = self._transitions.get(device_id)
        return len(buf) if buf else 0

    # ------------------------------------------------------------------
    # Private
    # ------------------------------------------------------------------

    def _evict(self, device_id: str, now: datetime) -> None:
        buf = self._transitions.get(device_id)
        if not buf:
            return
        cutoff = now - timedelta(seconds=self._window_sec)
        while buf and buf[0] < cutoff:
            buf.popleft()
