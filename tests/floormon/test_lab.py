"""Tests for floormon.lab — ScenarioRunner and CLI (__main__).

Test structure:
  1. ScenarioRunner loading and properties
  2. mark_down / mark_up — override and state file persistence
  3. reset — clears all overrides
  4. build_probe — timelines and overrides wired into SimProbe
  5. CLI (__main__) — single command down/up/status/reset
  6. Edge cases — missing scenario, corrupt state file

Injectable clock usage:
    runner.build_probe(clock=fixed_clock) → SimProbe with fixed ts
"""
from __future__ import annotations

import json
import pytest
from datetime import datetime, timezone
from pathlib import Path

from floormon.lab.runner import ScenarioRunner, _STATE_FILENAME
from floormon.probes.sim import SimProbe


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

FIXED_TS = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)


def fixed_clock() -> datetime:
    return FIXED_TS


SIMPLE_SCENARIO = {
    "scenario": "test-scenario",
    "description": "Unit test scenario",
    "devices": {
        "dev-a": {"timeline": [True, True, False], "critical": True},
        "dev-b": {"timeline": [False, True], "critical": False},
    },
}


@pytest.fixture
def scenario_dir(tmp_path: Path) -> Path:
    """Return a temp dir with a valid scenario JSON."""
    return tmp_path


@pytest.fixture
def scenario_file(scenario_dir: Path) -> Path:
    """Write a simple scenario and return its path."""
    p = scenario_dir / "test_scenario.json"
    p.write_text(json.dumps(SIMPLE_SCENARIO), encoding="utf-8")
    return p


@pytest.fixture
def runner(scenario_file: Path) -> ScenarioRunner:
    return ScenarioRunner(scenario_file)


# ---------------------------------------------------------------------------
# 1. Loading and properties
# ---------------------------------------------------------------------------

class TestScenarioRunnerLoad:
    def test_name_from_scenario_key(self, runner: ScenarioRunner):
        assert runner.name == "test-scenario"

    def test_device_ids_match_scenario(self, runner: ScenarioRunner):
        ids = runner.device_ids
        assert "dev-a" in ids
        assert "dev-b" in ids
        assert len(ids) == 2

    def test_missing_scenario_raises(self, tmp_path: Path):
        with pytest.raises(ValueError, match="Cannot load scenario"):
            ScenarioRunner(tmp_path / "does_not_exist.json")

    def test_corrupt_scenario_raises(self, tmp_path: Path):
        p = tmp_path / "bad.json"
        p.write_text("{not valid json", encoding="utf-8")
        with pytest.raises(ValueError, match="Cannot load scenario"):
            ScenarioRunner(p)

    def test_state_file_default_location(self, scenario_file: Path):
        runner = ScenarioRunner(scenario_file)
        expected = scenario_file.parent / _STATE_FILENAME
        assert runner._state_path == expected

    def test_custom_state_path(self, scenario_file: Path, tmp_path: Path):
        custom = tmp_path / "my_state.json"
        runner = ScenarioRunner(scenario_file, state_path=custom)
        assert runner._state_path == custom


# ---------------------------------------------------------------------------
# 2. mark_down / mark_up
# ---------------------------------------------------------------------------

class TestMarkDownUp:
    def test_mark_down_adds_override(self, runner: ScenarioRunner):
        runner.mark_down("dev-a")
        assert "dev-a" in runner.get_overrides()
        assert runner.get_overrides()["dev-a"] is False

    def test_mark_up_removes_override(self, runner: ScenarioRunner):
        runner.mark_down("dev-a")
        runner.mark_up("dev-a")
        assert "dev-a" not in runner.get_overrides()

    def test_mark_up_nonexistent_does_not_raise(self, runner: ScenarioRunner):
        runner.mark_up("not-in-overrides")  # should not raise

    def test_state_file_written_on_mark_down(
        self, runner: ScenarioRunner, scenario_dir: Path
    ):
        runner.mark_down("dev-a")
        state_file = scenario_dir / _STATE_FILENAME
        assert state_file.exists()
        saved = json.loads(state_file.read_text(encoding="utf-8"))
        assert "dev-a" in saved

    def test_state_file_updated_on_mark_up(
        self, runner: ScenarioRunner, scenario_dir: Path
    ):
        runner.mark_down("dev-a")
        runner.mark_up("dev-a")
        state_file = scenario_dir / _STATE_FILENAME
        saved = json.loads(state_file.read_text(encoding="utf-8"))
        assert "dev-a" not in saved

    def test_state_persists_across_runner_instances(
        self, scenario_file: Path
    ):
        r1 = ScenarioRunner(scenario_file)
        r1.mark_down("dev-a")

        r2 = ScenarioRunner(scenario_file)
        assert "dev-a" in r2.get_overrides()

    def test_mark_down_unknown_device_allowed(self, runner: ScenarioRunner):
        """The runner allows overriding devices not in scenario (dynamic envs)."""
        runner.mark_down("new-device")
        assert runner.get_overrides()["new-device"] is False


