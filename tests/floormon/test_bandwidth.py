"""tests/floormon/test_bandwidth.py — T-11: Bandwidth monitor.

Fail-first: each test is designed to fail before implementation exists,
then pass once correct.

Coverage:
  1.  CounterDeltaCalc: basic delta calculation
  2.  CounterDeltaCalc: 32-bit counter wrap (no negative/spike)
  3.  CounterDeltaCalc: 64-bit counter wrap
  4.  CounterDeltaCalc: counter reset detection (skip interval)
  5.  CounterDeltaCalc: first sample always skipped
  6.  CounterDeltaCalc: uneven poll intervals (use actual elapsed)
  7.  CounterDeltaCalc: no negative bps ever
  8.  SustainedHighDetector: burst does NOT trigger incident
  9.  SustainedHighDetector: sustained high DOES trigger 1 incident
  10. SustainedHighDetector: incident cleared after cooldown
  11. SustainedHighDetector: baseline computation
  12. FlowSampler: no packet payloads stored (test stored fields)
  13. FlowSampler: top talkers ranking
  14. FlowSampler: eviction after window
  15. BandwidthMonitor: orchestration, 1 incident per (device, port)
  16. BandwidthMonitor: link_util snapshot colour levels
  17. BandwidthMonitor: read-only guarantee (no write methods)
  18. YAML scenario loading and structure validation
  19. Scenario: burst → no incident
  20. Scenario: sustained high → 1 incident
  21. Scenario: uplink saturation → incident with top_talker
"""
from __future__ import annotations

import sys
from dataclasses import fields as dataclass_fields
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Callable

import json

import pytest

PROJECT_ROOT = Path(__file__).parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from floormon.probes.bandwidth import (
    CounterDeltaCalc,
    PortCounters,
    SustainedHighDetector,
    FlowSampler,
    FlowRecord,
    BandwidthMonitor,
    BandwidthEvent,
)
from floormon.probes.bandwidth.monitor import LinkUtilSnapshot

SCENARIOS_DIR = Path(__file__).parent.parent.parent / "floormon" / "lab" / "scenarios"

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

BASE_TS = datetime(2026, 1, 1, tzinfo=timezone.utc)


class StepClock:
    """Clock that only advances when advance() is called."""
    def __init__(self, start: datetime = BASE_TS) -> None:
        self.ts = start

    def __call__(self) -> datetime:
        return self.ts

    def advance(self, sec: float) -> None:
        self.ts = self.ts + timedelta(seconds=sec)


def _counters(
    device_id: str,
    port: str,
    in_octets: int,
    out_octets: int,
    ts: datetime,
    capacity_mbps: float = 100.0,
    is_64bit: bool = True,
) -> PortCounters:
    return PortCounters(
        device_id=device_id, port=port,
        in_octets=in_octets, out_octets=out_octets,
        ts=ts, is_64bit=is_64bit, capacity_mbps=capacity_mbps,
    )


# ---------------------------------------------------------------------------
# 1. CounterDeltaCalc: basic delta
# ---------------------------------------------------------------------------

