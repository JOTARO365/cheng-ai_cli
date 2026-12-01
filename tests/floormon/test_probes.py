"""Tests for floormon.probes — Status, ProbeResult, SimProbe, RealProbe.

Test structure:
  1. Status enum — severity ordering and worst() aggregation
  2. ProbeResult — basic construction and status() helper
  3. Contract tests — parametrised over SimProbe and RealProbe; both must
     satisfy the Probe Protocol (AF §5.2 acceptance criterion)
  4. SimProbe unit tests — timelines, overrides, injectable clock
  5. RealProbe unit tests — wraps ping_host(); uses monkeypatch to avoid
     real network calls and real sleep

Injectable clock pattern:
    fixed_ts = datetime(2026, 1, 1, tzinfo=timezone.utc)
    probe = SimProbe(clock=lambda: fixed_ts)
    result = probe.check("dev-1")
    assert result.ts == fixed_ts    # no sleep, deterministic
"""
from __future__ import annotations

import pytest
from datetime import datetime, timezone
from typing import Callable
from unittest.mock import patch

from floormon.probes.base import Probe, ProbeResult, Status
from floormon.probes.sim import SimProbe
from floormon.probes.real import RealProbe


# ---------------------------------------------------------------------------
# Helpers / fixtures
# ---------------------------------------------------------------------------

FIXED_TS = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)


def fixed_clock() -> datetime:
    return FIXED_TS


def _make_sim(timelines=None, overrides=None) -> SimProbe:
    return SimProbe(timelines=timelines, clock=fixed_clock, overrides=overrides)


def _make_real(host: str = "127.0.0.1") -> RealProbe:
    return RealProbe(host=host, timeout_ms=500, clock=fixed_clock)


# ---------------------------------------------------------------------------
# 1. Status enum
# ---------------------------------------------------------------------------

class TestStatus:
    def test_values_exist(self):
        assert Status.OK.value == "OK"
        assert Status.WARN.value == "WARN"
        assert Status.DOWN.value == "DOWN"
        assert Status.UNKNOWN.value == "UNKNOWN"

    def test_severity_ordering(self):
        # DOWN > WARN > UNKNOWN > OK (§5.1)
        assert Status.OK < Status.UNKNOWN
        assert Status.UNKNOWN < Status.WARN
        assert Status.WARN < Status.DOWN
        assert not (Status.DOWN < Status.OK)

    def test_worst_empty_returns_unknown(self):
        assert Status.worst([]) is Status.UNKNOWN

    def test_worst_single(self):
        assert Status.worst([Status.OK]) is Status.OK
        assert Status.worst([Status.DOWN]) is Status.DOWN

    def test_worst_mixed(self):
        assert Status.worst([Status.OK, Status.WARN, Status.DOWN]) is Status.DOWN
        assert Status.worst([Status.OK, Status.WARN]) is Status.WARN
        assert Status.worst([Status.OK, Status.UNKNOWN]) is Status.UNKNOWN

    def test_down_wins_over_warn(self):
        assert Status.DOWN > Status.WARN

    def test_status_is_string_compatible(self):
        # Status extends str so it can be used in format strings / JSON
        assert isinstance(Status.OK, str)
        assert Status.OK == "OK"


# ---------------------------------------------------------------------------
# 2. ProbeResult
# ---------------------------------------------------------------------------

class TestProbeResult:
    def test_ok_true_gives_ok_status(self):
        r = ProbeResult(ok=True, detail="fine", ts=FIXED_TS)
        assert r.status() is Status.OK

    def test_ok_false_gives_down_status(self):
        r = ProbeResult(ok=False, detail="timeout", ts=FIXED_TS)
        assert r.status() is Status.DOWN

    def test_latency_ms_optional(self):
        r = ProbeResult(ok=True, detail="ok", ts=FIXED_TS)
        assert r.latency_ms is None

    def test_latency_ms_set(self):
        r = ProbeResult(ok=True, detail="ok", ts=FIXED_TS, latency_ms=42)
        assert r.latency_ms == 42

    def test_ts_stored(self):
        r = ProbeResult(ok=True, detail="ok", ts=FIXED_TS)
        assert r.ts == FIXED_TS


# ---------------------------------------------------------------------------
# 3. Contract tests — shared by SimProbe and RealProbe
# ---------------------------------------------------------------------------
#
# Every implementation must:
#  (a) satisfy the Probe Protocol (isinstance check with @runtime_checkable)
#  (b) return ProbeResult from check()
#  (c) accept device_id as the first argument
#  (d) never raise
#  (e) return a timezone-aware ts

