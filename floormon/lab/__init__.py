"""floormon.lab — Scenario runner for local simulation and testing.

The lab provides:
  ScenarioRunner  — loads a JSON scenario, manages per-device state file,
                    and builds a SimProbe configured from the scenario.
  CLI             — `python -m floormon.lab down <device_id>`
                              `python -m floormon.lab up   <device_id>`
                              `python -m floormon.lab status`

Scenario files live in floormon/lab/scenarios/ and are plain JSON.
See scenarios/meeting_room_outage.json for the format.
"""
from floormon.lab.runner import ScenarioRunner

__all__ = ["ScenarioRunner"]