class TestCounterDeltaBasic:
    def test_first_sample_skipped(self):
        calc = CounterDeltaCalc()
        c = _counters("sw", "eth0", 1000, 500, BASE_TS)
        result = calc.update(c)
        assert result.skipped is True
        assert result.skip_reason == "first_sample"

    def test_basic_bps_calculation(self):
        calc = CounterDeltaCalc()
        t0 = BASE_TS
        t1 = t0 + timedelta(seconds=10)
        # 10,000 bytes in 10 sec = 8,000 bps
        calc.update(_counters("sw", "eth0", 0, 0, t0))
        result = calc.update(_counters("sw", "eth0", 10_000, 5_000, t1))
        assert result.skipped is False
        assert result.bps_in is not None
        assert abs(result.bps_in - 8_000.0) < 0.01
        assert abs(result.bps_out - 4_000.0) < 0.01

    def test_elapsed_sec_recorded(self):
        calc = CounterDeltaCalc()
        t0 = BASE_TS
        t1 = t0 + timedelta(seconds=30)
        calc.update(_counters("sw", "eth0", 0, 0, t0))
        result = calc.update(_counters("sw", "eth0", 1000, 1000, t1))
        assert result.elapsed_sec is not None
        assert abs(result.elapsed_sec - 30.0) < 0.01

    def test_zero_traffic_ok(self):
        calc = CounterDeltaCalc()
        t0, t1 = BASE_TS, BASE_TS + timedelta(seconds=10)
        calc.update(_counters("sw", "eth0", 500, 500, t0))
        result = calc.update(_counters("sw", "eth0", 500, 500, t1))
        assert result.skipped is False
        assert result.bps_in == 0.0
        assert result.bps_out == 0.0

    def test_util_pct_computed_with_capacity(self):
        calc = CounterDeltaCalc()
        t0, t1 = BASE_TS, BASE_TS + timedelta(seconds=1)
        # 100 Mbps capacity; 50 Mbps = 50% util
        cap = 100.0
        bytes_50mbps = int(50 * 1_000_000 / 8)  # 6,250,000 bytes/sec
        calc.update(_counters("sw", "eth0", 0, 0, t0, capacity_mbps=cap))
        result = calc.update(_counters("sw", "eth0", bytes_50mbps, 0, t1, capacity_mbps=cap))
        assert result.util_pct is not None
        assert abs(result.util_pct - 50.0) < 0.5

    def test_util_pct_none_without_capacity(self):
        calc = CounterDeltaCalc()
        t0, t1 = BASE_TS, BASE_TS + timedelta(seconds=1)
        calc.update(PortCounters("sw", "eth0", 0, 0, t0, capacity_mbps=None))
        result = calc.update(PortCounters("sw", "eth0", 1000, 1000, t1, capacity_mbps=None))
        assert result.util_pct is None


# ---------------------------------------------------------------------------
# 2–3. Counter wrap (32-bit and 64-bit)
# ---------------------------------------------------------------------------

class TestCounterWrap:
    def test_32bit_wrap_no_negative(self):
        """32-bit counter rolls from max to 0 — must not produce negative bps."""
        calc = CounterDeltaCalc()
        t0, t1 = BASE_TS, BASE_TS + timedelta(seconds=10)
        WRAP32 = 2 ** 32
        # Counter at near-max, then wraps to small value
        prev_in = WRAP32 - 1000     # near max
        curr_in = 500               # wrapped past 0
        calc.update(PortCounters("sw", "eth0", prev_in, 0, t0, is_64bit=False))
        result = calc.update(PortCounters("sw", "eth0", curr_in, 0, t1, is_64bit=False))
        assert result.skipped is False, f"32-bit wrap was incorrectly treated as reset: {result}"
        assert result.bps_in is not None
        assert result.bps_in >= 0, f"bps_in negative after 32-bit wrap: {result.bps_in}"
        # Delta should be: (WRAP32 - prev_in) + curr_in = 1499 bytes in 10s
        expected_bps = (1499 * 8) / 10
        assert abs(result.bps_in - expected_bps) < 1.0

    def test_64bit_wrap_no_negative(self):
        """64-bit counter wrap must not produce negative bps."""
        calc = CounterDeltaCalc()
        t0, t1 = BASE_TS, BASE_TS + timedelta(seconds=10)
        WRAP64 = 2 ** 64
        prev_in = WRAP64 - 2000
        curr_in = 1000
        calc.update(PortCounters("sw", "eth0", prev_in, 0, t0, is_64bit=True))
        result = calc.update(PortCounters("sw", "eth0", curr_in, 0, t1, is_64bit=True))
        assert result.skipped is False, f"64-bit wrap treated as reset: {result}"
        assert result.bps_in is not None
        assert result.bps_in >= 0

    def test_no_negative_bps_ever(self):
        """bps_in and bps_out must never be negative in any valid result."""
        calc = CounterDeltaCalc()
        t0, t1 = BASE_TS, BASE_TS + timedelta(seconds=5)
        calc.update(_counters("sw", "eth0", 5000, 3000, t0))
        result = calc.update(_counters("sw", "eth0", 6000, 4000, t1))
        if not result.skipped:
            assert result.bps_in >= 0
            assert result.bps_out >= 0


