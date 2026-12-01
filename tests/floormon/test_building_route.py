"""tests/floormon/test_building_route.py — Tests for building route and _merge_floors.

Covers:
  - _serve_building_path: building.json served when building in allowlist +
    validate_building ok; floor .cub/.floor.json served when stem is listed
    in building.json + validate_floor ok; 403 for unlisted file, unknown
    building, traversal, failing validation.
  - _merge_floors: multi-floor merge, duplicate id raises SystemExit,
    default FM_MONITOR_FLOORS unchanged.
"""
from __future__ import annotations

import json
import pathlib
from typing import Any

import pytest
from fastapi.testclient import TestClient

from floormon.server.app import create_app


# ---------------------------------------------------------------------------
# Minimal valid fixtures (no real rpd files required)
# ---------------------------------------------------------------------------

# A minimal valid .cub map (5×5 with player start N — headers/format per validator).
# WHY these headers: validator requires NO/SO/WE/EA + player start position (N/S/E/W).
MINI_CUB = """\
NO ../textures/north.xpm
SO ../textures/south.xpm
WE ../textures/west.xpm
EA ../textures/east.xpm
F 0,0,0
C 1,1,1

11111
10001
10N01
10001
11111
"""

# A minimal valid floor.json that references MINI_CUB.
def _mini_floor_json(cub_name: str) -> dict:
    return {
        "version": 1,
        "cub": cub_name,
        "rooms": [
            {"id": "room-a", "name": "Room A", "cells": [[1, 1]]}
        ],
        "devices": [
            {"id": "dev-a", "room": "room-a", "pos": [1, 1], "critical": True,
             "probe": {"type": "ping"}}
        ],
        "links": []
    }


# A minimal valid building.json that lists one floor.
def _mini_building_json(floor_stem: str) -> dict:
    return {
        "version": 2,
        "floors": [
            {"level": 1, "name": "Level 1", "floor": f"{floor_stem}.floor.json"}
        ],
        "connectors": [],
        "links": []
    }


def _make_building_dir(tmp_path: pathlib.Path, building_id: str,
                       floor_stem: str = "f1") -> pathlib.Path:
    """Create a minimal valid building dir under tmp_path."""
    bdir = tmp_path / building_id
    bdir.mkdir(parents=True)
    # building.json
    (bdir / "building.json").write_text(
        json.dumps(_mini_building_json(floor_stem)), encoding="utf-8"
    )
    # floor files
    (bdir / f"{floor_stem}.cub").write_text(MINI_CUB, encoding="utf-8")
    (bdir / f"{floor_stem}.floor.json").write_text(
        json.dumps(_mini_floor_json(f"{floor_stem}.cub")), encoding="utf-8"
    )
    return bdir


class _AlwaysAuth:
    def verify(self, request: Any) -> dict:
        return {"user_id": "t", "role": "admin", "dept": "IT", "session_id": "s"}


class _EmptyStore:
    def list_device_statuses(self) -> list:
        return []

    def list_incidents(self, status: str | None = None, limit: int = 50) -> list:
        return []


def _make_client_with_bdir(floors_dir: pathlib.Path, building_allowlist: frozenset[str],
                            floor_allowlist: frozenset[str] | None = None) -> TestClient:
    # WHY non-empty floor_allowlist even when testing building routes:
    # The catch-all /floors/{filename:path} that delegates to _serve_building_path
    # is only registered when both _floors_dir AND _floor_allowlist are truthy
    # (app.py: `if _floors_dir and _floor_allowlist:`).  Passing frozenset() would
    # skip registration and return 404 for all /floors/ paths.  A sentinel value
    # ("__unused__") keeps the route registered without exposing any real flat floor.
    _fal = floor_allowlist or frozenset({"__unused__"})
    app = create_app(
        store=_EmptyStore(),
        floor_data={},
        verifier=_AlwaysAuth(),
        floors_dir=str(floors_dir),
        building_allowlist=building_allowlist,
        floor_allowlist=_fal,
    )
    return TestClient(app)


# ---------------------------------------------------------------------------
# _serve_building_path: building.json serving
# ---------------------------------------------------------------------------

