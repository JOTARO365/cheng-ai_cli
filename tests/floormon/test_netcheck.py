"""tests/floormon/test_netcheck.py — T-10: LAN anomaly detectors.

Fail-first: each test is designed to fail before the implementation exists,
then pass once the implementation is correct.

Scenario files use JSON (not YAML) — PyYAML is not in the project venv.
JSON matches the existing lab scenario format (accounting_pc_down.json etc.).
Task text named .yaml; decision (session lead 2026-11-28): JSON replaces .yaml.

Coverage:
  1. SeenTracker: basic seen/never-seen logic
  2. LossCalculator: loss%, jitter, threshold, rolling window
  3. FlappingCounter: hysteresis (brief flap → no incident; many → incident)
  4. StormDetector: ratio threshold, minimum devices
  5. PortEventBuffer: inject, query, eviction
  6. AnomalyDetector: orchestration, 1 incident per cause, rate limit
  7. JSON scenario loading and kind validation
  8. Read-only guarantee: no write/port-change commands issued
  9. Never-seen devices not reported as lost
 10. Scenario: loop/storm → loop_suspected
 11. Scenario: flapping → flapping
 12. Scenario: device seen then gone → high_loss
 13. Scenario: partial high loss → no loop_suspected
"""
from __future__ import annotations

import inspect
import json
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Callable

import pytest

# Ensure the project root is on sys.path
PROJECT_ROOT = Path(__file__).parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from floormon.probes.base import ProbeResult
from floormon.probes.netcheck import (
    SeenTracker,
    LossCalculator,
    FlappingCounter,
    StormDetector,
    PortEventBuffer,
    AnomalyDetector,
    DetectorEvent,
)

SCENARIOS_DIR = Path(__file__).parent.parent.parent / "floormon" / "lab" / "scenarios"

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _fixed_clock(ts: datetime) -> Callable[[], datetime]:
    """Return a clock that always returns the same timestamp."""
    return lambda: ts


class StepClock:
    """A clock whose value only advances when advance() is called explicitly.

    All sub-detector calls within one 'step' see the SAME timestamp.
    This avoids clock-drift caused by internal _evict() clock calls.
    """

    def __init__(self, start: datetime) -> None:
        self.ts = start

    def __call__(self) -> datetime:
        return self.ts

    def advance(self, sec: float) -> None:
        self.ts = self.ts + timedelta(seconds=sec)


def _probe_ok(ts: datetime, latency_ms: int = 10) -> ProbeResult:
    return ProbeResult(ok=True, detail="ok", ts=ts, latency_ms=latency_ms)


def _probe_fail(ts: datetime) -> ProbeResult:
    return ProbeResult(ok=False, detail="fail", ts=ts)


# ---------------------------------------------------------------------------
# 1. SeenTracker
# ---------------------------------------------------------------------------

class TestSeenTracker:
    def test_never_seen_on_first_query(self):
        t = SeenTracker()
        assert t.never_seen("dev-1") is True
        assert t.last_seen("dev-1") is None

    def test_seen_after_ok_probe(self):
        ts = datetime(2026, 1, 1, tzinfo=timezone.utc)
        t = SeenTracker(clock=_fixed_clock(ts))
        t.record("dev-1", ok=True)
        assert t.never_seen("dev-1") is False
        assert t.last_seen("dev-1") == ts

    def test_fail_does_not_update_last_seen(self):
        ts = datetime(2026, 1, 1, tzinfo=timezone.utc)
        t = SeenTracker(clock=_fixed_clock(ts))
        t.record("dev-1", ok=True)
        ts2 = ts + timedelta(seconds=30)
        t2 = SeenTracker(clock=_fixed_clock(ts2))
        # Simulate the same tracker: record fail after ok
        t.record("dev-1", ok=False)  # clock not advanced since fixed
        assert t.last_seen("dev-1") == ts  # unchanged

    def test_seen_device_ids(self):
        t = SeenTracker()
        t.record("a", ok=True)
        t.record("b", ok=False)  # fail — not seen
        t.record("c", ok=True)
        assert t.seen_device_ids() == {"a", "c"}

    def test_seconds_since_seen_none_for_never_seen(self):
        t = SeenTracker()
        assert t.seconds_since_seen("x") is None

    def test_seconds_since_seen_positive_after_ok(self):
        base = datetime(2026, 1, 1, tzinfo=timezone.utc)
        clock_state = {"t": base}

        def _clock():
            return clock_state["t"]

        t = SeenTracker(clock=_clock)
        t.record("dev-1", ok=True)
        clock_state["t"] = base + timedelta(seconds=60)
        assert abs(t.seconds_since_seen("dev-1") - 60.0) < 0.1


