"""ScenarioRunner — loads a lab scenario and manages simulation state.

Scenario JSON format (see scenarios/*.json for examples):
{
    "scenario": "human-readable name",
    "description": "...",
    "devices": {
        "device-id-1": {
            "timeline": [true, false, false, true],  // ok/fail sequence (wraps)
            "critical": true
        },
        "device-id-2": {
            "timeline": [true, true, true]
        }
    }
}

State file (sim_state.json next to the scenario, or at a custom path):
  Stores manual overrides as {"device-id": false, ...}.
  false = forced DOWN, absent = follow timeline / default ok.

This is intentionally simple: no DB dependency so the lab works without
PostgreSQL running (T-02 is not a prerequisite for T-01's lab).
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

from floormon.probes.sim import SimProbe

log = logging.getLogger(__name__)

# State file name placed beside the scenario file
_STATE_FILENAME = "sim_state.json"


class ScenarioRunner:
    """Loads a scenario and manages per-device simulation state.

    Args:
        scenario_path:  Path to a scenario JSON file.
        state_path:     Where to persist override state.  Defaults to
                        sim_state.json beside the scenario file.
    """

    def __init__(
        self,
        scenario_path: Path,
        state_path: Optional[Path] = None,
    ) -> None:
        self._scenario_path = Path(scenario_path)
        self._scenario = self._load_scenario(self._scenario_path)
        self._state_path = (
            Path(state_path)
            if state_path is not None
            else self._scenario_path.parent / _STATE_FILENAME
        )
        # Overrides: device_id -> ok (False = forced DOWN)
        self._overrides: dict[str, bool] = self._load_state()

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------

    @property
    def name(self) -> str:
        return self._scenario.get("scenario", self._scenario_path.stem)

    @property
    def device_ids(self) -> list[str]:
        return list(self._scenario.get("devices", {}).keys())

    # ------------------------------------------------------------------
    # Manual down/up control
    # ------------------------------------------------------------------

    def mark_down(self, device_id: str) -> None:
        """Force device to DOWN in the persistent state."""
        self._overrides[device_id] = False
        self._save_state()
        log.info("lab: %s marked DOWN in scenario %r", device_id, self.name)

    def mark_up(self, device_id: str) -> None:
        """Remove override so device resumes its timeline (or defaults to ok)."""
        removed = self._overrides.pop(device_id, None)
        if removed is not None or device_id in self._overrides:
            self._save_state()
        log.info("lab: %s marked UP in scenario %r", device_id, self.name)

    def reset(self) -> None:
        """Remove all manual overrides."""
        self._overrides.clear()
        self._save_state()
        log.info("lab: all overrides cleared for scenario %r", self.name)

    def get_overrides(self) -> dict[str, bool]:
        """Return a copy of the current overrides map."""
        return dict(self._overrides)

    # ------------------------------------------------------------------
    # Build a SimProbe from this scenario
    # ------------------------------------------------------------------

    def build_probe(
        self,
        clock: Optional[Callable[[], datetime]] = None,
    ) -> SimProbe:
        """Create a SimProbe configured with this scenario's timelines + overrides.

        Args:
            clock:  Injectable clock for tests (default: datetime.now UTC).
        """
        timelines: dict[str, list[bool]] = {}
        for device_id, entry in self._scenario.get("devices", {}).items():
            if "timeline" in entry:
                raw = entry["timeline"]
                if not isinstance(raw, list) or not raw:
                    log.warning(
                        "lab: timeline for %r is empty/invalid, skipping", device_id
                    )
                    continue
                timelines[device_id] = [bool(v) for v in raw]

        probe = SimProbe(timelines=timelines, clock=clock)
        # Apply persisted overrides
        for device_id, ok in self._overrides.items():
            if not ok:
                probe.mark_down(device_id)
        return probe

    def reload_state(self) -> None:
        """Re-read sim_state.json into the in-memory overrides map.

        WHY: `lab down/up` writes the state file from a separate process.
        Call this before each probe cycle so changes are picked up without
        rebuilding the SimProbe (which would reset timeline indices).
        """
        self._overrides = self._load_state()

    def update_probe_overrides(self, probe: SimProbe) -> None:
        """Re-read state file and sync overrides to an existing probe.

        WHY this instead of build_probe() per cycle: rebuilding a new SimProbe
        resets _indices to 0, so timeline scenarios never advance beyond the
        first step.  This method reloads only the override diff and applies it
        to the live probe object — timelines continue uninterrupted.
        """
        old_overrides = dict(self._overrides)
        self.reload_state()
        new_overrides = self._overrides

        # Apply new / changed overrides.
        for device_id, ok in new_overrides.items():
            if not ok:
                probe.mark_down(device_id)
            else:
                probe.mark_up(device_id)

        # Remove overrides that were deleted (device came back via lab up).
        for device_id in old_overrides:
            if device_id not in new_overrides:
                probe.mark_up(device_id)

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _load_scenario(path: Path) -> dict:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"Cannot load scenario {path}: {exc}") from exc

    def _load_state(self) -> dict[str, bool]:
        if not self._state_path.exists():
            return {}
        try:
            data = json.loads(self._state_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {str(k): bool(v) for k, v in data.items()}
        except (OSError, json.JSONDecodeError) as exc:
            log.warning("lab: cannot read state file %s: %s", self._state_path, exc)
        return {}

    def _save_state(self) -> None:
        try:
            self._state_path.write_text(
                json.dumps(self._overrides, indent=2),
                encoding="utf-8",
            )
        except OSError as exc:
            log.warning("lab: cannot write state file %s: %s", self._state_path, exc)