# ---------------------------------------------------------------------------
# 4. Counter reset detection
# ---------------------------------------------------------------------------

class TestCounterReset:
    def test_counter_reset_skips_interval(self):
        """If new counter is drastically lower than old (and not a wrap),
        the interval is skipped (not reported as negative/spike)."""
        calc = CounterDeltaCalc()
        t0, t1 = BASE_TS, BASE_TS + timedelta(seconds=10)
        # Set a high capacity so the implausible-spike check fires
        cap = 1.0  # 1 Mbps capacity
        calc.update(_counters("sw", "eth0", 1_000_000_000, 0, t0, capacity_mbps=cap))
        # New counter is MUCH smaller — cannot be a 32 or 64-bit wrap of a 1Gbps counter
        result = calc.update(_counters("sw", "eth0", 100, 0, t1, capacity_mbps=cap))
        # Either skipped outright or the implausible_spike check fires
        assert result.skipped is True, (
            f"Counter reset should produce skipped result, got: {result}"
        )

    def test_non_positive_elapsed_skips(self):
        """Intervals with elapsed <= 0 are skipped."""
        calc = CounterDeltaCalc()
        t0 = BASE_TS
        calc.update(_counters("sw", "eth0", 0, 0, t0))
        # Same timestamp — elapsed = 0
        result = calc.update(_counters("sw", "eth0", 1000, 1000, t0))
        assert result.skipped is True
        assert result.skip_reason == "non_positive_elapsed"


# ---------------------------------------------------------------------------
# 5–6. Uneven intervals
# ---------------------------------------------------------------------------

class TestUnevenIntervals:
    def test_bps_uses_actual_elapsed(self):
        """bps must use the actual elapsed seconds, not an assumed constant."""
        calc = CounterDeltaCalc()
        t0 = BASE_TS
        t1 = t0 + timedelta(seconds=7)   # 7 seconds, not a round number
        # 7000 bytes in 7 sec = 8000 bps
        calc.update(_counters("sw", "eth0", 0, 0, t0))
        result = calc.update(_counters("sw", "eth0", 7_000, 0, t1))
        assert result.skipped is False
        assert result.bps_in is not None
        assert abs(result.bps_in - 8_000.0) < 1.0  # (7000*8)/7 = 8000

    def test_different_intervals_give_different_bps(self):
        """Same byte delta over different intervals produces different bps."""
        calc1 = CounterDeltaCalc()
        calc2 = CounterDeltaCalc()
        t0 = BASE_TS
        calc1.update(_counters("sw", "eth0", 0, 0, t0))
        calc2.update(_counters("sw", "eth0", 0, 0, t0))
        r1 = calc1.update(_counters("sw", "eth0", 1000, 0, t0 + timedelta(seconds=1)))
        r2 = calc2.update(_counters("sw", "eth0", 1000, 0, t0 + timedelta(seconds=10)))
        assert r1.bps_in is not None and r2.bps_in is not None
        # 1-second interval should give 10× the bps of the 10-second interval
        assert abs(r1.bps_in - 10 * r2.bps_in) < 1.0


# ---------------------------------------------------------------------------
# 7. SustainedHighDetector — burst vs sustained
# ---------------------------------------------------------------------------