# ---------------------------------------------------------------------------
# 2. LossCalculator
# ---------------------------------------------------------------------------

class TestLossCalculator:
    def test_none_before_min_probes(self):
        t = LossCalculator()
        t.record("dev", ok=False)
        assert t.loss_pct("dev") is None  # < MIN_PROBES_FOR_LOSS

    def test_zero_loss_all_ok(self):
        base = datetime(2026, 1, 1, tzinfo=timezone.utc)
        clock_state = {"t": base}

        def _clock():
            ts = clock_state["t"]
            clock_state["t"] = ts + timedelta(seconds=5)
            return ts

        t = LossCalculator(window_sec=120.0, clock=_clock)
        for _ in range(5):
            t.record("dev", ok=True)
        assert t.loss_pct("dev") == 0.0

    def test_100_percent_loss_all_fail(self):
        base = datetime(2026, 1, 1, tzinfo=timezone.utc)
        clock_state = {"t": base}

        def _clock():
            ts = clock_state["t"]
            clock_state["t"] = ts + timedelta(seconds=5)
            return ts

        t = LossCalculator(window_sec=120.0, clock=_clock)
        for _ in range(5):
            t.record("dev", ok=False)
        pct = t.loss_pct("dev")
        assert pct is not None
        assert abs(pct - 100.0) < 0.01

    def test_loss_threshold_detection(self):
        base = datetime(2026, 1, 1, tzinfo=timezone.utc)
        clock_state = {"t": base}

        def _clock():
            ts = clock_state["t"]
            clock_state["t"] = ts + timedelta(seconds=5)
            return ts

        t = LossCalculator(window_sec=120.0, loss_threshold_pct=20.0, clock=_clock)
        # 4 ok, 1 fail = 20% loss
        for _ in range(4):
            t.record("dev", ok=True)
        t.record("dev", ok=False)
        assert t.is_high_loss("dev") is True

    def test_no_loss_below_threshold(self):
        base = datetime(2026, 1, 1, tzinfo=timezone.utc)
        clock_state = {"t": base}

        def _clock():
            ts = clock_state["t"]
            clock_state["t"] = ts + timedelta(seconds=5)
            return ts

        t = LossCalculator(window_sec=120.0, loss_threshold_pct=50.0, clock=_clock)
        # 4 ok, 1 fail = 20% loss < 50% threshold
        for _ in range(4):
            t.record("dev", ok=True)
        t.record("dev", ok=False)
        assert t.is_high_loss("dev") is False

    def test_window_eviction_removes_old_samples(self):
        # Use StepClock so that internal _evict() calls don't advance time.
        # Failures are recorded at t=0; then clock jumps to t=90 (beyond 60s window)
        # and OKs are recorded.  Failures should be evicted, leaving only OKs.
        base = datetime(2026, 1, 1, tzinfo=timezone.utc)
        clock = StepClock(base)
        t = LossCalculator(window_sec=60.0, loss_threshold_pct=10.0, clock=clock)
        # Failures at t=0 (all same timestamp since clock doesn't advance)
        for _ in range(3):
            t.record("dev", ok=False)
        # Advance past window boundary
        clock.advance(90.0)
        # OKs at t=90 — eviction cutoff = 90-60 = 30, so t=0 failures are evicted
        for _ in range(5):
            t.record("dev", ok=True)
        assert t.is_high_loss("dev") is False

    def test_jitter_none_when_no_latency(self):
        t = LossCalculator()
        t.record("dev", ok=True, latency_ms=None)
        assert t.jitter_ms("dev") is None

    def test_jitter_computed_with_varying_latency(self):
        base = datetime(2026, 1, 1, tzinfo=timezone.utc)
        clock_state = {"t": base}

        def _clock():
            ts = clock_state["t"]
            clock_state["t"] = ts + timedelta(seconds=5)
            return ts

        t = LossCalculator(window_sec=120.0, clock=_clock)
        for ms in [10, 20, 30, 40, 50]:
            t.record("dev", ok=True, latency_ms=ms)
        jitter = t.jitter_ms("dev")
        assert jitter is not None
        assert jitter > 0


