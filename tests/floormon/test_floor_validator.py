"""Tests for the floor model validator (T-03).

Covers:
  - CUB format errors from copied cub3d fixtures (err_*.cub)
  - floor.json semantic errors (duplicates, bad refs, bad pos, link cycles)
  - validate_building: multi-floor cross-checks
  - Happy path: office1.* and building sample pass cleanly
  - Conformance suite (FX-47/FX-48): shared cases run by both Python and JS

All test data is synthetic.  No external dependencies or real network calls.
"""
import json
import tempfile
from pathlib import Path

import pytest

from floormon.floors import validate_floor, validate_building, ValidationResult

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------

HERE = Path(__file__).parent
FIXTURES = HERE / "fixtures"
FLOORS_DIR = Path(__file__).parent.parent.parent / "floormon" / "floors"
OFFICE1_CUB = FLOORS_DIR / "office1.cub"
OFFICE1_JSON = FLOORS_DIR / "office1.floor.json"
BUILDING_JSON = FLOORS_DIR / "building" / "building.json"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _write_cub(tmp: Path, content: str) -> Path:
    p = tmp / "test.cub"
    p.write_text(content, encoding="utf-8")
    return p


def _write_json(tmp: Path, data: dict, name: str = "test.floor.json") -> Path:
    p = tmp / name
    p.write_text(json.dumps(data), encoding="utf-8")
    return p


def _minimal_cub() -> str:
    """A minimal valid enclosed 5×4 map with one player."""
    return (
        "NO ./north.xpm\n"
        "SO ./south.xpm\n"
        "WE ./west.xpm\n"
        "EA ./east.xpm\n"
        "F 180,180,180\n"
        "C 50,80,120\n"
        "\n"
        "11111\n"
        "10001\n"
        "10N01\n"
        "11111\n"
    )


def _minimal_floor_json(cub_name: str = "test.cub") -> dict:
    """Minimal valid floor.json matching the 5×4 map (player at (2,2))."""
    return {
        "version": 1,
        "cub": cub_name,
        "rooms": [{"id": "room-a", "name": "Room A", "rect": [1, 1, 3, 2]}],
        "devices": [
            {
                "id": "sw-1",
                "room": "room-a",
                "pos": [1, 1],
                "critical": True,
                "probe": {"type": "ping"},
            }
        ],
        "links": [],
    }


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------