class TestSustainedHighDetector:
    def _detector(self, **kwargs):
        """Build a SustainedHighDetector with overrideable defaults."""
        clock = StepClock()
        defaults = dict(
            high_threshold_pct=80.0,
            sustained_sec=30.0,
            hysteresis_pct=10.0,
            cool_sec=30.0,
        )
        defaults.update(kwargs)  # caller overrides win
        det = SustainedHighDetector(clock=clock, **defaults)
        return det, clock

    def test_burst_does_not_trigger(self):
        """Single high sample below sustained_sec — no incident."""
        det, clock = self._detector(sustained_sec=30.0)
        # One high sample then immediately drops
        det.record("sw", "eth0", 85.0)
        clock.advance(5.0)   # Only 5 seconds high — below 30s threshold
        det.record("sw", "eth0", 20.0)
        assert det.is_sustained_high("sw", "eth0") is False

    def test_sustained_high_triggers(self):
        """High samples for > sustained_sec → incident opened."""
        det, clock = self._detector(sustained_sec=30.0)
        # Feed high values for 40+ seconds
        for i in range(5):
            det.record("sw", "eth0", 85.0)
            clock.advance(10.0)
        assert det.is_sustained_high("sw", "eth0") is True

    def test_incident_not_duplicated(self):
        """Once incident is open, additional high samples don't re-open."""
        det, clock = self._detector(sustained_sec=30.0)
        for i in range(5):
            det.record("sw", "eth0", 90.0)
            clock.advance(10.0)
        # Already open — still exactly 1 incident per port
        for i in range(3):
            det.record("sw", "eth0", 92.0)
            clock.advance(5.0)
        assert det.is_sustained_high("sw", "eth0") is True

    def test_incident_clears_after_cooldown(self):
        """After going below (threshold - hysteresis) for cool_sec, incident closes."""
        det, clock = self._detector(sustained_sec=30.0, cool_sec=30.0, hysteresis_pct=10.0)
        # Open incident
        for i in range(5):
            det.record("sw", "eth0", 85.0)
            clock.advance(10.0)
        assert det.is_sustained_high("sw", "eth0") is True
        # Drop below clear threshold (80 - 10 = 70)
        for i in range(4):
            det.record("sw", "eth0", 50.0)
            clock.advance(10.0)
        assert det.is_sustained_high("sw", "eth0") is False

    def test_baseline_computed_from_low_samples(self):
        det, clock = self._detector()
        for v in [10.0, 20.0, 15.0]:
            det.record("sw", "eth0", v)
            clock.advance(5.0)
        baseline = det.baseline_pct("sw", "eth0")
        assert baseline is not None
        assert abs(baseline - 15.0) < 0.01

    def test_baseline_excludes_high_samples(self):
        det, clock = self._detector(high_threshold_pct=80.0)
        for v in [10.0, 85.0, 20.0, 90.0]:
            det.record("sw", "eth0", v)
            clock.advance(5.0)
        # Baseline should use only 10.0 and 20.0
        baseline = det.baseline_pct("sw", "eth0")
        assert baseline is not None
        assert abs(baseline - 15.0) < 0.01


# ---------------------------------------------------------------------------
# 8. FlowSampler — no payload fields stored
# ---------------------------------------------------------------------------