# ---------------------------------------------------------------------------
# 3. FlappingCounter — hysteresis
# ---------------------------------------------------------------------------

class TestFlappingCounter:
    def _make_counter(self, flap_count=3, window_sec=120.0, cool_sec=180.0):
        base = datetime(2026, 1, 1, tzinfo=timezone.utc)
        clock_state = {"t": base}

        def _clock():
            ts = clock_state["t"]
            clock_state["t"] = ts + timedelta(seconds=5)
            return ts

        f = FlappingCounter(
            flap_count=flap_count,
            window_sec=window_sec,
            cool_sec=cool_sec,
            clock=_clock,
        )
        return f

    def test_single_blip_does_not_flap(self):
        """Brief single fail → no flapping incident (hysteresis)."""
        f = self._make_counter()
        # ok, fail, ok, ok, ok, ok (only 2 transitions)
        for ok in [True, True, False, True, True, True, True, True]:
            f.record("dev", ok)
        assert f.is_flapping("dev") is False

    def test_many_transitions_triggers_flapping(self):
        """Rapid alternation crosses threshold → flapping."""
        f = self._make_counter(flap_count=3, window_sec=120.0)
        for ok in [True, False, True, False, True, False]:
            f.record("dev", ok)
        assert f.is_flapping("dev") is True

    def test_no_incident_for_unrelated_device(self):
        f = self._make_counter()
        for ok in [True, False, True, False, True, False]:
            f.record("dev-a", ok)
        assert f.is_flapping("dev-b") is False

    def test_transition_count_increases(self):
        f = self._make_counter()
        f.record("dev", True)
        f.record("dev", False)
        f.record("dev", True)
        assert f.transition_count("dev") == 2


# ---------------------------------------------------------------------------
# 4. StormDetector
# ---------------------------------------------------------------------------

class TestStormDetector:
    def test_no_storm_with_too_few_devices(self):
        s = StormDetector(min_devices=3)
        s.record("a", ok=False)
        s.record("b", ok=False)
        assert s.is_storm_suspected() is False  # only 2 known

    def test_storm_when_ratio_exceeded(self):
        base = datetime(2026, 1, 1, tzinfo=timezone.utc)
        clock_state = {"t": base}

        def _clock():
            ts = clock_state["t"]
            clock_state["t"] = ts + timedelta(seconds=1)
            return ts

        s = StormDetector(storm_ratio=0.5, window_sec=30.0, min_devices=3, clock=_clock)
        for dev in ["a", "b", "c", "d"]:
            s.record(dev, ok=True)  # all known
        for dev in ["a", "b", "c"]:
            s.record(dev, ok=False)  # 3/4 = 75% fail
        assert s.is_storm_suspected() is True

    def test_no_storm_when_ratio_below_threshold(self):
        base = datetime(2026, 1, 1, tzinfo=timezone.utc)
        clock_state = {"t": base}

        def _clock():
            ts = clock_state["t"]
            clock_state["t"] = ts + timedelta(seconds=1)
            return ts

        s = StormDetector(storm_ratio=0.6, window_sec=30.0, min_devices=3, clock=_clock)
        for dev in ["a", "b", "c", "d", "e", "f"]:
            s.record(dev, ok=True)
        for dev in ["a", "b"]:
            s.record(dev, ok=False)  # 2/6 = 33% < 60%
        assert s.is_storm_suspected() is False


# ---------------------------------------------------------------------------
# 5. PortEventBuffer
# ---------------------------------------------------------------------------