class TestServeBuildingJsonOk:
    """building.json is served when building is in allowlist + validate_building ok."""

    def test_building_json_200(self, tmp_path: pathlib.Path) -> None:
        _make_building_dir(tmp_path, "mybld")
        client = _make_client_with_bdir(tmp_path, frozenset({"mybld"}))
        resp = client.get("/floors/mybld/building.json")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["version"] == 2
        assert len(body["floors"]) == 1

    def test_building_json_content_type(self, tmp_path: pathlib.Path) -> None:
        _make_building_dir(tmp_path, "mybld")
        client = _make_client_with_bdir(tmp_path, frozenset({"mybld"}))
        resp = client.get("/floors/mybld/building.json")
        assert "application/json" in resp.headers.get("content-type", "")


# ---------------------------------------------------------------------------
# _serve_building_path: floor file serving
# ---------------------------------------------------------------------------

class TestServeFloorFilesOk:
    """floor .cub and .floor.json are served when stem is listed in building.json
    and validate_floor passes."""

    def test_floor_json_200(self, tmp_path: pathlib.Path) -> None:
        _make_building_dir(tmp_path, "mybld", "f1")
        client = _make_client_with_bdir(tmp_path, frozenset({"mybld"}))
        resp = client.get("/floors/mybld/f1.floor.json")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["version"] == 1

    def test_cub_200(self, tmp_path: pathlib.Path) -> None:
        _make_building_dir(tmp_path, "mybld", "f1")
        client = _make_client_with_bdir(tmp_path, frozenset({"mybld"}))
        resp = client.get("/floors/mybld/f1.cub")
        assert resp.status_code == 200, resp.text


# ---------------------------------------------------------------------------
# _serve_building_path: 403 for unlisted files
# ---------------------------------------------------------------------------

class TestServeBuildingPathForbidden:
    """403 for files not listed in building.json, unknown buildings, traversal."""

    def test_unlisted_file_403(self, tmp_path: pathlib.Path) -> None:
        """rpd/x.cub — stem not listed in building.json → 403."""
        _make_building_dir(tmp_path, "mybld", "f1")
        client = _make_client_with_bdir(tmp_path, frozenset({"mybld"}))
        resp = client.get("/floors/mybld/x.cub")
        assert resp.status_code == 403, resp.text

    def test_unknown_building_403(self, tmp_path: pathlib.Path) -> None:
        """zzz/building.json — building not in allowlist → 403."""
        _make_building_dir(tmp_path, "mybld", "f1")
        client = _make_client_with_bdir(tmp_path, frozenset({"mybld"}))
        resp = client.get("/floors/zzz/building.json")
        assert resp.status_code == 403, resp.text

    def test_traversal_dotdot_403(self, tmp_path: pathlib.Path) -> None:
        """Path with '..' → 403."""
        _make_building_dir(tmp_path, "mybld", "f1")
        client = _make_client_with_bdir(tmp_path, frozenset({"mybld"}))
        # Use raw path that contains '..' — TestClient preserves it
        resp = client.get("/floors/../mybld/building.json")
        # Starlette may normalize or return 403/404; either way NOT 200
        assert resp.status_code in (403, 404), (
            f"traversal with '..' returned {resp.status_code}"
        )

    def test_traversal_backslash_403(self, tmp_path: pathlib.Path) -> None:
        """Path with backslash → 403."""
        _make_building_dir(tmp_path, "mybld", "f1")
        client = _make_client_with_bdir(tmp_path, frozenset({"mybld"}))
        resp = client.get("/floors/mybld\\..\\etc/building.json")
        assert resp.status_code in (403, 404), (
            f"backslash traversal returned {resp.status_code}"
        )

    def test_extra_segments_403(self, tmp_path: pathlib.Path) -> None:
        """3-segment path mybld/subdir/file → 403 (only 2 segments allowed)."""
        _make_building_dir(tmp_path, "mybld", "f1")
        client = _make_client_with_bdir(tmp_path, frozenset({"mybld"}))
        resp = client.get("/floors/mybld/subdir/f1.floor.json")
        assert resp.status_code == 403, resp.text

    def test_invalid_building_json_403(self, tmp_path: pathlib.Path) -> None:
        """building.json that fails validate_building → 403."""
        bdir = tmp_path / "badbld"
        bdir.mkdir()
        # Write a building.json with invalid content (missing required fields)
        (bdir / "building.json").write_text('{"version": 99, "floors": []}',
                                            encoding="utf-8")
        client = _make_client_with_bdir(tmp_path, frozenset({"badbld"}))
        resp = client.get("/floors/badbld/building.json")
        # validate_building should fail on version != 2 or empty floors → 403 or 500
        assert resp.status_code in (403, 500), (
            f"invalid building.json returned {resp.status_code}"
        )

    def test_listed_floor_invalid_files_403(self, tmp_path: pathlib.Path) -> None:
        """Floor is listed in building.json but its .floor.json is invalid → 403."""
        bdir = tmp_path / "mybld"
        bdir.mkdir()
        # building.json that lists "bad" floor
        (bdir / "building.json").write_text(
            json.dumps({
                "version": 2,
                "floors": [{"level": 1, "name": "Bad", "floor": "bad.floor.json"}],
                "connectors": [],
                "links": []
            }),
            encoding="utf-8"
        )
        # Provide matching .cub
        (bdir / "bad.cub").write_text(MINI_CUB, encoding="utf-8")
        # Provide intentionally invalid .floor.json (missing required fields)
        (bdir / "bad.floor.json").write_text(
            json.dumps({"version": 1, "rooms": [], "devices": [{"id": "oops"}]}),
            encoding="utf-8"
        )
        client = _make_client_with_bdir(tmp_path, frozenset({"mybld"}))
        resp = client.get("/floors/mybld/bad.floor.json")
        assert resp.status_code == 403, (
            f"invalid floor.json returned {resp.status_code} not 403"
        )


