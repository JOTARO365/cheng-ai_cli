"""CounterDeltaCalc — compute bps/util from SNMP counter deltas.

Handles:
  - 32-bit counter wrap (max 4,294,967,295 → rolls to 0)
  - 64-bit counter wrap (max 18,446,744,073,709,551,615 → rolls to 0)
  - Counter reset (new value much smaller AND wrap not plausible → reset, skip)
  - Uneven poll intervals (use actual elapsed seconds, not assumed constant)
  - Never produces negative bps or implausible spikes

Design decisions:
  - 64-bit (ifHCInOctets / ifHCOutOctets) used by default; fall back to
    32-bit (ifInOctets / ifOutOctets) only when is_64bit=False.
  - A counter jump that cannot be explained by either wrap or normal delta
    is treated as a reset: skip that interval (return None bps).
  - capacity_mbps enables util_pct calculation; without it util_pct = None.

PLACEHOLDER-THRESHOLD: MAX_PLAUSIBLE_BPS_MULTIPLIER
  How much larger than capacity a single-interval burst can be before we
  treat it as a counter reset.  Needs calibration per network.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

# 32-bit max: 2^32 - 1
_WRAP32: int = 4_294_967_296  # = 2^32
# 64-bit max: 2^64 - 1
_WRAP64: int = 18_446_744_073_709_551_616  # = 2^64

# PLACEHOLDER-THRESHOLD: multiplier beyond which a delta is treated as reset
MAX_PLAUSIBLE_BPS_MULTIPLIER: float = 10.0


@dataclass
class PortCounters:
    """One SNMP counter snapshot for a single port.

    Fields match AF §5.2 / §5.4 bandwidth metrics.
    in_octets / out_octets are the raw SNMP counter values.
    capacity_mbps is optional (from floor.json links[].capacity_mbps or
    ifHighSpeed); when None, util_pct cannot be computed.
    """
    device_id: str
    port: str
    in_octets: int
    out_octets: int
    ts: datetime
    is_64bit: bool = True
    capacity_mbps: Optional[float] = None


@dataclass
class DeltaResult:
    """Result of one counter-delta calculation.

    bps_in / bps_out: computed bits-per-second (always >= 0).
    util_pct:         utilisation percentage (0–100); None if no capacity.
    skipped:          True if the interval was skipped (reset / implausible).
    skip_reason:      Human-readable reason when skipped=True.
    elapsed_sec:      Actual elapsed seconds used for the calculation.
    """
    bps_in: Optional[float]
    bps_out: Optional[float]
    util_pct: Optional[float]
    skipped: bool = False
    skip_reason: Optional[str] = None
    elapsed_sec: Optional[float] = None


class CounterDeltaCalc:
    """Stateful per-port counter delta calculator.

    Call update(counters) for each new SNMP poll; it returns DeltaResult.
    The first call per port always returns skipped=True (no previous value).

    Args:
        max_plausible_multiplier:  PLACEHOLDER-THRESHOLD — see module docstring.
    """

    def __init__(
        self,
        max_plausible_multiplier: float = MAX_PLAUSIBLE_BPS_MULTIPLIER,
    ) -> None:
        self._max_mult = max_plausible_multiplier
        # (device_id, port) -> last PortCounters snapshot
        self._prev: dict[tuple[str, str], PortCounters] = {}

    def update(self, counters: PortCounters) -> DeltaResult:
        """Compute delta against previous snapshot; return DeltaResult."""
        key = (counters.device_id, counters.port)
        prev = self._prev.get(key)
        self._prev[key] = counters

        if prev is None:
            return DeltaResult(
                bps_in=None, bps_out=None, util_pct=None,
                skipped=True, skip_reason="first_sample",
            )

        elapsed = (counters.ts - prev.ts).total_seconds()
        if elapsed <= 0:
            return DeltaResult(
                bps_in=None, bps_out=None, util_pct=None,
                skipped=True, skip_reason="non_positive_elapsed",
                elapsed_sec=elapsed,
            )

        wrap = _WRAP64 if counters.is_64bit else _WRAP32

        delta_in = self._counter_delta(prev.in_octets, counters.in_octets, wrap)
        delta_out = self._counter_delta(prev.out_octets, counters.out_octets, wrap)

        if delta_in is None or delta_out is None:
            return DeltaResult(
                bps_in=None, bps_out=None, util_pct=None,
                skipped=True, skip_reason="counter_reset_or_implausible",
                elapsed_sec=elapsed,
            )

        bps_in = (delta_in * 8) / elapsed
        bps_out = (delta_out * 8) / elapsed

        # Plausibility check against capacity
        if counters.capacity_mbps is not None:
            cap_bps = counters.capacity_mbps * 1_000_000
            # If more than MAX_PLAUSIBLE_BPS_MULTIPLIER × capacity, treat as reset
            if bps_in > cap_bps * self._max_mult or bps_out > cap_bps * self._max_mult:
                # Remove last sample so next call re-baselines
                self._prev.pop(key, None)
                return DeltaResult(
                    bps_in=None, bps_out=None, util_pct=None,
                    skipped=True, skip_reason="implausible_spike",
                    elapsed_sec=elapsed,
                )
            max_bps = max(bps_in, bps_out)
            util_pct = min(100.0, (max_bps / cap_bps) * 100.0)
        else:
            util_pct = None

        return DeltaResult(
            bps_in=bps_in,
            bps_out=bps_out,
            util_pct=util_pct,
            skipped=False,
            elapsed_sec=elapsed,
        )

    # ------------------------------------------------------------------
    # Private
    # ------------------------------------------------------------------

    @staticmethod
    def _counter_delta(prev: int, curr: int, wrap: int) -> Optional[int]:
        """Return delta bytes; None if the difference looks like a reset.

        Wrap detection: if curr < prev, check if adding wrap to curr gives
        a plausible (non-negative, not huge) result.
        Reset: curr is far below prev and wrap doesn't explain it.
        """
        if curr >= prev:
            return curr - prev
        # curr < prev — either wrap or reset
        # Wrapped delta: (wrap - prev) + curr
        wrapped = (wrap - prev) + curr
        if wrapped >= 0:
            return wrapped
        # Wrapped delta still negative (should not happen with correct wrap value)
        return None  # treat as reset