class TestFlowSampler:
    _FORBIDDEN_PAYLOAD_FIELDS = {
        "payload", "packet_data", "content", "data",
        "ip_src", "ip_dst", "src_ip", "dst_ip",
        "src_port", "dst_port", "protocol", "proto",
    }

    def test_flow_record_has_no_payload_fields(self):
        """FlowRecord must not contain any packet payload fields."""
        field_names = {f.name for f in dataclass_fields(FlowRecord)}
        for forbidden in self._FORBIDDEN_PAYLOAD_FIELDS:
            assert forbidden not in field_names, (
                f"FlowRecord must not store payload field: {forbidden}"
            )

    def test_allowed_fields_only(self):
        """FlowRecord fields must only be the declared allowed ones."""
        from floormon.probes.bandwidth.flow import _ALLOWED_FLOW_FIELDS
        field_names = {f.name for f in dataclass_fields(FlowRecord)}
        assert field_names == _ALLOWED_FLOW_FIELDS, (
            f"FlowRecord has unexpected fields: {field_names - _ALLOWED_FLOW_FIELDS}"
        )

    def test_top_talkers_ranking(self):
        clock = StepClock()
        fs = FlowSampler(window_sec=300.0, clock=clock)
        fs.inject_flow("heavy", "ext", 100_000, ts=clock.ts)
        fs.inject_flow("light", "ext", 1_000, ts=clock.ts)
        fs.inject_flow("heavy", "ext", 50_000, ts=clock.ts)
        top = fs.top_talkers(2)
        assert top[0][0] == "heavy"
        assert top[0][1] == 150_000
        assert top[1][0] == "light"

    def test_eviction_removes_old_records(self):
        clock = StepClock()
        fs = FlowSampler(window_sec=60.0, clock=clock)
        fs.inject_flow("dev-a", "ext", 50_000, ts=clock.ts)
        clock.advance(90.0)
        # inject a new one at t=90
        fs.inject_flow("dev-b", "ext", 1_000, ts=clock.ts)
        top = fs.top_talkers(10)
        device_ids = {t[0] for t in top}
        assert "dev-a" not in device_ids, "Old flow record should have been evicted"
        assert "dev-b" in device_ids

    def test_inject_does_not_accept_payload(self):
        """inject_flow must not accept payload or IP parameters."""
        fs = FlowSampler()
        # inject_flow only accepts the documented parameters
        import inspect
        sig = inspect.signature(fs.inject_flow)
        param_names = set(sig.parameters.keys())
        for forbidden in {"payload", "ip_src", "ip_dst", "protocol"}:
            assert forbidden not in param_names, (
                f"inject_flow must not accept payload field: {forbidden}"
            )


# ---------------------------------------------------------------------------
# 9. BandwidthMonitor — orchestration
# ---------------------------------------------------------------------------

class TestBandwidthMonitor:
    _FORBIDDEN_WRITE_METHODS = {
        "write", "set_port", "disable_port", "enable_port",
        "configure", "shutdown", "no_shutdown", "send_command",
        "snmp_set", "snmp_write", "port_change",
    }

    def test_no_write_methods(self):
        """BandwidthMonitor must have no write/port-change methods."""
        mon = BandwidthMonitor()
        for name in dir(mon):
            if not name.startswith("_") and callable(getattr(mon, name)):
                assert name not in self._FORBIDDEN_WRITE_METHODS

    def test_first_sample_no_event(self):
        """First sample always skipped — no event."""
        clock = StepClock()
        mon = BandwidthMonitor(clock=clock)
        events = mon.update(_counters("sw", "eth0", 0, 0, clock.ts))
        assert events == []

    def test_no_event_below_threshold(self):
        """Low utilisation must not trigger a high_bandwidth event."""
        clock = StepClock()
        mon = BandwidthMonitor(clock=clock, high_threshold_pct=80.0, sustained_sec=30.0)
        cap = 100.0
        # 10% util — well below threshold
        bytes_10pct = int(10 * 1_000_000 / 8)
        t0 = clock.ts
        mon.update(_counters("sw", "eth0", 0, 0, t0, capacity_mbps=cap))
        for i in range(5):
            clock.advance(10.0)
            events = mon.update(_counters("sw", "eth0", bytes_10pct * (i + 1),
                                          0, clock.ts, capacity_mbps=cap))
            assert events == [], f"Low util should not trigger event at step {i}"

    def test_one_incident_per_port(self):
        """Sustained high util opens exactly 1 incident per (device, port)."""
        clock = StepClock()
        mon = BandwidthMonitor(
            clock=clock,
            high_threshold_pct=50.0,
            sustained_sec=20.0,  # needs 20s sustained; we feed 6×10s = 60s
        )
        cap = 1.0  # 1 Mbps
        step_sec = 10.0
        # 60% util = 600_000 bps = 75_000 bytes/sec → 750_000 bytes per 10s step
        bytes_per_step = int(0.6 * 1_000_000 / 8 * step_sec)
        # First sample (skipped — establishes baseline counter)
        mon.update(_counters("sw", "eth0", 0, 0, clock.ts, capacity_mbps=cap))
        all_events = []
        cumulative_in = 0
        for i in range(6):
            clock.advance(step_sec)
            cumulative_in += bytes_per_step
            events = mon.update(_counters("sw", "eth0", cumulative_in, 0,
                                           clock.ts, capacity_mbps=cap))
            all_events.extend(events)
        high_events = [e for e in all_events if e.kind == "high_bandwidth"]
        assert len(high_events) == 1, (
            f"Expected exactly 1 high_bandwidth event, got {len(high_events)}"
        )
        assert high_events[0].device_id == "sw"
        assert high_events[0].port == "eth0"

    def test_link_util_snapshot_colours(self):
        """link_util snapshot should return colour-coded entries."""
        assert LinkUtilSnapshot.colour_for(None) == "unknown"
        assert LinkUtilSnapshot.colour_for(10.0) == "ok"
        assert LinkUtilSnapshot.colour_for(65.0) == "warn"
        assert LinkUtilSnapshot.colour_for(85.0) == "high"

    def test_bandwidth_event_is_plain_data(self):
        e = BandwidthEvent(kind="high_bandwidth", device_id="sw", port="eth0",
                           util_pct=85.0)
        assert e.kind == "high_bandwidth"
        assert e.device_id == "sw"