# ---------------------------------------------------------------------------
# 3. reset
# ---------------------------------------------------------------------------

class TestReset:
    def test_reset_clears_all_overrides(self, runner: ScenarioRunner):
        runner.mark_down("dev-a")
        runner.mark_down("dev-b")
        runner.reset()
        assert runner.get_overrides() == {}

    def test_reset_updates_state_file(
        self, runner: ScenarioRunner, scenario_dir: Path
    ):
        runner.mark_down("dev-a")
        runner.reset()
        state_file = scenario_dir / _STATE_FILENAME
        saved = json.loads(state_file.read_text(encoding="utf-8"))
        assert saved == {}


# ---------------------------------------------------------------------------
# 4. build_probe
# ---------------------------------------------------------------------------

class TestBuildProbe:
    def test_returns_sim_probe(self, runner: ScenarioRunner):
        probe = runner.build_probe()
        assert isinstance(probe, SimProbe)

    def test_timeline_in_probe(self, runner: ScenarioRunner):
        probe = runner.build_probe(clock=fixed_clock)
        # dev-a timeline: [True, True, False]
        assert probe.check("dev-a").ok is True
        assert probe.check("dev-a").ok is True
        assert probe.check("dev-a").ok is False

    def test_overrides_applied_to_probe(self, runner: ScenarioRunner):
        runner.mark_down("dev-a")
        probe = runner.build_probe(clock=fixed_clock)
        # override takes priority over timeline
        for _ in range(5):
            assert probe.check("dev-a").ok is False

    def test_injectable_clock_used(self, runner: ScenarioRunner):
        probe = runner.build_probe(clock=fixed_clock)
        result = probe.check("dev-a")
        assert result.ts == FIXED_TS

    def test_scenario_with_no_timelines(self, tmp_path: Path):
        p = tmp_path / "no_timelines.json"
        p.write_text(json.dumps({
            "scenario": "empty",
            "devices": {"d": {"critical": False}},
        }), encoding="utf-8")
        runner = ScenarioRunner(p)
        probe = runner.build_probe(clock=fixed_clock)
        # No timeline → default ok=True
        assert probe.check("d").ok is True


# ---------------------------------------------------------------------------
# 5. CLI (__main__)
# ---------------------------------------------------------------------------

class TestLabCLI:
    def test_down_command(self, scenario_file: Path):
        from floormon.lab.__main__ import main

        rc = main(["down", "dev-a", "--scenario", str(scenario_file)])
        assert rc == 0
        # Verify state file was written
        state_file = scenario_file.parent / _STATE_FILENAME
        assert state_file.exists()
        saved = json.loads(state_file.read_text())
        assert "dev-a" in saved

    def test_up_command(self, scenario_file: Path):
        from floormon.lab.__main__ import main

        # First mark down
        main(["down", "dev-a", "--scenario", str(scenario_file)])
        # Then mark up
        rc = main(["up", "dev-a", "--scenario", str(scenario_file)])
        assert rc == 0
        state_file = scenario_file.parent / _STATE_FILENAME
        saved = json.loads(state_file.read_text())
        assert "dev-a" not in saved

    def test_status_command(self, scenario_file: Path, capsys):
        from floormon.lab.__main__ import main

        main(["down", "dev-a", "--scenario", str(scenario_file)])
        rc = main(["status", "--scenario", str(scenario_file)])
        assert rc == 0
        captured = capsys.readouterr()
        assert "dev-a" in captured.out
        assert "DOWN" in captured.out

    def test_status_no_overrides(self, scenario_file: Path, capsys):
        from floormon.lab.__main__ import main

        rc = main(["status", "--scenario", str(scenario_file)])
        assert rc == 0
        captured = capsys.readouterr()
        assert "no overrides" in captured.out

    def test_reset_command(self, scenario_file: Path, capsys):
        from floormon.lab.__main__ import main

        main(["down", "dev-a", "--scenario", str(scenario_file)])
        rc = main(["reset", "--scenario", str(scenario_file)])
        assert rc == 0
        state_file = scenario_file.parent / _STATE_FILENAME
        saved = json.loads(state_file.read_text())
        assert saved == {}

    def test_missing_scenario_exits_1(self, tmp_path: Path):
        from floormon.lab.__main__ import main

        with pytest.raises(SystemExit) as exc_info:
            main(["down", "dev-a", "--scenario", str(tmp_path / "missing.json")])
        assert exc_info.value.code == 1

    def test_down_then_probe_check_returns_fail(self, scenario_file: Path):
        """Integration: CLI marks down → build_probe → check returns ok=False."""
        from floormon.lab.__main__ import main

        main(["down", "dev-a", "--scenario", str(scenario_file)])
        runner = ScenarioRunner(scenario_file)
        probe = runner.build_probe(clock=fixed_clock)
        assert probe.check("dev-a").ok is False

    def test_up_then_probe_check_returns_ok(self, scenario_file: Path):
        """Integration: CLI marks down then up → build_probe → check ok."""
        from floormon.lab.__main__ import main

        main(["down", "dev-a", "--scenario", str(scenario_file)])
        main(["up", "dev-a", "--scenario", str(scenario_file)])
        runner = ScenarioRunner(scenario_file)
        probe = runner.build_probe(clock=fixed_clock)
        # dev-a timeline starts with True
        assert probe.check("dev-a").ok is True


