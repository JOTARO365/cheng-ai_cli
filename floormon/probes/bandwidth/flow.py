"""FlowSampler — optional top-talkers from simulated sFlow/NetFlow records.

Purpose (AF §5.4, T-11 output 3):
- Collect flow summaries (source/destination device_ids, bytes transferred).
- Compute top N talkers by bytes in a rolling window.
- NO packet payloads are stored — only device_ids, port references, and
  byte counts are retained.  Tests verify no payload fields are stored.

SimProbe mode: inject_flow() is called by the test/lab with synthetic data.
Real collector: a future SNMP/flow exporter would call the same inject_flow().

This module is intentionally payload-free:
  - No IP addresses stored (only device_id references from floor.json)
  - No ports/protocols stored
  - No packet content stored

THRESHOLDS are PLACEHOLDERS until measured on real data.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional

# PLACEHOLDER-THRESHOLD: rolling window for top-talker aggregation (seconds).
DEFAULT_FLOW_WINDOW_SEC: float = 300.0

# Fields stored per flow record — this list is the payload-free contract.
# Tests verify that no other fields appear in FlowRecord.
_ALLOWED_FLOW_FIELDS = frozenset({
    "src_device_id",
    "dst_device_id",
    "bytes_transferred",
    "ts",
})


@dataclass
class FlowRecord:
    """One simulated flow summary.

    Only device_ids and byte counts are stored — no packet payload,
    no IP addresses, no port numbers, no protocol identifiers.
    """
    src_device_id: str         # source device (from floor.json)
    dst_device_id: str         # destination device (from floor.json)
    bytes_transferred: int     # total bytes in this flow sample
    ts: datetime               # when the flow record was collected


class FlowSampler:
    """Collect flow records; compute top-talker rankings.

    Args:
        window_sec:  PLACEHOLDER-THRESHOLD rolling window for aggregation.
        clock:       Injectable UTC clock for tests.
    """

    def __init__(
        self,
        window_sec: float = DEFAULT_FLOW_WINDOW_SEC,
        clock: Optional[Callable[[], datetime]] = None,
    ) -> None:
        self._window_sec = window_sec
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._records: list[FlowRecord] = []

    # ------------------------------------------------------------------
    # Injecting flow records (SimProbe / real collector interface)
    # ------------------------------------------------------------------

    def inject_flow(
        self,
        src_device_id: str,
        dst_device_id: str,
        bytes_transferred: int,
        ts: Optional[datetime] = None,
    ) -> None:
        """Add a flow summary record.

        Only the fields listed in _ALLOWED_FLOW_FIELDS are stored.
        No IP, port, protocol, or packet payload data is accepted.
        """
        record = FlowRecord(
            src_device_id=src_device_id,
            dst_device_id=dst_device_id,
            bytes_transferred=bytes_transferred,
            ts=ts if ts is not None else self._clock(),
        )
        self._records.append(record)
        self._evict()

    # ------------------------------------------------------------------
    # Queries (read-only)
    # ------------------------------------------------------------------

    def top_talkers(self, n: int = 5) -> list[tuple[str, int]]:
        """Return top N source devices by bytes in the window.

        Returns list of (device_id, total_bytes) sorted descending.
        """
        self._evict()
        totals: dict[str, int] = {}
        for r in self._records:
            totals[r.src_device_id] = totals.get(r.src_device_id, 0) + r.bytes_transferred
        ranked = sorted(totals.items(), key=lambda x: x[1], reverse=True)
        return ranked[:n]

    def total_bytes_for(self, device_id: str) -> int:
        """Return total bytes sent by device_id in the current window."""
        self._evict()
        return sum(r.bytes_transferred for r in self._records
                   if r.src_device_id == device_id)

    def record_count(self) -> int:
        self._evict()
        return len(self._records)

    # ------------------------------------------------------------------
    # Private
    # ------------------------------------------------------------------

    def _evict(self) -> None:
        cutoff = self._clock() - timedelta(seconds=self._window_sec)
        self._records = [r for r in self._records if r.ts >= cutoff]