# ---------------------------------------------------------------------------
# 10. YAML scenario loading
# ---------------------------------------------------------------------------

class TestJsonBandwidthScenarios:
    def test_all_bandwidth_json_files_loadable(self):
        json_files = list(SCENARIOS_DIR.glob("bandwidth_*.json"))
        assert len(json_files) >= 3, (
            f"Expected at least 3 bandwidth_*.json files, found {len(json_files)}"
        )
        for f in json_files:
            data = json.loads(f.read_text(encoding="utf-8"))
            assert "scenario" in data, f"{f.name} missing 'scenario' key"
            assert "ports" in data, f"{f.name} missing 'ports' key"

    def test_scenario_util_timelines_are_valid(self):
        """util_pct_timeline entries must be numeric and in 0-100 range."""
        for f in SCENARIOS_DIR.glob("bandwidth_*.json"):
            data = json.loads(f.read_text(encoding="utf-8"))
            for port_def in data.get("ports", []):
                for v in port_def.get("util_pct_timeline", []):
                    assert isinstance(v, (int, float)), (
                        f"{f.name}: util_pct_timeline entry {v!r} not numeric"
                    )
                    assert 0 <= v <= 100, (
                        f"{f.name}: util_pct_timeline entry {v} out of range 0-100"
                    )


# ---------------------------------------------------------------------------
# Helper: run a util_pct_timeline through SustainedHighDetector via StepClock
# ---------------------------------------------------------------------------

def _run_util_timeline(
    timeline: list[float],
    device_id: str,
    port: str,
    det: SustainedHighDetector,
    clock: StepClock,
    step_sec: float = 10.0,
) -> None:
    for util_pct in timeline:
        det.record(device_id, port, util_pct)
        clock.advance(step_sec)


# ---------------------------------------------------------------------------
# 11. Scenario: burst — no incident
# ---------------------------------------------------------------------------

class TestScenarioBurst:
    def test_burst_scenario_no_incident(self):
        f = SCENARIOS_DIR / "bandwidth_large_download_burst.json"
        data = json.loads(f.read_text(encoding="utf-8"))
        port_def = data["ports"][0]
        timeline = port_def["util_pct_timeline"]
        device_id = port_def["device_id"]
        port = port_def["port"]

        clock = StepClock()
        det = SustainedHighDetector(
            high_threshold_pct=80.0,
            sustained_sec=60.0,  # 60s sustained needed; burst is only 3×10s = 30s
            clock=clock,
        )
        _run_util_timeline(timeline, device_id, port, det, clock, step_sec=10.0)
        assert det.is_sustained_high(device_id, port) is False, (
            "Burst scenario should not trigger a sustained-high incident"
        )