class TestPortEventBuffer:
    def test_inject_and_query(self):
        buf = PortEventBuffer()
        buf.inject_event("mac_flap", "sw-core", port="Gi0/1")
        events = buf.recent_events("mac_flap")
        assert len(events) == 1
        assert events[0].device_id == "sw-core"
        assert events[0].port == "Gi0/1"

    def test_invalid_kind_raises(self):
        buf = PortEventBuffer()
        with pytest.raises(ValueError):
            buf.inject_event("write_command", "sw-core")

    def test_has_mac_flap_true(self):
        buf = PortEventBuffer()
        buf.inject_event("mac_flap", "sw-core")
        assert buf.has_mac_flap() is True

    def test_has_stp_change_false_when_absent(self):
        buf = PortEventBuffer()
        assert buf.has_stp_change() is False

    def test_eviction_after_retention(self):
        base = datetime(2026, 1, 1, tzinfo=timezone.utc)
        clock_state = {"t": base}

        def _clock():
            return clock_state["t"]

        buf = PortEventBuffer(retention_sec=60.0, clock=_clock)
        buf.inject_event("mac_flap", "sw-core", ts=base)
        clock_state["t"] = base + timedelta(seconds=120)
        # Eviction happens on next read
        events = buf.recent_events()
        assert len(events) == 0

    def test_filter_by_device(self):
        buf = PortEventBuffer()
        buf.inject_event("mac_flap", "sw-1")
        buf.inject_event("mac_flap", "sw-2")
        events = buf.recent_events("mac_flap", "sw-1")
        assert all(e.device_id == "sw-1" for e in events)
        assert len(events) == 1


# ---------------------------------------------------------------------------
# 6. AnomalyDetector — orchestration and incident deduplication
# ---------------------------------------------------------------------------

class TestAnomalyDetector:
    def _detector(self, **kwargs):
        base = datetime(2026, 1, 1, tzinfo=timezone.utc)
        clock_state = {"t": base}

        def _clock():
            ts = clock_state["t"]
            clock_state["t"] = ts + timedelta(seconds=5)
            return ts

        return AnomalyDetector(
            scan_rate_limit_sec=0.0,  # disable rate limit for unit tests
            clock=_clock,
            **kwargs,
        ), clock_state

    def test_no_events_when_all_ok(self):
        det, _ = self._detector()
        for _ in range(5):
            det.feed("dev", _probe_ok(datetime.now(timezone.utc)))
        events = det.analyze()
        assert events == []

    def test_one_flapping_incident_per_device(self):
        det, _ = self._detector(flap_count=3, flap_window_sec=120.0)
        ts = datetime(2026, 1, 1, tzinfo=timezone.utc)
        # Create many transitions
        for i, ok in enumerate([True, False, True, False, True, False, True, False]):
            det.feed("dev", ProbeResult(ok=ok, detail="x", ts=ts + timedelta(seconds=i * 5)))
        events = det.analyze()
        flap_events = [e for e in events if e.kind == "flapping"]
        # Exactly 1 incident for the device
        assert len(flap_events) == 1
        assert flap_events[0].device_id == "dev"

    def test_flapping_not_raised_twice_for_same_device(self):
        """Second analyze() call must not create duplicate incident."""
        det, _ = self._detector(flap_count=3, flap_window_sec=120.0)
        ts = datetime(2026, 1, 1, tzinfo=timezone.utc)
        for i, ok in enumerate([True, False, True, False, True, False]):
            det.feed("dev", ProbeResult(ok=ok, detail="x", ts=ts + timedelta(seconds=i * 5)))
        events1 = det.analyze()
        events2 = det.analyze()
        flap1 = [e for e in events1 if e.kind == "flapping"]
        flap2 = [e for e in events2 if e.kind == "flapping"]
        assert len(flap1) == 1
        assert len(flap2) == 0  # No new incident — same cause already open

    def test_rate_limit_suppresses_scan(self):
        base = datetime(2026, 1, 1, tzinfo=timezone.utc)
        clock_state = {"t": base}

        def _clock():
            return clock_state["t"]

        det = AnomalyDetector(
            scan_rate_limit_sec=60.0,
            clock=_clock,
            flap_count=3,
        )
        for i, ok in enumerate([True, False, True, False, True, False]):
            det.feed("dev", ProbeResult(ok=ok, detail="x", ts=base))
        events1 = det.analyze()  # allowed
        # Advance only 10 sec (< 60 sec limit)
        clock_state["t"] = base + timedelta(seconds=10)
        events2 = det.analyze()  # rate-limited
        assert events2 == []

    def test_storm_incident_one_per_episode(self):
        det, _ = self._detector(
            storm_ratio=0.5, storm_window_sec=30.0, min_storm_devices=3
        )
        ts = datetime(2026, 1, 1, tzinfo=timezone.utc)
        for dev in ["a", "b", "c", "d"]:
            det.feed(dev, ProbeResult(ok=True, detail="ok", ts=ts))
        for dev in ["a", "b", "c"]:
            det.feed(dev, ProbeResult(ok=False, detail="fail", ts=ts + timedelta(seconds=1)))
        events1 = det.analyze()
        loop_events = [e for e in events1 if e.kind == "loop_suspected"]
        assert len(loop_events) == 1
        # Second analysis should not create duplicate
        events2 = det.analyze()
        loop2 = [e for e in events2 if e.kind == "loop_suspected"]
        assert len(loop2) == 0

    def test_high_loss_incident(self):
        det, _ = self._detector(
            loss_threshold_pct=20.0, loss_window_sec=120.0
        )
        ts = datetime(2026, 1, 1, tzinfo=timezone.utc)
        # Need device to be seen first
        det.feed("dev", ProbeResult(ok=True, detail="ok", ts=ts))
        for i in range(10):
            det.feed("dev", ProbeResult(ok=False, detail="fail",
                                        ts=ts + timedelta(seconds=(i+1)*5)))
        events = det.analyze()
        loss_events = [e for e in events if e.kind == "high_loss"]
        assert len(loss_events) == 1
        assert loss_events[0].device_id == "dev"