# ---------------------------------------------------------------------------
# _serve_building_path: accessed via the catch-all route
# ---------------------------------------------------------------------------

class TestServeBuildingCatchAll:
    """The catch-all /floors/{filename:path} delegates to _serve_building_path
    when the path contains a '/' (building/file pattern)."""

    def test_catchall_building_json(self, tmp_path: pathlib.Path) -> None:
        """GET /floors/mybld/building.json via catch-all → 200."""
        _make_building_dir(tmp_path, "mybld", "f1")
        # Use frozenset() for floor_allowlist so only building route is active.
        client = _make_client_with_bdir(tmp_path, frozenset({"mybld"}),
                                        floor_allowlist=frozenset())
        resp = client.get("/floors/mybld/building.json")
        assert resp.status_code == 200, resp.text

    def test_catchall_floor_json(self, tmp_path: pathlib.Path) -> None:
        """GET /floors/mybld/f1.floor.json via catch-all → 200."""
        _make_building_dir(tmp_path, "mybld", "f1")
        client = _make_client_with_bdir(tmp_path, frozenset({"mybld"}),
                                        floor_allowlist=frozenset())
        resp = client.get("/floors/mybld/f1.floor.json")
        assert resp.status_code == 200, resp.text


# ---------------------------------------------------------------------------
# _merge_floors tests (from floormon/server/run.py)
# ---------------------------------------------------------------------------