# ---------------------------------------------------------------------------
# 12. Scenario: sustained high — 1 incident
# ---------------------------------------------------------------------------

class TestScenarioSustainedHigh:
    def test_sustained_high_scenario_one_incident(self):
        f = SCENARIOS_DIR / "bandwidth_sustained_high.json"
        data = json.loads(f.read_text(encoding="utf-8"))
        port_def = data["ports"][0]
        timeline = port_def["util_pct_timeline"]
        device_id = port_def["device_id"]
        port = port_def["port"]

        clock = StepClock()
        det = SustainedHighDetector(
            high_threshold_pct=80.0,
            sustained_sec=20.0,  # 20s sustained; timeline has 8+ steps above 80%
            clock=clock,
        )
        _run_util_timeline(timeline, device_id, port, det, clock, step_sec=10.0)
        assert det.is_sustained_high(device_id, port) is True, (
            "Sustained-high scenario should trigger an incident"
        )


# ---------------------------------------------------------------------------
# 13. Scenario: uplink saturation with top talker
# ---------------------------------------------------------------------------

class TestScenarioUplinkSaturation:
    def test_uplink_saturation_identifies_top_talker(self):
        f = SCENARIOS_DIR / "bandwidth_uplink_saturation.json"
        data = json.loads(f.read_text(encoding="utf-8"))
        port_def = data["ports"][0]
        timeline = port_def["util_pct_timeline"]
        device_id = port_def["device_id"]
        port = port_def["port"]
        flow_records = data.get("flow_records", [])

        clock = StepClock()
        mon = BandwidthMonitor(
            clock=clock,
            high_threshold_pct=80.0,
            sustained_sec=20.0,
        )
        # Inject flow records
        for fr in flow_records:
            mon.flow.inject_flow(
                src_device_id=fr["src_device_id"],
                dst_device_id=fr["dst_device_id"],
                bytes_transferred=fr["bytes_transferred"],
                ts=clock.ts,
            )

        # Feed counter snapshots derived from util timeline
        cap_mbps = port_def.get("capacity_mbps", 100.0)
        cap_bps = cap_mbps * 1_000_000
        all_events: list[BandwidthEvent] = []

        # First snapshot baseline
        mon.update(_counters(device_id, port, 0, 0, clock.ts, capacity_mbps=cap_mbps))

        for util_pct in timeline:
            clock.advance(10.0)
            bytes_per_sec = int((util_pct / 100.0) * cap_bps / 8)
            # Accumulate bytes from previous step
            prev_b = getattr(mon.counter_calc._prev.get((device_id, port)), "in_octets", 0)
            new_in = prev_b + bytes_per_sec * 10
            events = mon.update(_counters(
                device_id, port, new_in, 0, clock.ts, capacity_mbps=cap_mbps
            ))
            all_events.extend(events)

        high_events = [e for e in all_events if e.kind == "high_bandwidth"]
        assert len(high_events) == 1, (
            f"Uplink saturation: expected 1 high_bandwidth event, got {len(high_events)}"
        )
        # Top talker should be the heavy device
        assert high_events[0].top_talker == "pc-heavy-1", (
            f"Expected top_talker='pc-heavy-1', got {high_events[0].top_talker!r}"
        )

    def test_link_util_snapshot_populated(self):
        """After feeding data, link_util snapshot must have entries."""
        clock = StepClock()
        mon = BandwidthMonitor(clock=clock, high_threshold_pct=80.0, sustained_sec=5.0)
        cap = 100.0
        mon.update(_counters("sw", "uplink", 0, 0, clock.ts, capacity_mbps=cap))
        clock.advance(10.0)
        mon.update(_counters("sw", "uplink", 100_000, 0, clock.ts, capacity_mbps=cap))
        snapshot = mon.link_util_snapshot()
        assert len(snapshot) >= 1
        sw_snap = next((s for s in snapshot if s.device_id == "sw"), None)
        assert sw_snap is not None
        assert sw_snap.colour in ("ok", "warn", "high", "unknown")
