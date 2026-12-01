"""AnomalyDetector — orchestrates all anomaly sub-detectors; produces DetectorEvent.

Purpose (T-10 main entry point):
- Takes a sequence of probe results (via feed()) and emits DetectorEvent objects
  that match the AF §5.4 event schema (kind, device_id, detail).
- One incident per cause: deduplicates via an open-incident set keyed on
  (kind, affected_key).  An incident is 'closed' once conditions clear.
- Hysteresis: short flaps and brief storms don't open incidents (delegated
  to FlappingCounter / StormDetector thresholds).
- Read-only guarantee: AnomalyDetector never calls any write command.
  It only calls record() methods on its sub-detectors and reads their state.
- Rate-limiting: scan_rate_limit_sec prevents the detector from firing more
  often than the caller intends.

Event kinds emitted (AF §5.4):
  loop_suspected  — storm detector fired (many devices fail simultaneously)
  flapping        — a device is flapping (transitions exceed threshold)
  high_loss       — a device has sustained high loss%
  outage          — (not emitted here; emitted by analyzer/rule engine from
                    plain DOWN status — T-07 scope)

The returned DetectorEvent is plain data — no bus/analyzer dependency.
Wiring happens at Gate B.

THRESHOLDS are PLACEHOLDERS until measured on real data.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable, Optional

from floormon.probes.base import ProbeResult
from floormon.probes.netcheck.seen import SeenTracker
from floormon.probes.netcheck.loss import LossCalculator
from floormon.probes.netcheck.flap import FlappingCounter
from floormon.probes.netcheck.storm import StormDetector
from floormon.probes.netcheck.port_events import PortEventBuffer

# PLACEHOLDER-THRESHOLD: minimum seconds between scans (rate limit).
DEFAULT_SCAN_RATE_LIMIT_SEC: float = 10.0


@dataclass
class DetectorEvent:
    """Plain-data output from AnomalyDetector (matches AF §5.4 event schema).

    Fields:
        kind        — 'loop_suspected' | 'flapping' | 'high_loss'
        device_id   — primary device (None for storm/loop affecting all)
        affected    — list of device_ids involved (may include device_id)
        detail      — human-readable summary + sub-detector metrics
        ts          — UTC timestamp when incident was raised
    """
    kind: str
    device_id: Optional[str]
    affected: list[str] = field(default_factory=list)
    detail: dict = field(default_factory=dict)
    ts: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


class AnomalyDetector:
    """Orchestrate anomaly sub-detectors; emit DetectorEvent on new incidents.

    Args:
        scan_rate_limit_sec:  Minimum seconds between successive analyze() calls.
        clock:                Injectable UTC clock.
        loss_window_sec:      Passed to LossCalculator.
        loss_threshold_pct:   Passed to LossCalculator.
        flap_count:           Passed to FlappingCounter.
        flap_window_sec:      Passed to FlappingCounter.
        flap_cool_sec:        Passed to FlappingCounter.
        storm_ratio:          Passed to StormDetector.
        storm_window_sec:     Passed to StormDetector.
        min_storm_devices:    Passed to StormDetector.
    """

    def __init__(
        self,
        scan_rate_limit_sec: float = DEFAULT_SCAN_RATE_LIMIT_SEC,
        clock: Optional[Callable[[], datetime]] = None,
        loss_window_sec: float = 120.0,
        loss_threshold_pct: float = 20.0,
        flap_count: int = 3,
        flap_window_sec: float = 120.0,
        flap_cool_sec: float = 180.0,
        storm_ratio: float = 0.5,
        storm_window_sec: float = 30.0,
        min_storm_devices: int = 3,
    ) -> None:
        self._scan_rate_limit_sec = scan_rate_limit_sec
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._last_scan_at: Optional[datetime] = None

        # Sub-detectors (share the same clock)
        self._seen = SeenTracker(clock=self._clock)
        self._loss = LossCalculator(
            window_sec=loss_window_sec,
            loss_threshold_pct=loss_threshold_pct,
            clock=self._clock,
        )
        self._flap = FlappingCounter(
            flap_count=flap_count,
            window_sec=flap_window_sec,
            cool_sec=flap_cool_sec,
            clock=self._clock,
        )
        self._storm = StormDetector(
            storm_ratio=storm_ratio,
            window_sec=storm_window_sec,
            min_devices=min_storm_devices,
            clock=self._clock,
        )
        self.port_events = PortEventBuffer(clock=self._clock)

        # Open-incident deduplication key: (kind, device_id or "storm")
        self._open_incidents: set[tuple[str, str]] = set()

    # ------------------------------------------------------------------
    # Read-only: verify no write commands exist on this object
    # (All methods below are purely data transformations and queries.)
    # ------------------------------------------------------------------

    def feed(self, device_id: str, result: ProbeResult) -> list[DetectorEvent]:
        """Feed one probe result; return any new DetectorEvents raised.

        Does NOT apply the scan rate limit — that is enforced by analyze().
        Feed is called per-result to keep sub-detector state current.
        """
        ok = result.ok
        # Update all sub-detectors (read-only side-effects: state updates only)
        self._seen.record(device_id, ok)
        self._loss.record(device_id, ok, result.latency_ms)
        self._flap.record(device_id, ok)
        self._storm.record(device_id, ok)
        return []  # Incidents are opened in analyze()

    def analyze(self, all_device_ids: Optional[list[str]] = None) -> list[DetectorEvent]:
        """Examine current state across all devices; return new DetectorEvents.

        apply rate-limiting: returns [] if called too soon after the last scan.

        Args:
            all_device_ids: Optional list of all monitored device IDs.
                            Needed to compute storm ratio correctly.
        """
        now = self._clock()
        if self._last_scan_at is not None:
            elapsed = (now - self._last_scan_at).total_seconds()
            if elapsed < self._scan_rate_limit_sec:
                return []  # Rate limited
        self._last_scan_at = now

        events: list[DetectorEvent] = []

        # --- Storm / loop detection ---
        if self._storm.is_storm_suspected():
            key = ("loop_suspected", "storm")
            if key not in self._open_incidents:
                self._open_incidents.add(key)
                # Collect recently failing devices
                affected = [
                    d for d in self._storm._last_fail
                ]
                # Enrich with port event evidence
                mac_flap = self.port_events.has_mac_flap()
                stp_change = self.port_events.has_stp_change()
                events.append(DetectorEvent(
                    kind="loop_suspected",
                    device_id=None,
                    affected=affected,
                    detail={
                        "fail_ratio": self._storm.recent_fail_ratio(),
                        "mac_flap_evidence": mac_flap,
                        "stp_change_evidence": stp_change,
                        # PLACEHOLDER-THRESHOLD label
                        "threshold_note": "storm_ratio threshold is a placeholder",
                    },
                    ts=now,
                ))
        else:
            # Clear storm incident once it subsides
            self._open_incidents.discard(("loop_suspected", "storm"))

        # --- Per-device flapping ---
        seen_ids = self._seen.seen_device_ids()
        for device_id in seen_ids:
            flap_key = ("flapping", device_id)
            if self._flap.is_flapping(device_id):
                if flap_key not in self._open_incidents:
                    self._open_incidents.add(flap_key)
                    events.append(DetectorEvent(
                        kind="flapping",
                        device_id=device_id,
                        affected=[device_id],
                        detail={
                            "transitions": self._flap.transition_count(device_id),
                            # PLACEHOLDER-THRESHOLD label
                            "threshold_note": "flap_count threshold is a placeholder",
                        },
                        ts=now,
                    ))
            else:
                self._open_incidents.discard(flap_key)

        # --- Per-device high loss ---
        for device_id in seen_ids:
            loss_key = ("high_loss", device_id)
            if self._loss.is_high_loss(device_id):
                if loss_key not in self._open_incidents:
                    self._open_incidents.add(loss_key)
                    events.append(DetectorEvent(
                        kind="high_loss",
                        device_id=device_id,
                        affected=[device_id],
                        detail={
                            "loss_pct": self._loss.loss_pct(device_id),
                            "jitter_ms": self._loss.jitter_ms(device_id),
                            "sample_count": self._loss.sample_count(device_id),
                            # PLACEHOLDER-THRESHOLD label
                            "threshold_note": "loss_threshold_pct is a placeholder",
                        },
                        ts=now,
                    ))
            else:
                self._open_incidents.discard(loss_key)

        return events

    # ------------------------------------------------------------------
    # Accessors (read-only)
    # ------------------------------------------------------------------

    @property
    def seen_tracker(self) -> SeenTracker:
        return self._seen

    @property
    def loss_calculator(self) -> LossCalculator:
        return self._loss

    @property
    def flapping_counter(self) -> FlappingCounter:
        return self._flap

    @property
    def storm_detector(self) -> StormDetector:
        return self._storm

    def open_incident_keys(self) -> frozenset:
        """Return frozenset of (kind, device_key) for open incidents."""
        return frozenset(self._open_incidents)