def _make_real_mocked_ok(device_id: str = "dev-1") -> RealProbe:
    """RealProbe whose underlying ping always succeeds (mocked)."""
    from collectors.ping import PingResult

    probe = _make_real()
    with patch("floormon.probes.real.ping_host") as mock_ping:
        mock_ping.return_value = PingResult(host="127.0.0.1", alive=True, latency_ms=5.0)
        # We need the patch to be active when check() is called, so we return
        # a function-based fixture instead — handled via parametrize below.
    return probe


@pytest.fixture(params=["sim", "real"])
def probe_and_ok_result(request):
    """Yield (probe, expected_ok) for each implementation.

    For RealProbe we patch ping_host so the test stays deterministic and fast.
    """
    from collectors.ping import PingResult

    if request.param == "sim":
        probe = _make_sim(timelines={"dev-1": [True]})
        yield probe
    else:  # real
        probe = _make_real()
        with patch("floormon.probes.real.ping_host") as mock_ping:
            mock_ping.return_value = PingResult(
                host="127.0.0.1", alive=True, latency_ms=5.0
            )
            yield probe


@pytest.fixture(params=["sim", "real"])
def probe_and_fail_result(request):
    """Yield probe configured to return ok=False."""
    from collectors.ping import PingResult

    if request.param == "sim":
        probe = _make_sim(timelines={"dev-1": [False]})
        yield probe
    else:
        probe = _make_real()
        with patch("floormon.probes.real.ping_host") as mock_ping:
            mock_ping.return_value = PingResult(
                host="127.0.0.1", alive=False, latency_ms=None
            )
            yield probe


class TestProbeContract:
    """Single contract test suite shared by both SimProbe and RealProbe."""

    def test_satisfies_probe_protocol(self):
        # isinstance with @runtime_checkable confirms structural compatibility
        sim = _make_sim()
        real = _make_real()
        assert isinstance(sim, Probe)
        assert isinstance(real, Probe)

    def test_check_returns_probe_result_ok(self, probe_and_ok_result):
        probe = probe_and_ok_result
        result = probe.check("dev-1")
        assert isinstance(result, ProbeResult)
        assert result.ok is True

    def test_check_returns_probe_result_fail(self, probe_and_fail_result):
        probe = probe_and_fail_result
        result = probe.check("dev-1")
        assert isinstance(result, ProbeResult)
        assert result.ok is False

    def test_check_ts_is_timezone_aware(self, probe_and_ok_result):
        probe = probe_and_ok_result
        result = probe.check("dev-1")
        assert result.ts.tzinfo is not None

    def test_check_detail_is_string(self, probe_and_ok_result):
        probe = probe_and_ok_result
        result = probe.check("dev-1")
        assert isinstance(result.detail, str)
        assert result.detail  # non-empty

    def test_check_does_not_raise_on_unknown_device(self):
        """check() MUST NOT raise for any device_id (AF §5.2 contract)."""
        from collectors.ping import PingResult

        sim = _make_sim()  # no timelines
        result = sim.check("completely-unknown-device")
        assert isinstance(result, ProbeResult)

        real = _make_real()
        with patch("floormon.probes.real.ping_host") as mock_ping:
            mock_ping.return_value = PingResult(
                host="127.0.0.1", alive=True, latency_ms=1.0
            )
            result_real = real.check("completely-unknown-device")
            assert isinstance(result_real, ProbeResult)

    def test_check_does_not_raise_on_exception_from_ping(self):
        """RealProbe must catch exceptions from ping_host."""
        real = _make_real()
        with patch("floormon.probes.real.ping_host", side_effect=RuntimeError("boom")):
            result = real.check("dev-1")
            assert isinstance(result, ProbeResult)
            assert result.ok is False
            assert "boom" in result.detail


# ---------------------------------------------------------------------------
# 4. SimProbe unit tests
# ---------------------------------------------------------------------------