# ---------------------------------------------------------------------------
# 6. Edge cases
# ---------------------------------------------------------------------------

class TestEdgeCases:
    def test_corrupt_state_file_does_not_crash_runner(
        self, scenario_file: Path, scenario_dir: Path
    ):
        """Corrupt state file → runner starts with empty overrides, no crash."""
        (scenario_dir / _STATE_FILENAME).write_text("{bad json", encoding="utf-8")
        runner = ScenarioRunner(scenario_file)
        assert runner.get_overrides() == {}

    def test_get_overrides_returns_copy(self, runner: ScenarioRunner):
        """Mutations to the returned dict must not affect internal state."""
        runner.mark_down("dev-a")
        copy = runner.get_overrides()
        copy["evil-key"] = False
        assert "evil-key" not in runner.get_overrides()

    def test_empty_timeline_in_scenario_is_skipped(self, tmp_path: Path):
        p = tmp_path / "bad_timeline.json"
        p.write_text(json.dumps({
            "scenario": "bad",
            "devices": {
                "dev-x": {"timeline": []},
                "dev-y": {"timeline": [True]},
            },
        }), encoding="utf-8")
        # Should not raise
        runner = ScenarioRunner(p)
        probe = runner.build_probe(clock=fixed_clock)
        # dev-x had bad timeline → unknown device → ok=True
        assert probe.check("dev-x").ok is True
        # dev-y timeline is fine
        assert probe.check("dev-y").ok is True


# ---------------------------------------------------------------------------
# 7. reload_state / update_probe_overrides (FX-73)
# ---------------------------------------------------------------------------

class TestReloadStateAndUpdateProbeOverrides:
    """update_probe_overrides must re-read sim_state.json and sync to live probe.

    WHY these tests: the core FX-73 bug was that build_probe() was called each
    cycle, resetting timeline indices.  The fix is to call update_probe_overrides()
    which diffs the new state file against the in-memory overrides and applies only
    the diff to the existing probe object — timelines continue uninterrupted.
    """

    def test_reload_state_picks_up_external_write(
        self, scenario_file: Path, scenario_dir: Path
    ):
        """reload_state() picks up a state file written by another process."""
        runner = ScenarioRunner(scenario_file)
        assert runner.get_overrides() == {}

        # Simulate `lab down dev-a` from another process (direct state-file write).
        state_path = scenario_dir / _STATE_FILENAME
        state_path.write_text(json.dumps({"dev-a": False}), encoding="utf-8")

        runner.reload_state()
        assert runner.get_overrides() == {"dev-a": False}

    def test_update_probe_overrides_marks_down(
        self, scenario_file: Path, scenario_dir: Path
    ):
        """update_probe_overrides marks a device down in the existing probe."""
        runner = ScenarioRunner(scenario_file)
        probe = runner.build_probe(clock=fixed_clock)
        assert probe.check("dev-a").ok is True  # starts ok

        # Another process marks dev-a down.
        (scenario_dir / _STATE_FILENAME).write_text(
            json.dumps({"dev-a": False}), encoding="utf-8"
        )

        runner.update_probe_overrides(probe)
        assert probe.check("dev-a").ok is False

    def test_update_probe_overrides_marks_up_when_removed(
        self, scenario_file: Path, scenario_dir: Path
    ):
        """update_probe_overrides clears a down override when the state file no longer has it."""
        runner = ScenarioRunner(scenario_file)
        runner.mark_down("dev-a")

        probe = runner.build_probe(clock=fixed_clock)
        assert probe.check("dev-a").ok is False  # starts down

        # Another process brings dev-a back (removes from state file).
        (scenario_dir / _STATE_FILENAME).write_text(json.dumps({}), encoding="utf-8")

        runner.update_probe_overrides(probe)
        assert probe.check("dev-a").ok is True

    def test_update_probe_overrides_does_not_rebuild_probe(
        self, scenario_file: Path
    ):
        """update_probe_overrides returns None; the same probe object is modified."""
        runner = ScenarioRunner(scenario_file)
        probe = runner.build_probe(clock=fixed_clock)
        probe_id = id(probe)

        result = runner.update_probe_overrides(probe)

        # Method must return None (not a new probe).
        assert result is None
        # Same object — not replaced.
        assert id(probe) == probe_id