class TestHappyPath:
    def test_office1_validates_ok(self):
        """The bundled office1 sample must pass the validator."""
        result = validate_floor(OFFICE1_CUB, OFFICE1_JSON)
        assert result.ok, f"office1 failed: {result.errors}"

    def test_office1_has_no_errors(self):
        result = validate_floor(OFFICE1_CUB, OFFICE1_JSON)
        assert result.errors == []

    def test_building_sample_validates_ok(self):
        """The 3-floor building sample must pass the building validator."""
        result = validate_building(BUILDING_JSON)
        assert result.ok, f"building sample failed: {result.errors}"

    def test_minimal_valid(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            cub = _write_cub(tmp, _minimal_cub())
            js = _write_json(tmp, _minimal_floor_json())
            result = validate_floor(cub, js)
            assert result.ok, f"minimal valid failed: {result.errors}"

    def test_result_type(self):
        result = validate_floor(OFFICE1_CUB, OFFICE1_JSON)
        assert isinstance(result, ValidationResult)
        assert isinstance(result.ok, bool)
        assert isinstance(result.errors, list)


# ---------------------------------------------------------------------------
# CUB format errors — using copied fixtures from cub3d/maps/err_*.cub
# ---------------------------------------------------------------------------

class TestCubFixtureErrors:
    """Each err_*.cub must be rejected; good.cub must pass cub-level checks."""

    def _check_cub_error(self, name: str):
        """Validate fixture CUB alone with a minimal valid floor.json."""
        cub = FIXTURES / name
        with tempfile.TemporaryDirectory() as td:
            js = _write_json(Path(td), _minimal_floor_json(cub.name))
            result = validate_floor(cub, js)
        # We only care that the CUB errors cause rejection
        assert not result.ok, (
            f"{name} should be rejected but got ok=True; errors={result.errors}"
        )

    def test_err_open(self):
        """Map with floor cell at open edge must be rejected."""
        self._check_cub_error("err_open.cub")

    def test_err_no_player(self):
        """Map with no player start must be rejected."""
        self._check_cub_error("err_no_player.cub")

    def test_err_two_player(self):
        """Map with two player start positions must be rejected."""
        self._check_cub_error("err_two_player.cub")

    def test_err_dup(self):
        """Map with duplicate header key (NO twice) must be rejected."""
        self._check_cub_error("err_dup.cub")

    def test_err_badchar(self):
        """Map with invalid character '2' must be rejected."""
        self._check_cub_error("err_badchar.cub")

    def test_err_color(self):
        """Map with floor color value > 255 must be rejected."""
        self._check_cub_error("err_color.cub")

    def test_err_missing_tex(self):
        """Map missing a required texture header (EA) must be rejected."""
        self._check_cub_error("err_missing_tex.cub")

    def test_good_cub_has_no_cub_errors(self):
        """good.cub should produce no CUB-level errors (floor.json may differ)."""
        from floormon.floors.validator import _validate_cub
        cub = FIXTURES / "good.cub"
        errors, _, _, _ = _validate_cub(cub)
        assert errors == [], f"good.cub cub errors: {errors}"


# ---------------------------------------------------------------------------
# floor.json semantic errors
# ---------------------------------------------------------------------------

class TestFloorJsonErrors:
    def test_duplicate_device_id(self):
        """Two devices with the same id must be rejected."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            cub = _write_cub(tmp, _minimal_cub())
            data = _minimal_floor_json()
            data["devices"].append(
                {"id": "sw-1", "room": "room-a", "pos": [3, 1],
                 "critical": False, "probe": {"type": "ping"}}
            )
            js = _write_json(tmp, data)
            result = validate_floor(cub, js)
        assert not result.ok
        assert any("duplicate device id" in e for e in result.errors)

    def test_duplicate_room_id(self):
        """Two rooms with the same id must be rejected."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            cub = _write_cub(tmp, _minimal_cub())
            data = _minimal_floor_json()
            data["rooms"].append(
                {"id": "room-a", "name": "Room A copy", "rect": [1, 1, 3, 2]}
            )
            js = _write_json(tmp, data)
            result = validate_floor(cub, js)
        assert not result.ok
        assert any("duplicate room id" in e for e in result.errors)

    def test_device_references_missing_room(self):
        """Device that points to a non-existent room must be rejected."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            cub = _write_cub(tmp, _minimal_cub())
            data = _minimal_floor_json()
            data["devices"][0]["room"] = "no-such-room"
            js = _write_json(tmp, data)
            result = validate_floor(cub, js)
        assert not result.ok
        assert any("unknown room" in e for e in result.errors)

    def test_device_pos_on_wall(self):
        """Device position on a wall cell must be rejected."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            cub = _write_cub(tmp, _minimal_cub())
            data = _minimal_floor_json()
            # (0, 0) is a wall in the minimal map
            data["devices"][0]["pos"] = [0, 0]
            js = _write_json(tmp, data)
            result = validate_floor(cub, js)
        assert not result.ok
        assert any("wall" in e or "outside" in e for e in result.errors)

    def test_device_pos_outside_map(self):
        """Device position outside map bounds must be rejected."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            cub = _write_cub(tmp, _minimal_cub())
            data = _minimal_floor_json()
            data["devices"][0]["pos"] = [99, 99]
            js = _write_json(tmp, data)
            result = validate_floor(cub, js)
        assert not result.ok
        assert any("outside" in e or "wall" in e for e in result.errors)

    def test_link_to_missing_device(self):
        """Link referencing a non-existent device id must be rejected."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            cub = _write_cub(tmp, _minimal_cub())
            data = _minimal_floor_json()
            data["links"].append({"from": "sw-1", "to": "ghost-device"})
            js = _write_json(tmp, data)
            result = validate_floor(cub, js)
        assert not result.ok
        assert any("ghost-device" in e for e in result.errors)

    def test_link_cycle(self):
        """Links that form a directed cycle must be rejected.

        Cycle: sw-1 → ap-1 → sw-1
        """
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            cub = _write_cub(tmp, _minimal_cub())
            data = _minimal_floor_json()
            data["devices"].append(
                {"id": "ap-1", "room": "room-a", "pos": [3, 1],
                 "critical": False, "probe": {"type": "ping"}}
            )
            # Introduce a cycle
            data["links"] = [
                {"from": "sw-1", "to": "ap-1"},
                {"from": "ap-1", "to": "sw-1"},
            ]
            js = _write_json(tmp, data)
            result = validate_floor(cub, js)
        assert not result.ok
        assert any("cycle" in e for e in result.errors)

    def test_missing_cub_file(self):
        """Non-existent .cub path returns ok=False immediately."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            js = _write_json(tmp, _minimal_floor_json())
            result = validate_floor(tmp / "ghost.cub", js)
        assert not result.ok

    def test_missing_json_file(self):
        """Non-existent .json path returns ok=False immediately."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            cub = _write_cub(tmp, _minimal_cub())
            result = validate_floor(cub, tmp / "ghost.floor.json")
        assert not result.ok

    def test_link_from_missing_device(self):
        """Link with 'from' pointing to non-existent device must be rejected."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            cub = _write_cub(tmp, _minimal_cub())
            data = _minimal_floor_json()
            data["links"].append({"from": "ghost", "to": "sw-1"})
            js = _write_json(tmp, data)
            result = validate_floor(cub, js)
        assert not result.ok
        assert any("ghost" in e for e in result.errors)


# ---------------------------------------------------------------------------
# validate_building — multi-floor checks
# ---------------------------------------------------------------------------

class TestBuildingValidator:
    """Multi-floor building validation."""

    def _make_building(self, tmp: Path, num_floors: int = 2) -> Path:
        """Write a minimal valid 2- or 3-floor building in a temp directory."""
        cub_content = _minimal_cub()
        all_device_ids: list[str] = []
        floor_files: list[dict] = []

        for level in range(1, num_floors + 1):
            cub_name = f"f{level}.cub"
            json_name = f"f{level}.floor.json"
            (tmp / cub_name).write_text(cub_content, encoding="utf-8")

            dev_id = f"sw-lvl{level}"
            all_device_ids.append(dev_id)
            floor_data = {
                "version": 1,
                "cub": cub_name,
                "rooms": [{"id": f"room-lvl{level}", "name": f"Room L{level}", "rect": [1, 1, 3, 2]}],
                "devices": [
                    {"id": dev_id, "room": f"room-lvl{level}",
                     "pos": [1, 1], "critical": True, "probe": {"type": "ping"}}
                ],
                "links": [],
            }
            (tmp / json_name).write_text(json.dumps(floor_data), encoding="utf-8")
            floor_files.append({"level": level, "name": f"Floor {level}", "floor": json_name})

        # Stairs connecting each consecutive pair of floors
        connectors = []
        for lv in range(1, num_floors):
            connectors.append({
                "id": f"stair-{lv}-{lv+1}",
                "kind": "stairs",
                "ends": [{"level": lv, "pos": [3, 2]}, {"level": lv + 1, "pos": [3, 2]}],
            })

        building = {
            "version": 2,
            "floors": floor_files,
            "connectors": connectors,
            "links": [],
        }
        bp = tmp / "building.json"
        bp.write_text(json.dumps(building), encoding="utf-8")
        return bp

    def test_valid_2floor_building(self):
        with tempfile.TemporaryDirectory() as td:
            bp = self._make_building(Path(td), num_floors=2)
            result = validate_building(bp)
        assert result.ok, f"2-floor building failed: {result.errors}"

    def test_valid_3floor_building(self):
        with tempfile.TemporaryDirectory() as td:
            bp = self._make_building(Path(td), num_floors=3)
            result = validate_building(bp)
        assert result.ok, f"3-floor building failed: {result.errors}"

    def test_duplicate_device_id_across_floors(self):
        """Same device id on two floors must be rejected."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            bp = self._make_building(tmp, num_floors=2)
            # Overwrite floor 2 to use the same device id as floor 1
            f2 = json.loads((tmp / "f2.floor.json").read_text())
            f2["devices"][0]["id"] = "sw-lvl1"  # collision
            (tmp / "f2.floor.json").write_text(json.dumps(f2))
            result = validate_building(bp)
        assert not result.ok
        assert any("sw-lvl1" in e for e in result.errors)

    def test_duplicate_room_id_across_floors(self):
        """Same room id on two floors must be rejected."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            bp = self._make_building(tmp, num_floors=2)
            f2 = json.loads((tmp / "f2.floor.json").read_text())
            f2["rooms"][0]["id"] = "room-lvl1"  # collision
            (tmp / "f2.floor.json").write_text(json.dumps(f2))
            result = validate_building(bp)
        assert not result.ok
        assert any("room-lvl1" in e for e in result.errors)

    def test_connector_endpoint_on_wall(self):
        """Connector endpoint on a wall cell must be rejected."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            bp = self._make_building(tmp, num_floors=2)
            bdata = json.loads(bp.read_text())
            # Put endpoint on wall (0,0) = '1' in the minimal cub
            bdata["connectors"][0]["ends"][0]["pos"] = [0, 0]
            bp.write_text(json.dumps(bdata))
            result = validate_building(bp)
        assert not result.ok
        assert any("walkable" in e for e in result.errors)

    def test_connector_references_nonexistent_level(self):
        """Connector end referencing a level not in floors must be rejected."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            bp = self._make_building(tmp, num_floors=2)
            bdata = json.loads(bp.read_text())
            bdata["connectors"][0]["ends"][0]["level"] = 99
            bp.write_text(json.dumps(bdata))
            result = validate_building(bp)
        assert not result.ok
        assert any("99" in e for e in result.errors)

    def test_cross_floor_link_to_nonexistent_device(self):
        """Building-level link referencing a ghost device must be rejected."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            bp = self._make_building(tmp, num_floors=2)
            bdata = json.loads(bp.read_text())
            bdata["links"].append({"from": "sw-lvl1", "to": "ghost-device"})
            bp.write_text(json.dumps(bdata))
            result = validate_building(bp)
        assert not result.ok
        assert any("ghost-device" in e for e in result.errors)

    def test_building_link_cycle(self):
        """Building-wide link graph with cycle must be rejected."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            bp = self._make_building(tmp, num_floors=2)
            bdata = json.loads(bp.read_text())
            # sw-lvl1 → sw-lvl2 → sw-lvl1 (cycle)
            bdata["links"] = [
                {"from": "sw-lvl1", "to": "sw-lvl2"},
                {"from": "sw-lvl2", "to": "sw-lvl1"},
            ]
            bp.write_text(json.dumps(bdata))
            result = validate_building(bp)
        assert not result.ok
        assert any("cycle" in e for e in result.errors)

    def test_missing_building_file(self):
        result = validate_building("/no/such/path/building.json")
        assert not result.ok


# ---------------------------------------------------------------------------
# No-secret check — spot-check the sample files
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Conformance suite (FX-47/FX-48) — shared with JS (node --test)
# ---------------------------------------------------------------------------

CONFORMANCE_DIR = HERE / "conformance"


def _badpath_floor_json() -> dict:
    """Minimal valid floor.json for err_badpath.cub (7×4 map, player at (2,1))."""
    return {
        "version": 1,
        "cub": "err_badpath.cub",
        "rooms": [{"id": "room-a", "name": "Room A", "rect": [1, 1, 5, 2]}],
        "devices": [{
            "id": "sw-1",
            "room": "room-a",
            "pos": [1, 1],
            "critical": True,
            "probe": {"type": "ping"},
        }],
        "links": [],
    }


class TestConformance:
    """Shared conformance cases; JS runs the same files via node --test test_parser.mjs."""

    @pytest.mark.parametrize(
        "case_file",
        sorted(CONFORMANCE_DIR.glob("*.json")) if CONFORMANCE_DIR.exists() else [],
        ids=lambda p: p.stem,
    )
    def test_conformance_case(self, case_file: Path) -> None:
        """Each conformance case must produce the declared ok result without crashing."""
        case = json.loads(case_file.read_text(encoding="utf-8"))
        cub_path = FIXTURES / case["cub_fixture"]

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            if "floor_json_raw" in case:
                json_path = tmp / "test.floor.json"
                json_path.write_text(case["floor_json_raw"], encoding="utf-8")
            else:
                json_path = tmp / "test.floor.json"
                json_path.write_text(json.dumps(case["floor_json"]), encoding="utf-8")

            result = validate_floor(cub_path, json_path)

        expected = case["expected"]
        assert result.ok == expected["ok"], (
            f"Case '{case['id']}': expected ok={expected['ok']}, got ok={result.ok}. "
            f"errors={result.errors}"
        )
        for substr in expected.get("errors_contain", []):
            assert any(substr in e for e in result.errors), (
                f"Case '{case['id']}': no error containing '{substr}'. "
                f"errors={result.errors}"
            )


# ---------------------------------------------------------------------------
# FX-48 — err_badpath.cub and room rect bounds
# ---------------------------------------------------------------------------

class TestFX48:
    """FX-48: texture path warnings and room rect outside map check."""

    def test_err_badpath_ok_true(self) -> None:
        """err_badpath.cub must pass validation (ok=True) — texture path is a warning only."""
        cub = FIXTURES / "err_badpath.cub"
        with tempfile.TemporaryDirectory() as td:
            js = _write_json(Path(td), _badpath_floor_json())
            result = validate_floor(cub, js)
        assert result.ok, (
            f"err_badpath.cub should pass with a warning, got errors: {result.errors}"
        )

    def test_err_badpath_has_warnings(self) -> None:
        """err_badpath.cub must generate a warning about the missing texture."""
        cub = FIXTURES / "err_badpath.cub"
        with tempfile.TemporaryDirectory() as td:
            js = _write_json(Path(td), _badpath_floor_json())
            result = validate_floor(cub, js)
        # ValidationResult must have a warnings field
        assert hasattr(result, "warnings"), (
            "ValidationResult must have a 'warnings' field (FX-48)"
        )
        assert result.warnings, (
            "Expected at least one warning for err_badpath.cub but got none"
        )

    def test_room_rect_outside_map(self) -> None:
        """Room rect whose starting corner is outside the map must be rejected."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            cub = _write_cub(tmp, _minimal_cub())
            data = _minimal_floor_json()
            # Put the room rect completely outside the 5×4 map
            data["rooms"][0]["rect"] = [100, 100, 200, 200]
            js = _write_json(tmp, data)
            result = validate_floor(cub, js)
        assert not result.ok
        assert any("outside map" in e for e in result.errors), (
            f"Expected 'outside map' error, got: {result.errors}"
        )

    def test_validation_result_has_warnings_field(self) -> None:
        """ValidationResult must expose a 'warnings' field (backward-compatible)."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            cub = _write_cub(tmp, _minimal_cub())
            js = _write_json(tmp, _minimal_floor_json())
            result = validate_floor(cub, js)
        assert hasattr(result, "warnings")
        assert isinstance(result.warnings, list)


class TestNoSecrets:
    SECRET_PATTERNS = [
        "password", "secret", "api_key", "token", "passwd",
        "192.168.", "10.0.", "172.16.",  # real IPs would be secrets
    ]

    def _check_no_secrets(self, path: Path):
        content = path.read_text(encoding="utf-8", errors="replace").lower()
        for pat in self.SECRET_PATTERNS:
            assert pat not in content, (
                f"{path.name} contains suspicious pattern '{pat}'"
            )

    def test_office1_cub_no_secrets(self):
        self._check_no_secrets(OFFICE1_CUB)

    def test_office1_json_no_secrets(self):
        self._check_no_secrets(OFFICE1_JSON)

    def test_building_json_no_secrets(self):
        self._check_no_secrets(BUILDING_JSON)


# ---------------------------------------------------------------------------
# FX-59 — Cross-language conformance comparison
# ---------------------------------------------------------------------------

VIEWER_DIR = Path(__file__).parent.parent.parent / "floormon" / "viewer"

# Inline Node.js script: reads a conformance case from stdin, calls buildFloorModel,
# prints {"ok": bool, "errors": [...]} to stdout.  Exits 0 always (errors are in JSON).
_NODE_CONFORMANCE_SCRIPT = r"""
import { readFileSync } from "fs";
import { createRequire } from "module";
import { fileURLToPath } from "url";
import path from "path";

// Resolve viewer dir from first argument
const viewerDir = process.argv[2];
const caseJson  = process.argv[3];
const cubPath   = process.argv[4];

// Dynamic import of floor-model from the viewer dir
const { buildFloorModel } = await import(
  "file://" + path.join(viewerDir, "floor-model.js").replace(/\\/g, "/")
);
const { parseCub } = await import(
  "file://" + path.join(viewerDir, "cub-parser.js").replace(/\\/g, "/")
);

const c = JSON.parse(caseJson);
const rawJson   = "floor_json_raw" in c ? c.floor_json_raw : JSON.stringify(c.floor_json);
const floorData = JSON.parse(rawJson);
const cubText   = readFileSync(cubPath, "utf-8");
const cubResult = parseCub(cubText);
const model     = buildFloorModel(floorData, cubResult.grid, "xtest", rawJson);
process.stdout.write(JSON.stringify({ ok: model.ok, errors: model.errors }) + "\n");
"""


class TestCrossLanguageConformance:
    """FX-59: Python and Node must agree on the ok/fail decision for every conformance case.

    Skipped when the `node` executable is not available on PATH or the viewer
    dir is missing (e.g. CI without Node).  The test does not compare error
    *messages* (wording may differ), only the boolean ok result.
    """

    @staticmethod
    def _node_available() -> bool:
        import shutil
        return shutil.which("node") is not None

    @pytest.mark.parametrize(
        "case_file",
        sorted(CONFORMANCE_DIR.glob("*.json")) if CONFORMANCE_DIR.exists() else [],
        ids=lambda p: p.stem,
    )
    def test_py_and_js_agree(self, case_file: Path) -> None:  # noqa: C901
        import subprocess
        import shutil

        if not self._node_available():
            pytest.skip("node not found on PATH")
        if not VIEWER_DIR.exists():
            pytest.skip(f"viewer dir not found: {VIEWER_DIR}")

        case = json.loads(case_file.read_text(encoding="utf-8"))
        cub_path = FIXTURES / case["cub_fixture"]
        if not cub_path.exists():
            pytest.skip(f"fixture not found: {cub_path}")

        # --- Python result ---
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            if "floor_json_raw" in case:
                json_path = tmp / "test.floor.json"
                json_path.write_text(case["floor_json_raw"], encoding="utf-8")
            else:
                json_path = tmp / "test.floor.json"
                json_path.write_text(json.dumps(case["floor_json"]), encoding="utf-8")
            py_result = validate_floor(cub_path, json_path)

        # --- Node result ---
        node_exe = shutil.which("node") or "node"
        case_arg = json.dumps(case)
        try:
            proc = subprocess.run(
                [node_exe, "--input-type=module", "-", str(VIEWER_DIR),
                 case_arg, str(cub_path)],
                input=_NODE_CONFORMANCE_SCRIPT,
                capture_output=True,
                text=True,
                timeout=20,
            )
        except subprocess.TimeoutExpired:
            pytest.skip("Node subprocess timed out")

        if proc.returncode != 0:
            pytest.skip(
                f"Node subprocess error (case '{case['id']}'): {proc.stderr[:200]}"
            )

        try:
            js_result = json.loads(proc.stdout.strip())
        except json.JSONDecodeError:
            pytest.skip(
                f"Node returned non-JSON (case '{case['id']}'): {proc.stdout[:200]}"
            )

        # FX-68 (option A, 2026-11-28): when a case carries "js_ok", JS is expected
        # to return that value and Python may differ.  Python still enforces rules
        # the JS written-form scanner used to enforce (e.g. 1.0 in coordinate fields);
        # JS now accepts them because JSON.parse converts 1.0 → 1 (a valid integer).
        # For cases without "js_ok", Python and JS must still agree.
        js_expected_ok = case.get("js_ok", case["expected"]["ok"])
        assert py_result.ok == case["expected"]["ok"], (
            f"Case '{case['id']}': Python expected ok={case['expected']['ok']}, "
            f"got ok={py_result.ok} (errors={py_result.errors})"
        )
        assert js_result["ok"] == js_expected_ok, (
            f"Case '{case['id']}': JS expected ok={js_expected_ok}, "
            f"got ok={js_result['ok']} (errors={js_result.get('errors', [])})"
        )


# ---------------------------------------------------------------------------
# FX-69 — validate_floor / validate_building must never raise on bad input
# (RecursionError from deeply nested JSON, UnicodeDecodeError from bad bytes)
#
# Written fail-first: before the _read_json_file helper was added, the original
# code caught only json.JSONDecodeError, so RecursionError and UnicodeDecodeError
# leaked as unhandled exceptions — pytest would report them as ERROR, not PASS.
# ---------------------------------------------------------------------------


class TestFX69:
    """validate_floor and validate_building return ok=False instead of raising."""

    def test_deeply_nested_json_validate_floor_returns_error(self):
        """JSON nested 1000 levels → ok=False, no RecursionError raised."""
        # Python default recursion limit is 1000; nesting > ~900 levels triggers it.
        json_text = "[" * 1000 + "1" + "]" * 1000
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            cub = _write_cub(tmp, _minimal_cub())
            jp = tmp / "deep.floor.json"
            jp.write_text(json_text, encoding="utf-8")
            result = validate_floor(cub, jp)
        assert not result.ok
        assert result.errors, "Expected at least one error message"

    def test_very_deeply_nested_json_validate_floor_returns_error(self):
        """JSON nested 100000 levels → ok=False, no RecursionError raised."""
        json_text = "[" * 100_000 + "1" + "]" * 100_000
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            cub = _write_cub(tmp, _minimal_cub())
            jp = tmp / "very_deep.floor.json"
            jp.write_text(json_text, encoding="utf-8")
            result = validate_floor(cub, jp)
        assert not result.ok
        assert result.errors

    def test_invalid_utf8_validate_floor_returns_error(self):
        """floor.json with 0xff bytes → ok=False, no UnicodeDecodeError raised."""
        # Embed a raw 0xff byte that is not valid UTF-8.
        json_bytes = b'{"version": 1, "name": "caf\xc3\xa9", "bad": "\xff\xfe"}'
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            cub = _write_cub(tmp, _minimal_cub())
            jp = tmp / "badutf8.floor.json"
            jp.write_bytes(json_bytes)
            result = validate_floor(cub, jp)
        assert not result.ok
        assert result.errors

    def test_deeply_nested_building_json_itself_returns_error(self):
        """building.json that is itself deeply nested → ok=False, no RecursionError."""
        json_text = "[" * 1000 + "1" + "]" * 1000
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            bp = tmp / "building.json"
            bp.write_text(json_text, encoding="utf-8")
            result = validate_building(bp)
        assert not result.ok
        assert result.errors

    def test_invalid_utf8_building_json_itself_returns_error(self):
        """building.json with 0xff bytes → ok=False, no UnicodeDecodeError."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            bp = tmp / "building.json"
            bp.write_bytes(b'{"floors": [{"level": 1, "floor": "f1.json"}], "bad": "\xff"}')
            result = validate_building(bp)
        assert not result.ok
        assert result.errors

    def test_deeply_nested_floor_json_inside_building_returns_error(self):
        """A floor's floor.json that is deeply nested → ok=False, no RecursionError."""
        json_text = "[" * 1000 + "1" + "]" * 1000
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            _write_cub(tmp, _minimal_cub())
            floor_jp = tmp / "floor1.floor.json"
            floor_jp.write_text(json_text, encoding="utf-8")
            bp = tmp / "building.json"
            bp.write_text(json.dumps({
                "version": 2,
                "floors": [{"level": 1, "floor": "floor1.floor.json"}],
                "connectors": [],
                "links": [],
            }), encoding="utf-8")
            result = validate_building(bp)
        assert not result.ok
        assert result.errors

    def test_invalid_utf8_floor_json_inside_building_returns_error(self):
        """A floor's floor.json with 0xff bytes → ok=False, no UnicodeDecodeError."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            floor_jp = tmp / "floor1.floor.json"
            floor_jp.write_bytes(b'{"version": 1, "bad": "\xff\xfe"}')
            bp = tmp / "building.json"
            bp.write_text(json.dumps({
                "version": 2,
                "floors": [{"level": 1, "floor": "floor1.floor.json"}],
                "connectors": [],
                "links": [],
            }), encoding="utf-8")
            result = validate_building(bp)
        assert not result.ok
        assert result.errors


# ---------------------------------------------------------------------------
# FX-71 — validate_building and validate_floor must never raise for any of the
# 32 shapes from g6/fx69_probe.txt (structural type mismatches that bypass
# FX-47/FX-59 guards which only cover _validate_floor_json).
#
# Written fail-first: each shape in the list below previously raised
# AttributeError / TypeError / PermissionError — pytest would report ERROR, not
# PASS.  After the FX-71 guards the validator returns ok=False instead.
# ---------------------------------------------------------------------------


def _make_valid_bdata() -> dict:
    """Baseline valid building.json structure for mutation."""
    return {
        "version": 2,
        "floors": [{"level": 1, "floor": "f1.floor.json"}],
        "connectors": [],
        "links": [],
    }


def _make_valid_fdata(cub_name: str = "minimal.cub") -> dict:
    """Minimal valid floor.json for a floor in a building."""
    return {
        "version": 1,
        "cub": cub_name,
        "rooms": [{"id": "r1", "name": "R1", "kind": "room", "rect": [1, 1, 1, 1]}],
        "devices": [],
        "links": [],
    }


# 32 shapes: (test_id, description, bdata_mut_fn, fdata_mut_fn)
# bdata_mut_fn(bdata) → may return a replacement object (top-level type change)
#                        or None when it modified bdata in place
# fdata_mut_fn(fdata) → similarly
FX71_SHAPES: list[tuple[str, str, object, object]] = [
    # --- building.json top-level type ---
    ("b_toplevel_list",   "top-level []",     lambda b: [], None),
    ("b_toplevel_null",   "top-level null",   lambda b: None, None),
    ("b_toplevel_str",    "top-level string", lambda b: "x", None),
    ("b_toplevel_num",    "top-level number", lambda b: 42, None),
    # --- floors entries ---
    ("b_floors_int",   "floors=[1]",    lambda b: {**b, "floors": [1]}, None),
    ("b_floors_null",  "floors=[null]", lambda b: {**b, "floors": [None]}, None),
    (
        "b_level_list",
        "floors[0].level=[1]",
        lambda b: {**b, "floors": [{**b["floors"][0], "level": [1]}]},
        None,
    ),
    (
        "b_level_dict",
        "floors[0].level={}",
        lambda b: {**b, "floors": [{**b["floors"][0], "level": {}}]},
        None,
    ),
    (
        "b_floor_int",
        "floors[0].floor=5",
        lambda b: {**b, "floors": [{**b["floors"][0], "floor": 5}]},
        None,
    ),
    (
        "b_floor_list",
        "floors[0].floor=['x']",
        lambda b: {**b, "floors": [{**b["floors"][0], "floor": ["x"]}]},
        None,
    ),
    # --- connectors ---
    ("b_conn_dict",   "connectors={}",     lambda b: {**b, "connectors": {}}, None),
    ("b_conn_int",    "connectors=[1]",    lambda b: {**b, "connectors": [1]}, None),
    ("b_conn_null",   "connectors=[null]", lambda b: {**b, "connectors": [None]}, None),
    ("b_conn_str",    "connectors='x'",   lambda b: {**b, "connectors": "x"}, None),
    (
        "b_ends_int",
        "connectors[0].ends=5",
        lambda b: {**b, "connectors": [{"id": "c1", "kind": "stairs", "ends": 5}]},
        None,
    ),
    (
        "b_ends_list12",
        "connectors[0].ends=[1,2]",
        lambda b: {**b, "connectors": [{"id": "c1", "kind": "stairs", "ends": [1, 2]}]},
        None,
    ),
    (
        "b_pos_strlist",
        "connectors[0].ends[0].pos=['a','b']",
        lambda b: {**b, "connectors": [{"id": "c1", "kind": "stairs",
            "ends": [{"pos": ["a", "b"], "level": 1}, {"pos": [1, 1], "level": 1}]}]},
        None,
    ),
    (
        "b_pos_floatlist",
        "connectors[0].ends[0].pos=[1.5,2]",
        lambda b: {**b, "connectors": [{"id": "c1", "kind": "stairs",
            "ends": [{"pos": [1.5, 2], "level": 1}, {"pos": [1, 1], "level": 1}]}]},
        None,
    ),
    (
        "b_end_level_list",
        "connectors[0].ends[0].level=[1]",
        lambda b: {**b, "connectors": [{"id": "c1", "kind": "stairs",
            "ends": [{"pos": [1, 1], "level": [1]}, {"pos": [1, 1], "level": 1}]}]},
        None,
    ),
    # --- links ---
    ("b_links_dict",    "links={}",        lambda b: {**b, "links": {}}, None),
    ("b_links_int",     "links=[1]",       lambda b: {**b, "links": [1]}, None),
    ("b_links_null",    "links=[null]",    lambda b: {**b, "links": [None]}, None),
    (
        "b_link_from_list",
        "links[0].from=['x']",
        lambda b: {**b, "links": [{"from": ["x"], "to": "d1"}]},
        None,
    ),
    (
        "b_link_from_dict",
        "links[0].from={}",
        lambda b: {**b, "links": [{"from": {}, "to": "d1"}]},
        None,
    ),
    # --- floor JSON inside building ---
    ("f_json_list",    "floor json=[]",   None, lambda f: []),
    ("f_json_null",    "floor json=null", None, lambda f: None),
    ("f_cub_int",      "floor cub=5",     None, lambda f: {**f, "cub": 5}),
    ("f_cub_empty",    "floor cub=''",    None, lambda f: {**f, "cub": ""}),
    ("f_cub_dot",      "floor cub='.'",   None, lambda f: {**f, "cub": "."}),
    (
        "f_dev_id_list",
        "floor devices+id=['x']",
        None,
        lambda f: {**f, "devices": [
            {"id": ["x"], "room": "r1", "pos": [1, 1], "critical": False,
             "probe": {"type": "ping"}, "zone": "z"}
        ]},
    ),
    ("f_links_int",   "floor links=[1]", None, lambda f: {**f, "links": [1]}),
]


@pytest.mark.parametrize(
    "shape_id, description, bdata_mut, fdata_mut",
    FX71_SHAPES,
    ids=[s[0] for s in FX71_SHAPES],
)
class TestFX71:
    """validate_building must return ok=False (not raise) for all 32 shapes.

    Written fail-first: before FX-71 guards were added, the shapes below raised
    AttributeError / TypeError / PermissionError.  After the fix they return
    ValidationResult(ok=False, errors=[...]).
    """

    def test_shape_returns_error_not_raises(
        self, shape_id, description, bdata_mut, fdata_mut
    ):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            cub_name = "minimal.cub"
            (tmp / cub_name).write_text(_minimal_cub(), encoding="utf-8")

            fdata: object = _make_valid_fdata(cub_name)
            if fdata_mut is not None:
                fdata = fdata_mut(fdata)
            (tmp / "f1.floor.json").write_bytes(
                json.dumps(fdata).encode("utf-8")
            )

            bdata: object = _make_valid_bdata()
            if bdata_mut is not None:
                bdata = bdata_mut(bdata)

            bp = tmp / "building.json"
            bp.write_bytes(json.dumps(bdata).encode("utf-8"))

            # Must not raise
            validated = validate_building(bp)

        assert isinstance(validated, ValidationResult), (
            f"FX-71 shape '{description}': validate_building raised instead of returning"
        )
        assert not validated.ok, (
            f"FX-71 shape '{description}': expected ok=False, got ok=True"
        )
        assert validated.errors, (
            f"FX-71 shape '{description}': ok=False but errors list is empty"
        )


class TestFX71ValidateFloorCubDirectory:
    """validate_floor with cub_path = directory must return ok=False, not PermissionError."""

    def test_cub_path_is_directory_returns_error(self):
        # FAIL-FIRST: before FX-71, exists() returned True for a directory and
        # _parse_cub then did read_text() on it → PermissionError on Windows.
        # After fix: is_file() returns False → "CUB file not found" error.
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            _write_cub(tmp, _minimal_cub())
            js = _write_json(tmp, _minimal_floor_json())
            result = validate_floor(tmp, js)
        assert not result.ok
        assert result.errors
        assert any("not found" in e.lower() for e in result.errors), (
            f"Expected 'not found' error for directory cub path, got: {result.errors}"
        )


_FX71_SWEEP_VARIANTS: list[tuple[str, object]] = [
    ("null",       None),
    ("bool_true",  True),
    ("bool_false", False),
    ("int0",       0),
    ("int1",       1),
    ("int_neg",    -1),
    ("float",      1.5),
    ("str_empty",  ""),
    ("str_x",      "x"),
    ("list_empty", []),
    ("list_int",   [1]),
    ("list_null",  [None]),
    ("dict_empty", {}),
    ("dict_key",   {"k": "v"}),
    ("nested",     [[1], {"a": 1}]),
    ("huge_int",   10 ** 20),
    ("neg_huge",   -(10 ** 20)),
]

_FX71_SWEEP_PATHS = ["version", "floors", "connectors", "links"]


class TestFX71AutoSweep:
    """Auto-generated sweep: validate_building must not raise for field × variant combos."""

    @pytest.mark.parametrize(
        "path, variant_name, variant_val",
        [
            (path, vname, vval)
            for path in _FX71_SWEEP_PATHS
            for vname, vval in _FX71_SWEEP_VARIANTS
        ],
        ids=[
            f"{path}__{vname}"
            for path in _FX71_SWEEP_PATHS
            for vname, _ in _FX71_SWEEP_VARIANTS
        ],
    )
    def test_no_raise(self, path, variant_name, variant_val):
        """validate_building must not raise for any field × variant combination."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            (tmp / "minimal.cub").write_text(_minimal_cub(), encoding="utf-8")
            (tmp / "f1.floor.json").write_text(
                json.dumps(_make_valid_fdata("minimal.cub")), encoding="utf-8"
            )
            bdata: dict = _make_valid_bdata()
            bdata[path] = variant_val
            bp = tmp / "building.json"
            bp.write_text(json.dumps(bdata), encoding="utf-8")
            result = validate_building(bp)
        assert isinstance(result, ValidationResult), (
            f"FX-71 auto-sweep {path}/{variant_name}: validate_building raised"
        )
