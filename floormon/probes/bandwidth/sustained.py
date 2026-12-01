"""SustainedHighDetector — detect sustained high bandwidth with baseline + hysteresis.

Purpose (AF §5.4, T-11 output 2):
- Track util_pct (or bps) for each (device_id, port) over a rolling window.
- Compute a per-point baseline (rolling average of non-high values).
- Trigger an incident only when util_pct has been above the threshold for
  sustained_sec continuous seconds (not just a single peak).
- Hysteresis: once triggered, incident stays open until util_pct drops
  below (threshold - hysteresis_pct) for cool_sec.
- One incident per (device, port) cause at a time — deduplication enforced.

Event kind: 'high_bandwidth' (AF §5.4).

THRESHOLDS are PLACEHOLDERS until measured on real data.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional


# PLACEHOLDER-THRESHOLD: util% above which the link is considered "high".
DEFAULT_HIGH_THRESHOLD_PCT: float = 80.0

# PLACEHOLDER-THRESHOLD: seconds link must stay above threshold to trigger.
DEFAULT_SUSTAINED_SEC: float = 60.0

# PLACEHOLDER-THRESHOLD: hysteresis band below the threshold to clear incident.
DEFAULT_HYSTERESIS_PCT: float = 10.0

# PLACEHOLDER-THRESHOLD: cooldown seconds after going below (threshold-hysteresis).
DEFAULT_COOL_SEC: float = 60.0

# PLACEHOLDER-THRESHOLD: rolling window for baseline calculation.
DEFAULT_BASELINE_WINDOW_SEC: float = 300.0


@dataclass
class _UtilSample:
    __slots__ = ("ts", "util_pct")
    ts: datetime
    util_pct: float


class SustainedHighDetector:
    """Per-(device, port) sustained-high bandwidth detector.

    Args:
        high_threshold_pct:   PLACEHOLDER-THRESHOLD — util% that is "high".
        sustained_sec:        PLACEHOLDER-THRESHOLD — must be high this long.
        hysteresis_pct:       PLACEHOLDER-THRESHOLD — gap before clearing.
        cool_sec:             PLACEHOLDER-THRESHOLD — cooldown to clear.
        baseline_window_sec:  PLACEHOLDER-THRESHOLD — window for baseline.
        clock:                Injectable UTC clock.
    """

    def __init__(
        self,
        high_threshold_pct: float = DEFAULT_HIGH_THRESHOLD_PCT,
        sustained_sec: float = DEFAULT_SUSTAINED_SEC,
        hysteresis_pct: float = DEFAULT_HYSTERESIS_PCT,
        cool_sec: float = DEFAULT_COOL_SEC,
        baseline_window_sec: float = DEFAULT_BASELINE_WINDOW_SEC,
        clock: Optional[Callable[[], datetime]] = None,
    ) -> None:
        self._high_thr = high_threshold_pct
        self._sustained_sec = sustained_sec
        self._hysteresis_pct = hysteresis_pct
        self._cool_sec = cool_sec
        self._baseline_window_sec = baseline_window_sec
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        # (device_id, port) -> list of UtilSample
        self._samples: dict[tuple[str, str], list[_UtilSample]] = {}
        # (device_id, port) -> UTC when continuous-high period started (None = not high)
        self._high_since: dict[tuple[str, str], Optional[datetime]] = {}
        # (device_id, port) -> UTC when incident was opened (None = no incident)
        self._incident_at: dict[tuple[str, str], Optional[datetime]] = {}
        # (device_id, port) -> UTC when low-enough period started (for cooldown)
        self._low_since: dict[tuple[str, str], Optional[datetime]] = {}

    # ------------------------------------------------------------------
    # Recording
    # ------------------------------------------------------------------

    def record(self, device_id: str, port: str, util_pct: float) -> None:
        """Add one utilisation sample for a (device_id, port)."""
        now = self._clock()
        key = (device_id, port)
        buf = self._samples.setdefault(key, [])
        buf.append(_UtilSample(ts=now, util_pct=util_pct))
        self._evict(key, now)
        self._update_state(key, util_pct, now)

    # ------------------------------------------------------------------
    # Queries
    # ------------------------------------------------------------------

    def is_sustained_high(self, device_id: str, port: str) -> bool:
        """True iff (device_id, port) currently has an open high_bandwidth incident."""
        return self._incident_at.get((device_id, port)) is not None

    def baseline_pct(self, device_id: str, port: str) -> Optional[float]:
        """Rolling average of non-high util_pct values (the baseline)."""
        key = (device_id, port)
        buf = self._samples.get(key, [])
        low_samples = [s.util_pct for s in buf if s.util_pct < self._high_thr]
        if not low_samples:
            return None
        return sum(low_samples) / len(low_samples)

    def current_util_pct(self, device_id: str, port: str) -> Optional[float]:
        """Return most recent util_pct sample, or None."""
        buf = self._samples.get((device_id, port), [])
        return buf[-1].util_pct if buf else None

    # ------------------------------------------------------------------
    # Private
    # ------------------------------------------------------------------

    def _update_state(self, key: tuple[str, str], util_pct: float, now: datetime) -> None:
        clear_threshold = self._high_thr - self._hysteresis_pct

        if util_pct >= self._high_thr:
            # Mark start of high period if not already high
            if self._high_since.get(key) is None:
                self._high_since[key] = now
            self._low_since[key] = None
            # Open incident if sustained long enough
            if self._incident_at.get(key) is None:
                high_start = self._high_since[key]
                if high_start is not None:
                    if (now - high_start).total_seconds() >= self._sustained_sec:
                        self._incident_at[key] = now
        else:
            # Below threshold — reset high_since
            self._high_since[key] = None
            if util_pct < clear_threshold:
                # Potentially clearing the incident
                if self._low_since.get(key) is None:
                    self._low_since[key] = now
                incident_open = self._incident_at.get(key)
                if incident_open is not None:
                    low_start = self._low_since[key]
                    if low_start is not None:
                        if (now - low_start).total_seconds() >= self._cool_sec:
                            self._incident_at[key] = None
                            self._low_since[key] = None
            else:
                # Above clear threshold but below high threshold (hysteresis zone)
                self._low_since[key] = None

    def _evict(self, key: tuple[str, str], now: datetime) -> None:
        buf = self._samples.get(key)
        if not buf:
            return
        cutoff = now - timedelta(seconds=self._baseline_window_sec)
        self._samples[key] = [s for s in buf if s.ts >= cutoff]