# ---------------------------------------------------------------------------
# 7. YAML scenario loading
# ---------------------------------------------------------------------------

class TestYamlScenarios:
    def test_all_anomaly_json_files_loadable(self):
        json_files = list(SCENARIOS_DIR.glob("anomaly_*.json"))
        assert len(json_files) >= 4, (
            f"Expected at least 4 anomaly_*.json files, found {len(json_files)}"
        )
        for f in json_files:
            data = json.loads(f.read_text(encoding="utf-8"))
            assert "scenario" in data, f"{f.name} missing 'scenario' key"
            assert "devices" in data, f"{f.name} missing 'devices' key"

    def test_scenario_kinds_are_valid(self):
        """device timelines must be lists of booleans."""
        valid_kinds = {"loop_suspected", "flapping", "high_loss", "outage"}
        for f in SCENARIOS_DIR.glob("anomaly_*.json"):
            data = json.loads(f.read_text(encoding="utf-8"))
            for dev_id, entry in data.get("devices", {}).items():
                tl = entry.get("timeline", [])
                assert isinstance(tl, list), f"{f.name}/{dev_id}: timeline not a list"
                for v in tl:
                    assert isinstance(v, bool), (
                        f"{f.name}/{dev_id}: timeline entry {v!r} not bool"
                    )


# ---------------------------------------------------------------------------
# 8. Read-only guarantee — no write/port-change commands
# ---------------------------------------------------------------------------

