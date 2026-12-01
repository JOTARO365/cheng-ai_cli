"""CLI for the CHENG Floor Monitor lab scenario runner.

Usage:
    python -m floormon.lab down  <device_id> [--scenario <path>]
    python -m floormon.lab up    <device_id> [--scenario <path>]
    python -m floormon.lab status            [--scenario <path>]
    python -m floormon.lab reset             [--scenario <path>]

If --scenario is omitted the first *.json in floormon/lab/scenarios/ is used.
The state file sim_state.json is written beside the chosen scenario file.

Exit codes:
    0  success
    1  usage error or scenario not found
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def _default_scenario() -> Path:
    """Return path to first scenario in the built-in scenarios folder."""
    here = Path(__file__).parent
    scenarios_dir = here / "scenarios"
    files = sorted(scenarios_dir.glob("*.json"))
    if not files:
        raise FileNotFoundError(
            f"No scenario files found in {scenarios_dir}. "
            "Pass --scenario <path> to specify one."
        )
    return files[0]


def _build_runner(scenario_path: str | None):
    """Import lazily to keep startup fast."""
    from floormon.lab.runner import ScenarioRunner

    path = Path(scenario_path) if scenario_path else _default_scenario()
    if not path.exists():
        print(f"error: scenario not found: {path}", file=sys.stderr)
        sys.exit(1)
    return ScenarioRunner(path)


def cmd_down(args: argparse.Namespace) -> int:
    runner = _build_runner(args.scenario)
    runner.mark_down(args.device_id)
    print(f"DOWN  {args.device_id}  (scenario: {runner.name})")
    return 0


def cmd_up(args: argparse.Namespace) -> int:
    runner = _build_runner(args.scenario)
    runner.mark_up(args.device_id)
    print(f"UP    {args.device_id}  (scenario: {runner.name})")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    runner = _build_runner(args.scenario)
    overrides = runner.get_overrides()
    if not overrides:
        print(f"scenario: {runner.name}  — no overrides (all devices follow timeline)")
    else:
        print(f"scenario: {runner.name}")
        for device_id, ok in sorted(overrides.items()):
            state = "UP  " if ok else "DOWN"
            print(f"  {state}  {device_id}")
    return 0


def cmd_reset(args: argparse.Namespace) -> int:
    runner = _build_runner(args.scenario)
    runner.reset()
    print(f"reset: all overrides cleared (scenario: {runner.name})")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m floormon.lab",
        description="CHENG Floor Monitor lab: simulate device up/down in a scenario.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # --scenario is added to every subparser so it can appear after the
    # subcommand name (argparse routes remaining args to the active subparser).
    def _add_scenario(p: argparse.ArgumentParser) -> None:
        p.add_argument(
            "--scenario",
            metavar="PATH",
            help="Path to scenario JSON file (default: first file in scenarios/)",
        )

    p_down = sub.add_parser("down", help="Mark a device as DOWN")
    p_down.add_argument("device_id", help="device_id from floor.json")
    _add_scenario(p_down)

    p_up = sub.add_parser("up", help="Mark a device as UP (remove override)")
    p_up.add_argument("device_id", help="device_id from floor.json")
    _add_scenario(p_up)

    p_status = sub.add_parser("status", help="Show current overrides")
    _add_scenario(p_status)

    p_reset = sub.add_parser("reset", help="Remove all overrides")
    _add_scenario(p_reset)

    args = parser.parse_args(argv)
    dispatch = {
        "down": cmd_down,
        "up": cmd_up,
        "status": cmd_status,
        "reset": cmd_reset,
    }
    return dispatch[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
