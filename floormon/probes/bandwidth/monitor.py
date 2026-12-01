"""BandwidthMonitor — orchestrator; produces BandwidthEvent and link_util data.

Purpose (T-11 main entry point):
- Accepts PortCounters updates; computes bps/util via CounterDeltaCalc.
- Feeds util_pct into SustainedHighDetector; emits BandwidthEvent on new incidents.
- Provides link_util snapshot values for the viewer (data only, no UI here).
- Integrates FlowSampler for top-talker data (optional).
- One incident per (device, port) cause — deduplication enforced.
- Read-only: no write/port-change commands ever issued.

Event kind: 'high_bandwidth' (AF §5.4).
Output is plain data; wiring to bus/analyzer is at Gate B.

THRESHOLDS are PLACEHOLDERS until measured on real data.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable, Optional

from floormon.probes.bandwidth.counter import CounterDeltaCalc, PortCounters
from floormon.probes.bandwidth.sustained import SustainedHighDetector
from floormon.probes.bandwidth.flow import FlowSampler


@dataclass
class BandwidthEvent:
    """Plain-data output from BandwidthMonitor (matches AF §5.4 event schema).

    kind:       'high_bandwidth'
    device_id:  primary device
    port:       port identifier on the device
    util_pct:   current utilisation percentage at time of incident
    top_talker: device_id responsible for most traffic (from FlowSampler), or None
    detail:     additional metrics
    ts:         UTC timestamp when incident was raised
    """
    kind: str
    device_id: str
    port: str
    util_pct: Optional[float]
    top_talker: Optional[str] = None
    affected: list[str] = field(default_factory=list)
    detail: dict = field(default_factory=dict)
    ts: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


@dataclass
class LinkUtilSnapshot:
    """link_util value for the viewer snapshot (data only, no UI).

    Matches the viewer snapshot contract: device_id + port + util_pct + colour.
    Colour levels: 'ok' (<60%), 'warn' (60-80%), 'high' (>80%).

    PLACEHOLDER-THRESHOLD: colour boundaries are placeholders.
    """
    device_id: str
    port: str
    util_pct: Optional[float]
    colour: str  # 'ok' | 'warn' | 'high' | 'unknown'

    @staticmethod
    def colour_for(util_pct: Optional[float]) -> str:
        """Return colour level for a given util_pct.

        PLACEHOLDER-THRESHOLD: 60% and 80% boundaries are placeholders.
        """
        if util_pct is None:
            return "unknown"
        if util_pct >= 80.0:   # PLACEHOLDER-THRESHOLD
            return "high"
        if util_pct >= 60.0:   # PLACEHOLDER-THRESHOLD
            return "warn"
        return "ok"


class BandwidthMonitor:
    """Orchestrate bandwidth monitoring; emit BandwidthEvent on new incidents.

    Args:
        clock:                  Injectable UTC clock.
        high_threshold_pct:     Passed to SustainedHighDetector.
        sustained_sec:          Passed to SustainedHighDetector.
        hysteresis_pct:         Passed to SustainedHighDetector.
        cool_sec:               Passed to SustainedHighDetector.
        baseline_window_sec:    Passed to SustainedHighDetector.
        flow_window_sec:        Passed to FlowSampler.
    """

    def __init__(
        self,
        clock: Optional[Callable[[], datetime]] = None,
        high_threshold_pct: float = 80.0,
        sustained_sec: float = 60.0,
        hysteresis_pct: float = 10.0,
        cool_sec: float = 60.0,
        baseline_window_sec: float = 300.0,
        flow_window_sec: float = 300.0,
    ) -> None:
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._counter_calc = CounterDeltaCalc()
        self._sustained = SustainedHighDetector(
            high_threshold_pct=high_threshold_pct,
            sustained_sec=sustained_sec,
            hysteresis_pct=hysteresis_pct,
            cool_sec=cool_sec,
            baseline_window_sec=baseline_window_sec,
            clock=self._clock,
        )
        self.flow = FlowSampler(window_sec=flow_window_sec, clock=self._clock)
        # Open incident tracking: (device_id, port) -> True
        self._open_incidents: set[tuple[str, str]] = set()

    # ------------------------------------------------------------------
    # Read-only: no write/port-change commands
    # ------------------------------------------------------------------

    def update(self, counters: PortCounters) -> list[BandwidthEvent]:
        """Process one SNMP counter snapshot; return any new BandwidthEvents."""
        result = self._counter_calc.update(counters)
        if result.skipped or result.util_pct is None:
            return []

        self._sustained.record(counters.device_id, counters.port, result.util_pct)
        key = (counters.device_id, counters.port)

        events: list[BandwidthEvent] = []
        is_high = self._sustained.is_sustained_high(counters.device_id, counters.port)

        if is_high:
            if key not in self._open_incidents:
                self._open_incidents.add(key)
                # Identify top talker from flow data
                talkers = self.flow.top_talkers(1)
                top_talker = talkers[0][0] if talkers else None
                baseline = self._sustained.baseline_pct(counters.device_id, counters.port)
                events.append(BandwidthEvent(
                    kind="high_bandwidth",
                    device_id=counters.device_id,
                    port=counters.port,
                    util_pct=result.util_pct,
                    top_talker=top_talker,
                    affected=[counters.device_id],
                    detail={
                        "bps_in": result.bps_in,
                        "bps_out": result.bps_out,
                        "baseline_pct": baseline,
                        "elapsed_sec": result.elapsed_sec,
                        # PLACEHOLDER-THRESHOLD label
                        "threshold_note": "high_threshold_pct is a placeholder",
                    },
                    ts=self._clock(),
                ))
        else:
            self._open_incidents.discard(key)

        return events

    def link_util_snapshot(self) -> list[LinkUtilSnapshot]:
        """Return link_util values for all tracked (device, port) pairs.

        This is the data the viewer uses to colour links.
        Returns plain data only — no UI code here.
        """
        snapshots = []
        for (device_id, port), samples in self._sustained._samples.items():
            util_pct = samples[-1].util_pct if samples else None
            snapshots.append(LinkUtilSnapshot(
                device_id=device_id,
                port=port,
                util_pct=util_pct,
                colour=LinkUtilSnapshot.colour_for(util_pct),
            ))
        return snapshots

    @property
    def counter_calc(self) -> CounterDeltaCalc:
        return self._counter_calc

    @property
    def sustained_detector(self) -> SustainedHighDetector:
        return self._sustained

    def open_incident_keys(self) -> frozenset:
        return frozenset(self._open_incidents)