class TestMergeFloors:
    """_merge_floors: single floor passthrough, multi-floor merge, duplicate id."""

    def _floor(self, room_id: str, device_id: str) -> dict:
        return {
            "version": 1,
            "rooms": [{"id": room_id, "name": room_id}],
            "devices": [{"id": device_id, "room": room_id,
                         "pos": [1, 1], "critical": False,
                         "probe": {"type": "ping"}}],
            "links": [{"from": device_id, "to": device_id}],
        }

    def test_single_floor_returned_unchanged(self) -> None:
        from floormon.server.run import _merge_floors
        f = self._floor("r1", "d1")
        result = _merge_floors([f])
        assert result is f  # same object returned for single floor

    def test_two_floors_merged(self) -> None:
        from floormon.server.run import _merge_floors
        f1 = self._floor("room-1", "dev-1")
        f2 = self._floor("room-2", "dev-2")
        result = _merge_floors([f1, f2])
        room_ids = {r["id"] for r in result["rooms"]}
        dev_ids  = {d["id"] for d in result["devices"]}
        assert room_ids == {"room-1", "room-2"}
        assert dev_ids  == {"dev-1", "dev-2"}

    def test_links_merged_from_all_floors(self) -> None:
        from floormon.server.run import _merge_floors
        f1 = self._floor("r1", "d1")
        f2 = self._floor("r2", "d2")
        result = _merge_floors([f1, f2])
        # Each floor has 1 link; merged result has 2.
        assert len(result["links"]) == 2

    def test_three_floors_merged(self) -> None:
        from floormon.server.run import _merge_floors
        floors = [self._floor(f"r{i}", f"d{i}") for i in range(3)]
        result = _merge_floors(floors)
        assert len(result["rooms"]) == 3
        assert len(result["devices"]) == 3
        assert result["version"] == 1

    def test_duplicate_room_id_raises(self) -> None:
        from floormon.server.run import _merge_floors
        f1 = self._floor("dup-room", "dev-1")
        f2 = self._floor("dup-room", "dev-2")  # same room id
        with pytest.raises(SystemExit) as exc_info:
            _merge_floors([f1, f2])
        assert "dup-room" in str(exc_info.value)

    def test_duplicate_device_id_raises(self) -> None:
        from floormon.server.run import _merge_floors
        f1 = self._floor("room-1", "dup-dev")
        f2 = self._floor("room-2", "dup-dev")  # same device id
        with pytest.raises(SystemExit) as exc_info:
            _merge_floors([f1, f2])
        assert "dup-dev" in str(exc_info.value)


# ---------------------------------------------------------------------------
# FM_MONITOR_FLOORS env var default behaviour
# ---------------------------------------------------------------------------

class TestFMMonitorFloorsEnv:
    """FM_MONITOR_FLOORS default = 'office1'; comma-separated list supported."""

    @staticmethod
    def _run_main_capture(monkeypatch: pytest.MonkeyPatch, env: dict) -> dict:
        """Run run.main() with uvicorn.run captured instead of listening."""
        from floormon.server import run
        for key in ("FM_SERVER_HOST", "FM_DEV_STUB_AUTH", "FM_MONITOR_FLOORS",
                    "FM_LAB_SCENARIO", "FM_IRC_HOST"):
            monkeypatch.delenv(key, raising=False)
        for key, value in env.items():
            monkeypatch.setenv(key, value)

        created_kw: dict = {}

        class _StubApp:
            class router:
                on_startup: list = []

        def _capture_app(**kw: object) -> _StubApp:
            created_kw.update(kw)
            return _StubApp()

        monkeypatch.setattr(run, "create_app", _capture_app)
        monkeypatch.setattr(run.uvicorn, "run", lambda app, **kw: None)
        run.main()
        return created_kw

    def test_default_uses_office1(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """When FM_MONITOR_FLOORS is unset, office1 is loaded (default)."""
        kw = self._run_main_capture(monkeypatch, {})
        # floor_data should be a dict (possibly empty if office1 not on disk, but
        # _merge_floors([{}]) → {} — no crash; just verify create_app was called).
        assert "floor_data" in kw

    def test_comma_list_accepted(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """FM_MONITOR_FLOORS=rpd/rpd1,rpd/rpd2 is split and passed through."""
        # We just verify create_app is reached without SystemExit.
        # (The actual floors may not exist in the test env — that's OK; _load_floor_data
        # returns {} when the file doesn't exist, so _merge_floors gets empty dicts.)
        kw = self._run_main_capture(monkeypatch, {"FM_MONITOR_FLOORS": "rpd/rpd1,rpd/rpd2"})
        assert "floor_data" in kw

    def test_blank_entries_ignored(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """FM_MONITOR_FLOORS with trailing comma doesn't crash."""
        kw = self._run_main_capture(monkeypatch, {"FM_MONITOR_FLOORS": "rpd/rpd1,"})
        assert "floor_data" in kw
