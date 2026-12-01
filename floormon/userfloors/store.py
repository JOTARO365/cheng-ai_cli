"""Save user floor plans on disk (default: data/floors_user/, git-ignored).

One directory per floor:
    <root>/u-1a2b3c4d/plan.json    the editable plan, including IP addresses
                     /floor.json   layout for the viewer (no IP addresses)
                     /floor.cub    map for the viewer

A floor is written to a temporary directory, checked with the same validator as
the shipped floors, then renamed into place, so a half-written floor never
appears.
"""
from __future__ import annotations

import json
import logging
import re
import secrets
import shutil
from pathlib import Path

from floormon.floors.validator import validate_floor
from floormon.userfloors.model import Plan, PlanError, parse_plan, to_floor_files

log = logging.getLogger(__name__)

FLOOR_ID_RE = re.compile(r"u-[0-9a-f]{8}")
MAX_FLOORS = 20


class FloorStore:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def path(self, floor_id: str) -> Path:
        """Directory of an existing floor.  KeyError if the id is bad or unknown."""
        if not isinstance(floor_id, str) or not FLOOR_ID_RE.fullmatch(floor_id):
            raise KeyError(floor_id)
        directory = self.root / floor_id
        if not (directory / "plan.json").is_file():
            raise KeyError(floor_id)
        return directory

    def ids(self) -> list[str]:
        if not self.root.is_dir():
            return []
        return sorted(
            d.name for d in self.root.iterdir()
            if FLOOR_ID_RE.fullmatch(d.name) and (d / "plan.json").is_file()
        )

    def load(self, floor_id: str) -> Plan:
        """Read and re-check a saved plan (the file may have been edited by hand)."""
        text = (self.path(floor_id) / "plan.json").read_text(encoding="utf-8")
        try:
            raw = json.loads(text)
        except ValueError as exc:
            raise PlanError([f"{floor_id}: plan.json is not valid JSON"]) from exc
        return parse_plan(raw)

    def floor_data(self, floor_id: str) -> dict:
        return json.loads((self.path(floor_id) / "floor.json").read_text(encoding="utf-8"))

    def new_id(self) -> str:
        if len(self.ids()) >= MAX_FLOORS:
            raise PlanError([f"at most {MAX_FLOORS} floors can be saved"])
        while True:
            floor_id = f"u-{secrets.token_hex(4)}"
            if not (self.root / floor_id).exists():
                return floor_id

    def save(self, floor_id: str, plan: Plan) -> None:
        """Create or replace a floor."""
        if not FLOOR_ID_RE.fullmatch(floor_id):
            raise KeyError(floor_id)
        self.root.mkdir(parents=True, exist_ok=True)
        staging = self.root / f".new-{floor_id}-{secrets.token_hex(4)}"
        staging.mkdir()
        try:
            cub, floor = to_floor_files(plan, floor_id)
            (staging / "floor.cub").write_text(cub, encoding="utf-8", newline="\n")
            for name, content in (("floor.json", floor), ("plan.json", plan.data)):
                (staging / name).write_text(
                    json.dumps(content, ensure_ascii=False, indent=1), encoding="utf-8")
            result = validate_floor(staging / "floor.cub", staging / "floor.json")
            if not result.ok:
                raise PlanError([e.replace(str(staging), floor_id) for e in result.errors])

            target = self.root / floor_id
            if target.exists():
                retired = self.root / f".old-{floor_id}-{secrets.token_hex(4)}"
                target.rename(retired)
                try:
                    staging.rename(target)
                except OSError:
                    retired.rename(target)
                    raise
                shutil.rmtree(retired, ignore_errors=True)
            else:
                staging.rename(target)
        finally:
            shutil.rmtree(staging, ignore_errors=True)

    def delete(self, floor_id: str) -> None:
        shutil.rmtree(self.path(floor_id))