class TestSimProbe:
    def test_timeline_advances_on_each_check(self):
        probe = _make_sim(timelines={"d": [True, False, True]})
        assert probe.check("d").ok is True
        assert probe.check("d").ok is False
        assert probe.check("d").ok is True

    def test_timeline_wraps_around(self):
        probe = _make_sim(timelines={"d": [True, False]})
        for _ in range(3):
            assert probe.check("d").ok is True
            assert probe.check("d").ok is False

    def test_unknown_device_defaults_to_ok(self):
        probe = _make_sim()
        assert probe.check("not-in-scenario").ok is True

    def test_mark_down_overrides_timeline(self):
        probe = _make_sim(timelines={"d": [True, True, True]})
        probe.mark_down("d")
        for _ in range(5):
            assert probe.check("d").ok is False

    def test_mark_up_removes_override(self):
        probe = _make_sim(timelines={"d": [True, True]})
        probe.mark_down("d")
        assert probe.check("d").ok is False
        probe.mark_up("d")
        assert probe.check("d").ok is True  # resumes timeline from index 0

    def test_mark_down_unknown_device(self):
        probe = _make_sim()
        probe.mark_down("unknown")
        assert probe.check("unknown").ok is False

    def test_injectable_clock(self):
        ts1 = datetime(2026, 1, 1, tzinfo=timezone.utc)
        ts2 = datetime(2026, 1, 2, tzinfo=timezone.utc)
        times = iter([ts1, ts2])
        probe = SimProbe(clock=lambda: next(times))
        r1 = probe.check("x")
        r2 = probe.check("x")
        assert r1.ts == ts1
        assert r2.ts == ts2

    def test_set_timeline_replaces_existing(self):
        probe = _make_sim(timelines={"d": [True, True]})
        probe.set_timeline("d", [False, False])
        assert probe.check("d").ok is False

    def test_set_timeline_empty_raises(self):
        probe = _make_sim()
        with pytest.raises(ValueError, match="must not be empty"):
            probe.set_timeline("d", [])

    def test_multiple_devices_independent(self):
        probe = _make_sim(timelines={
            "a": [True, False],
            "b": [False, True],
        })
        # advance a once
        assert probe.check("a").ok is True
        # b should still be at index 0
        assert probe.check("b").ok is False

    def test_detail_contains_state(self):
        probe = _make_sim(timelines={"d": [True]})
        result = probe.check("d")
        assert "sim" in result.detail

        probe.mark_down("d")
        result = probe.check("d")
        assert "down" in result.detail


# ---------------------------------------------------------------------------
# 5. RealProbe unit tests
# ---------------------------------------------------------------------------

class TestRealProbe:
    def test_empty_host_raises(self):
        with pytest.raises(ValueError):
            RealProbe(host="")

    def test_ok_ping_returns_ok_result(self):
        from collectors.ping import PingResult

        probe = _make_real()
        with patch("floormon.probes.real.ping_host") as mock_ping:
            mock_ping.return_value = PingResult(
                host="127.0.0.1", alive=True, latency_ms=3.5
            )
            result = probe.check("dev-1")
        assert result.ok is True
        assert result.latency_ms == 4  # rounds 3.5 → 4

    def test_failed_ping_returns_fail_result(self):
        from collectors.ping import PingResult

        probe = _make_real()
        with patch("floormon.probes.real.ping_host") as mock_ping:
            mock_ping.return_value = PingResult(
                host="127.0.0.1", alive=False, latency_ms=None
            )
            result = probe.check("dev-1")
        assert result.ok is False
        assert result.latency_ms is None
        assert "127.0.0.1" in result.detail

    def test_injectable_clock_used(self):
        from collectors.ping import PingResult

        probe = _make_real()
        with patch("floormon.probes.real.ping_host") as mock_ping:
            mock_ping.return_value = PingResult(
                host="127.0.0.1", alive=True, latency_ms=1.0
            )
            result = probe.check("dev-1")
        assert result.ts == FIXED_TS

    def test_latency_none_when_zero_ms(self):
        from collectors.ping import PingResult

        probe = _make_real()
        with patch("floormon.probes.real.ping_host") as mock_ping:
            mock_ping.return_value = PingResult(
                host="127.0.0.1", alive=True, latency_ms=0.4
            )
            result = probe.check("dev-1")
        # 0.4 rounds to 0
        assert result.latency_ms == 0

    def test_ping_host_called_with_configured_host(self):
        from collectors.ping import PingResult

        probe = RealProbe(host="192.168.1.1", timeout_ms=2000, clock=fixed_clock)
        with patch("floormon.probes.real.ping_host") as mock_ping:
            mock_ping.return_value = PingResult(
                host="192.168.1.1", alive=True, latency_ms=5.0
            )
            probe.check("dev-99")
            mock_ping.assert_called_once_with("192.168.1.1", 2000)
