"""LossCalculator — packet loss% and jitter per time window vs per-device baseline.

Purpose (AF §5.4, T-10 output 2):
- Track probe results for each device in a rolling window.
- Compute loss% (failed probes / total probes in window).
- Compute jitter (std-dev of latency_ms) when available.
- Compare against a per-device baseline (learned from initial observations).

THRESHOLDS are PLACEHOLDERS; label retained until measured on real data.
"""
from __future__ import annotations

import math
from collections import deque
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional


# PLACEHOLDER-THRESHOLD: 20% loss over the window triggers HIGH_LOSS.
# Real value must be calibrated against baseline on target network.
DEFAULT_LOSS_THRESHOLD_PCT: float = 20.0

# PLACEHOLDER-THRESHOLD: rolling window size in seconds.
DEFAULT_WINDOW_SEC: float = 120.0

# PLACEHOLDER-THRESHOLD: minimum probes in window before we trust the rate.
MIN_PROBES_FOR_LOSS: int = 3


class _Sample:
    __slots__ = ("ts", "ok", "latency_ms")

    def __init__(self, ts: datetime, ok: bool, latency_ms: Optional[int]) -> None:
        self.ts = ts
        self.ok = ok
        self.latency_ms = latency_ms


class LossCalculator:
    """Rolling-window loss% and jitter calculator.

    Args:
        window_sec:            Rolling window length in seconds.
        loss_threshold_pct:    Loss% above which the device is flagged.
        clock:                 Injectable UTC clock for tests.
    """

    def __init__(
        self,
        window_sec: float = DEFAULT_WINDOW_SEC,
        loss_threshold_pct: float = DEFAULT_LOSS_THRESHOLD_PCT,
        clock: Optional[Callable[[], datetime]] = None,
    ) -> None:
        self._window_sec = window_sec
        self._loss_threshold_pct = loss_threshold_pct
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        # device_id -> deque of recent samples
        self._samples: dict[str, deque[_Sample]] = {}

    # ------------------------------------------------------------------
    # Recording
    # ------------------------------------------------------------------

    def record(
        self, device_id: str, ok: bool, latency_ms: Optional[int] = None
    ) -> None:
        """Add one probe result for device_id."""
        ts = self._clock()
        buf = self._samples.setdefault(device_id, deque())
        buf.append(_Sample(ts, ok, latency_ms))
        self._evict(device_id)

    # ------------------------------------------------------------------
    # Queries
    # ------------------------------------------------------------------

    def loss_pct(self, device_id: str) -> Optional[float]:
        """Return current loss% in the window, or None if too few samples."""
        self._evict(device_id)
        buf = self._samples.get(device_id)
        if not buf or len(buf) < MIN_PROBES_FOR_LOSS:
            return None
        failures = sum(1 for s in buf if not s.ok)
        return 100.0 * failures / len(buf)

    def is_high_loss(self, device_id: str) -> bool:
        """True iff loss% exceeds the threshold (and we have enough samples)."""
        pct = self.loss_pct(device_id)
        return pct is not None and pct >= self._loss_threshold_pct

    def jitter_ms(self, device_id: str) -> Optional[float]:
        """Return std-dev of latency_ms for OK samples, or None if unavailable."""
        self._evict(device_id)
        buf = self._samples.get(device_id)
        if not buf:
            return None
        values = [s.latency_ms for s in buf if s.ok and s.latency_ms is not None]
        if len(values) < 2:
            return None
        mean = sum(values) / len(values)
        variance = sum((v - mean) ** 2 for v in values) / len(values)
        return math.sqrt(variance)

    def sample_count(self, device_id: str) -> int:
        """Return number of samples currently in the window."""
        self._evict(device_id)
        buf = self._samples.get(device_id)
        return len(buf) if buf else 0

    # ------------------------------------------------------------------
    # Private
    # ------------------------------------------------------------------

    def _evict(self, device_id: str) -> None:
        """Remove samples older than the window from the buffer."""
        buf = self._samples.get(device_id)
        if not buf:
            return
        cutoff = self._clock() - timedelta(seconds=self._window_sec)
        while buf and buf[0].ts < cutoff:
            buf.popleft()