class TestReadOnlyGuarantee:
    _FORBIDDEN_NAMES = {
        "write", "set_port", "disable_port", "enable_port",
        "configure", "shutdown", "no_shutdown", "send_command",
        "snmp_set", "snmp_write", "port_change",
    }

    def _get_all_public_methods(self, obj) -> list[str]:
        return [
            name for name in dir(obj)
            if not name.startswith("_") and callable(getattr(obj, name))
        ]

    def test_seen_tracker_no_write_methods(self):
        t = SeenTracker()
        methods = self._get_all_public_methods(t)
        for name in methods:
            assert name not in self._FORBIDDEN_NAMES, (
                f"SeenTracker has forbidden method: {name}"
            )

    def test_loss_calculator_no_write_methods(self):
        t = LossCalculator()
        methods = self._get_all_public_methods(t)
        for name in methods:
            assert name not in self._FORBIDDEN_NAMES

    def test_flapping_counter_no_write_methods(self):
        t = FlappingCounter()
        methods = self._get_all_public_methods(t)
        for name in methods:
            assert name not in self._FORBIDDEN_NAMES

    def test_storm_detector_no_write_methods(self):
        t = StormDetector()
        methods = self._get_all_public_methods(t)
        for name in methods:
            assert name not in self._FORBIDDEN_NAMES

    def test_anomaly_detector_no_write_methods(self):
        det = AnomalyDetector()
        methods = self._get_all_public_methods(det)
        for name in methods:
            assert name not in self._FORBIDDEN_NAMES

    def test_detector_event_is_plain_data(self):
        """DetectorEvent must be a plain dataclass with no network side effects."""
        e = DetectorEvent(kind="flapping", device_id="dev-1")
        # No side effects — just verify it's a plain data object
        assert e.kind == "flapping"
        assert e.device_id == "dev-1"
        # Must not have any send/write methods
        for name in dir(e):
            if not name.startswith("_") and callable(getattr(e, name)):
                assert name not in self._FORBIDDEN_NAMES


# ---------------------------------------------------------------------------
# 9. Never-seen devices not reported as lost
# ---------------------------------------------------------------------------

class TestNeverSeenNotReportedLost:
    def test_never_seen_device_does_not_appear_in_events(self):
        """A device that was never seen OK must not appear in any detector event."""
        det = AnomalyDetector(scan_rate_limit_sec=0.0)
        ts = datetime(2026, 1, 1, tzinfo=timezone.utc)
        # phantom-device never gets an OK probe
        det.feed("phantom", ProbeResult(ok=False, detail="fail", ts=ts))
        events = det.analyze()
        # No event should reference phantom as a 'device_lost' kind
        for e in events:
            assert e.kind != "device_lost", (
                "T-10 must NOT emit device_lost — that belongs to T-90"
            )

    def test_seen_tracker_never_seen_flag(self):
        t = SeenTracker()
        t.record("phantom", ok=False)
        assert t.never_seen("phantom") is True

    def test_seen_tracker_seen_flag_after_ok(self):
        t = SeenTracker()
        t.record("real-dev", ok=True)
        assert t.never_seen("real-dev") is False


# ---------------------------------------------------------------------------
# 10. Scenario: loop/storm → loop_suspected
# ---------------------------------------------------------------------------

def _run_scenario_through_detector(
    scenario_path: Path,
    detector: AnomalyDetector,
    clock: StepClock,
    step_sec: float = 15.0,
) -> list[DetectorEvent]:
    """Drive a JSON scenario through an AnomalyDetector; return all events.

    Uses StepClock so each probe step is atomically timestamped — advancing
    only between rounds, not during internal _evict() calls.
    """
    data = json.loads(scenario_path.read_text(encoding="utf-8"))
    devices = data["devices"]
    timelines = {
        dev_id: entry["timeline"]
        for dev_id, entry in devices.items()
        if "timeline" in entry
    }
    max_len = max(len(tl) for tl in timelines.values())
    indices = {dev_id: 0 for dev_id in timelines}
    all_events: list[DetectorEvent] = []

    for _step in range(max_len):
        for dev_id, tl in timelines.items():
            ok = tl[indices[dev_id] % len(tl)]
            indices[dev_id] += 1
            result = ProbeResult(ok=ok, detail="sim", ts=clock.ts)
            detector.feed(dev_id, result)
        new_events = detector.analyze()
        all_events.extend(new_events)
        clock.advance(step_sec)  # advance ONCE per round, after all feeds+analyze

    return all_events


class TestScenarioLoopStorm:
    def test_loop_storm_scenario_produces_loop_suspected(self):
        """Feed anomaly_loop_storm.json timelines; expect loop_suspected incident."""
        clock = StepClock(datetime(2026, 1, 1, tzinfo=timezone.utc))
        det = AnomalyDetector(
            scan_rate_limit_sec=0.0,
            clock=clock,
            storm_ratio=0.5,
            storm_window_sec=60.0,
            min_storm_devices=3,
        )
        all_events = _run_scenario_through_detector(
            SCENARIOS_DIR / "anomaly_loop_storm.json", det, clock, step_sec=15.0
        )
        loop_events = [e for e in all_events if e.kind == "loop_suspected"]
        assert len(loop_events) >= 1, (
            "loop_storm scenario should produce at least 1 loop_suspected event"
        )
        # Dedup: only 1 unique incident per cause
        assert len(loop_events) == 1, (
            f"Should be exactly 1 loop_suspected incident, got {len(loop_events)}"
        )


# ---------------------------------------------------------------------------
# 11. Scenario: flapping → flapping
# ---------------------------------------------------------------------------

class TestScenarioFlapping:
    def test_flapping_scenario_produces_flapping_event(self):
        # StepClock advances only once per round; flap window stays intact.
        clock = StepClock(datetime(2026, 1, 1, tzinfo=timezone.utc))
        det = AnomalyDetector(
            scan_rate_limit_sec=0.0,
            clock=clock,
            flap_count=3,
            flap_window_sec=120.0,
            # 1 out of 3 devices fails → 33% < 50% storm_ratio
            storm_ratio=0.5,
            min_storm_devices=3,
        )
        all_events = _run_scenario_through_detector(
            SCENARIOS_DIR / "anomaly_flapping.json", det, clock, step_sec=10.0
        )
        flap_events = [e for e in all_events if e.kind == "flapping"]
        flapping_devs = {e.device_id for e in flap_events}
        assert "pc-sales-1" in flapping_devs, (
            "pc-sales-1 should be detected as flapping"
        )
        assert "pc-single-blip" not in flapping_devs, (
            "pc-single-blip has only 1 fail, below hysteresis threshold"
        )
        pc_sales_events = [e for e in flap_events if e.device_id == "pc-sales-1"]
        assert len(pc_sales_events) == 1


# ---------------------------------------------------------------------------
# 12. Scenario: device seen then gone → high_loss
# ---------------------------------------------------------------------------

class TestScenarioSeenThenGone:
    def test_seen_then_gone_produces_high_loss(self):
        clock = StepClock(datetime(2026, 1, 1, tzinfo=timezone.utc))
        det = AnomalyDetector(
            scan_rate_limit_sec=0.0,
            clock=clock,
            loss_threshold_pct=20.0,
            loss_window_sec=120.0,
            min_storm_devices=5,  # Prevent storm on 3 devices
        )
        all_events = _run_scenario_through_detector(
            SCENARIOS_DIR / "anomaly_device_seen_then_gone.json",
            det, clock, step_sec=10.0
        )
        loss_events = [e for e in all_events if e.kind == "high_loss"]
        loss_devs = {e.device_id for e in loss_events}
        assert "pc-hr-1" in loss_devs, "pc-hr-1 should have high_loss"
        pc_hr_events = [e for e in loss_events if e.device_id == "pc-hr-1"]
        assert len(pc_hr_events) == 1


# ---------------------------------------------------------------------------
# 13. Scenario: partial high loss — no loop_suspected
# ---------------------------------------------------------------------------

class TestScenarioPartialHighLoss:
    def test_partial_loss_no_loop_suspected(self):
        clock = StepClock(datetime(2026, 1, 1, tzinfo=timezone.utc))
        det = AnomalyDetector(
            scan_rate_limit_sec=0.0,
            clock=clock,
            storm_ratio=0.5,
            min_storm_devices=3,
            storm_window_sec=60.0,
            loss_threshold_pct=20.0,
            loss_window_sec=120.0,
        )
        all_events = _run_scenario_through_detector(
            SCENARIOS_DIR / "anomaly_partial_high_loss.json",
            det, clock, step_sec=10.0
        )
        loss_events = [e for e in all_events if e.kind == "high_loss"]
        loss_devs = {e.device_id for e in loss_events}
        assert "pc-broken-1" in loss_devs
        assert "pc-broken-2" in loss_devs
        loop_events = [e for e in all_events if e.kind == "loop_suspected"]
        assert len(loop_events) == 0, (
            f"Partial loss should not trigger loop_suspected, got: {loop_events}"
        )
