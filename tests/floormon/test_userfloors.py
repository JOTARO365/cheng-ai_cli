"""
tests/floormon/test_userfloors.py
---------------------------------
User-created floor plans: input checks, storage, ping monitoring, AI draft, API.
No real network traffic: probes are fakes and subprocess.run is patched.

Run:
    .venv/Scripts/python.exe -m pytest tests/floormon/test_userfloors.py -q
"""
from __future__ import annotations

import asyncio
import base64
import copy
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from collectors import ping
from floormon.bus import Bus
from floormon.floors.validator import validate_floor
from floormon.probes.base import ProbeResult
from floormon.server.app import create_app
from floormon.server.auth import _NullVerifier, _StubVerifier
from floormon.server.run import _LabStore
from floormon.userfloors import draft
from floormon.userfloors.codex_vision import CodexVision
from floormon.userfloors.model import PlanError, parse_plan, to_floor_files
from floormon.userfloors.monitor import FloorService
from floormon.userfloors.store import FloorStore

ORIGIN = "http://127.0.0.1:8765"

PLAN = {
    "name": "ห้องของฉัน",
    "width": 16,
    "height": 10,
    "rooms": [
        {"name": "Bedroom", "cells": [[x, y] for y in range(1, 6) for x in range(1, 7)]},
        {"name": "Desk", "cells": [[x, y] for y in range(1, 6) for x in range(7, 12)]},
    ],
    "devices": [
        {"id": "router", "type": "router", "pos": [1, 1], "ip": "192.168.1.1", "critical": True},
        {"id": "macbook", "type": "laptop", "pos": [8, 2], "ip": "192.168.1.20"},
        {"id": "notebook", "type": "laptop", "pos": [9, 2], "ip": "192.168.1.21", "sleeps": False},
        {"id": "ipad", "type": "tablet", "pos": [3, 3]},
    ],
    "links": [{"from": "router", "to": "macbook"}, {"from": "router", "to": "notebook"}],
}


def plan_with(**changes) -> dict:
    plan = copy.deepcopy(PLAN)
    plan.update(changes)
    return plan


def device_with(**changes) -> dict:
    plan = copy.deepcopy(PLAN)
    plan["devices"][1].update(changes)
    return plan


# ── input checks ────────────────────────────────────────────────────────────

def test_valid_plan_is_normalised():
    data = parse_plan(PLAN).data
    by_id = {d["id"]: d for d in data["devices"]}
    assert by_id["macbook"]["sleeps"] is True      # laptops sleep by default
    assert by_id["notebook"]["sleeps"] is False    # unless the user says otherwise
    assert by_id["router"]["sleeps"] is False
    assert by_id["ipad"]["ip"] == ""
    assert parse_plan(data).data == data           # stable when sent back


@pytest.mark.parametrize("ip", [
    "8.8.8.8", "127.0.0.1", "169.254.1.1", "0.0.0.0", "224.0.0.1", "example.com",
    "-t", "192.168.1.255.1", "192.168.0.0", "::1", "192.168.1.1; id", 5,
])
def test_only_private_ipv4_is_accepted(ip):
    with pytest.raises(PlanError, match="IP"):
        parse_plan(device_with(ip=ip))


@pytest.mark.parametrize("bad, word", [
    (device_with(ip="192.168.1.1"), "used by another"),
    (device_with(id="router"), "id used twice"),
    (device_with(id="Mac Book"), "id must be"),
    (device_with(type="toaster"), "type must be"),
    (device_with(pos=[14, 8]), "inside a room"),
    (device_with(pos=[1, 1]), "already on that cell"),
    (device_with(pos=[True, 2]), "inside a room"),
    (device_with(critical="yes"), "critical"),
    (plan_with(name="a\x00b"), "name"),
    (plan_with(width=500), "width"),
    (plan_with(width=True), "width"),
    (plan_with(rooms=[]), "rooms"),
    (plan_with(rooms=[{"name": "edge", "cells": [[0, 1]]}], devices=[], links=[]), "outside"),
    (plan_with(rooms=[{"name": "a", "cells": [[1, 1]]}, {"name": "b", "cells": [[1, 1]]}],
               devices=[], links=[]), "already belongs"),
    (plan_with(links=[{"from": "router", "to": "ghost"}]), "both ends"),
    (plan_with(links=[{"from": "router", "to": "router"}]), "itself"),
    (plan_with(links=[{"from": "router", "to": "macbook"},
                      {"from": "macbook", "to": "router"}]), "loop"),
    ([], "object"),
])
def test_bad_plans_are_rejected(bad, word):
    with pytest.raises(PlanError, match=word):
        parse_plan(bad)


# ── files ───────────────────────────────────────────────────────────────────

def test_floor_files_pass_the_shipped_validator_and_hold_no_ip(tmp_path):
    cub, floor = to_floor_files(parse_plan(PLAN), "u-0000abcd")
    (tmp_path / "floor.cub").write_text(cub, encoding="utf-8")
    (tmp_path / "floor.json").write_text(json.dumps(floor), encoding="utf-8")
    result = validate_floor(tmp_path / "floor.cub", tmp_path / "floor.json")
    assert result.ok, result.errors
    assert "192.168" not in json.dumps(floor)
    assert [r["id"] for r in floor["rooms"]] == ["u-0000abcd-r1", "u-0000abcd-r2"]


def test_store_save_replace_delete(tmp_path):
    store = FloorStore(tmp_path / "floors")
    floor_id = store.new_id()
    store.save(floor_id, parse_plan(PLAN))
    assert store.ids() == [floor_id]
    store.save(floor_id, parse_plan(plan_with(name="renamed")))
    assert store.load(floor_id).name == "renamed"
    assert [p.name for p in (tmp_path / "floors").iterdir()] == [floor_id]   # no leftovers
    store.delete(floor_id)
    assert store.ids() == []


@pytest.mark.parametrize("floor_id", ["..", "u-../..", "u-ABCDEF12", "office1", "u-00000000"])
def test_store_rejects_bad_or_unknown_ids(tmp_path, floor_id):
    with pytest.raises(KeyError):
        FloorStore(tmp_path).path(floor_id)


# ── monitoring ──────────────────────────────────────────────────────────────

class FakeProbeFactory:
    def __init__(self) -> None:
        self.alive: dict[str, bool] = {}
        self.pinged: list[str] = []

    def __call__(self, host: str):
        factory = self

        class _Probe:
            def check(self, device_id: str) -> ProbeResult:
                factory.pinged.append(host)
                return ProbeResult(ok=factory.alive.get(host, True), detail="fake",
                                   ts=datetime.now(timezone.utc))

        return _Probe()


async def _until(condition, seconds: float = 3.0) -> None:
    for _ in range(int(seconds / 0.02)):
        if condition():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("condition not reached")


def _service(tmp_path, probes, floor_data=None):
    store = _LabStore()
    data = floor_data if floor_data is not None else {}
    service = FloorService(
        FloorStore(tmp_path), store=store, bus=Bus(), floor_data=data,
        interval_sec=0.02, probe_factory=probes)
    return service, store, data


def _status(store, device_id):
    entry = store.get_device_status(device_id)
    return entry.status if entry else None


def test_real_devices_report_down_but_sleeping_ones_do_not(tmp_path):
    probes = FakeProbeFactory()

    async def scenario():
        service, store, data = _service(tmp_path, probes)
        floor_id = await service.create(parse_plan(PLAN))
        try:
            await _until(lambda: _status(store, "macbook") == "OK")
            assert "ipad" not in [d for d in probes.pinged]
            assert {d["id"] for d in data["devices"]} >= {"router", "macbook", "ipad"}

            probes.alive.update({"192.168.1.20": False, "192.168.1.21": False})
            await _until(lambda: _status(store, "notebook") == "DOWN")
            assert _status(store, "macbook") == "UNKNOWN"      # sleeps: quiet
            assert _status(store, "ipad") in (None, "UNKNOWN")  # no address
            await _until(lambda: store.list_incidents(status="open"))
            affected = {d for i in store.list_incidents(status="open") for d in i.affected}
            assert affected == {"notebook"}
        finally:
            await service.delete(floor_id)
        assert data == {"rooms": [], "devices": [], "links": []}
        assert store.list_device_statuses() == []
        assert store.list_incidents(status="open") == []

    asyncio.run(scenario())


def test_saved_floors_are_monitored_again_after_restart(tmp_path):
    probes = FakeProbeFactory()

    async def scenario():
        first, _, _ = _service(tmp_path, probes)
        await first.create(parse_plan(PLAN))
        await first.stop_all()
        second, store, data = _service(tmp_path, probes)
        await second.start_all()
        try:
            await _until(lambda: _status(store, "router") == "OK")
            assert len(data["devices"]) == 4
        finally:
            await second.stop_all()

    asyncio.run(scenario())


def test_device_ids_must_be_unique_across_floors(tmp_path):
    async def scenario():
        shipped = {"rooms": [], "devices": [{"id": "router"}], "links": []}
        service, _, _ = _service(tmp_path, FakeProbeFactory(), shipped)
        with pytest.raises(PlanError, match="already used"):
            await service.create(parse_plan(PLAN))
        assert service.files.ids() == []
        other, _, _ = _service(tmp_path / "b", FakeProbeFactory())
        floor_id = await other.create(parse_plan(PLAN))
        with pytest.raises(PlanError, match="already used"):
            await other.create(parse_plan(PLAN))
        await other.update(floor_id, parse_plan(PLAN))   # a floor may keep its own ids
        await other.stop_all()

    asyncio.run(scenario())


# ── Windows ping ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("windows, output, alive", [
    (True, b"Reply from 192.168.1.20: bytes=32 time=3ms TTL=64", True),
    (True, b"Reply from 192.168.1.5: Destination host unreachable.", False),
    (False, b"64 bytes from 192.168.1.20: icmp_seq=1 ttl=64 time=3 ms", True),
])
def test_ping_needs_a_real_echo_reply(monkeypatch, windows, output, alive):
    monkeypatch.setattr(ping, "_IS_WINDOWS", windows)
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw:
                        subprocess.CompletedProcess(cmd, 0, stdout=output, stderr=b""))
    assert ping.ping_host("192.168.1.20").alive is alive


# ── AI draft ────────────────────────────────────────────────────────────────

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64


def op(name="Bedroom", x0=1, y0=1, x1=6, y1=6, kind="room"):
    return {"op": kind, "name": name, "x0": x0, "y0": y0, "x1": x1, "y1": y1}


REPLY = json.dumps({"ops": [op(), op("Bath", 6, 1, 9, 3)], "devices": [{"id": "evil"}]})


def test_draft_returns_only_room_tools():
    reply = json.dumps({"ops": [
        op(), {"op": "device_add", "id": "evil", "x0": 1, "y0": 1, "x1": 1, "y1": 1},
        {"op": "link_add", "from": "a", "to": "b"}, op("", 2, 2, 3, 3, kind="erase"),
    ]})
    result = draft.draft_from_reply("Sure!\n```json\n" + reply + "\n```")
    assert set(result) == {"width", "height", "ops", "rooms"}
    assert [o["op"] for o in result["ops"]] == ["room", "erase"] and result["rooms"] == 1
    assert all(set(o) == {"op", "name", "x0", "y0", "x1", "y1"} for o in result["ops"])


def test_draft_repairs_swapped_and_edge_corners():
    result = draft.draft_from_reply(json.dumps({"ops": [op("A", 999999999, 30, -5, 0)]}))
    assert result["ops"] == [op("A", 1, 1, draft.GRID_W - 2, draft.GRID_H - 2)]


@pytest.mark.parametrize("reply", [
    "no json here", "{", "[1]", "{}", '{"ops": []}',
    json.dumps({"ops": [op("")]}),                      # a room needs a name
    json.dumps({"ops": [op("A", 1.5)]}),                # whole numbers only
    json.dumps({"ops": [op(), op(kind="erase")]}),      # everything erased again
    json.dumps({"ops": [op()] * (draft.MAX_OPS + 1)}),
])
def test_draft_rejects_unusable_replies(reply):
    with pytest.raises(draft.DraftError):
        draft.draft_from_reply(reply)


def test_draft_accepts_only_png_or_jpeg():
    assert draft.image_mime(PNG) == "image/png"
    for bad in (b"", b"GIF89a", b"<svg/>", PNG + b"0" * draft.MAX_IMAGE_BYTES):
        with pytest.raises(draft.DraftError):
            draft.image_mime(bad)


# ── Codex runner (a fake CLI stands in; no network, no quota) ────────────────

FAKE_CODEX = """
import json, os, sys, time
args = sys.argv[1:]
sys.stdin.reconfigure(encoding="utf-8")   # the real CLI reads UTF-8
prompt = sys.stdin.read()
mode = prompt.split()[0]
out = args[args.index("-o") + 1]
if mode == "ok":
    seen = {"args": args, "prompt": prompt, "cwd": os.getcwd(),
            "secret": [k for k in os.environ if k.startswith(("OPENAI_API", "FM_"))]}
    open(out, "w", encoding="utf-8").write(json.dumps(seen))
elif mode == "limit":
    print(json.dumps({"type": "turn.failed", "error": {"message": "You hit your usage limit"}}))
    sys.exit(1)
elif mode == "login":
    print("Not logged in", file=sys.stderr); sys.exit(1)
elif mode == "chatty":
    print(json.dumps({"type": "item.completed", "item": {"type": "agent_message",
          "text": "usage limit"}}))
    sys.exit(2)
elif mode == "hang":
    time.sleep(60)
"""


def _codex(tmp_path, **kwargs):
    script = tmp_path / "fake_codex.py"
    script.write_text(FAKE_CODEX, encoding="utf-8")
    return CodexVision([sys.executable, str(script)], **kwargs)


def test_codex_runs_locked_down(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret")
    monkeypatch.setenv("FM_TUNNEL_TOKEN", "secret")
    seen = json.loads(_codex(tmp_path)("ok ภาพ $(id)", PNG, "image/png"))
    args = seen["args"]
    assert args[args.index("--sandbox") + 1] == "read-only"
    for flag in ("--ephemeral", "--ignore-user-config", "--ignore-rules"):
        assert flag in args
    disabled = {args[i + 1] for i, a in enumerate(args) if a == "--disable"}
    assert {"shell_tool", "unified_exec", "view_image", "browser_use", "hooks"} <= disabled
    assert 'web_search="disabled"' in args and 'approval_policy="never"' in args
    assert not any("--dangerously" in a for a in args)
    assert seen["prompt"] == "ok ภาพ $(id)" and not any("ภาพ" in a for a in args)
    assert args[-1] == "-" and args[args.index("--image") + 1].endswith("plan.png")
    assert seen["secret"] == []
    assert "fm-codex-" in seen["cwd"] and not Path(seen["cwd"]).exists()   # temp, removed


@pytest.mark.parametrize("mode, code", [
    ("limit", "ai_limit"), ("login", "ai_login"), ("chatty", "draft_failed"),
])
def test_codex_failures_have_codes(tmp_path, mode, code):
    with pytest.raises(draft.DraftError) as caught:
        _codex(tmp_path)(mode, PNG, "image/png")
    assert caught.value.code == code


def test_codex_timeout(tmp_path):
    with pytest.raises(draft.DraftError) as caught:
        _codex(tmp_path, timeout_sec=1)("hang", PNG, "image/png")
    assert caught.value.code == "ai_timeout"


# ── API ─────────────────────────────────────────────────────────────────────

def _client(tmp_path, verifier=None, vision=None):
    probes = FakeProbeFactory()
    data: dict = {}
    service = FloorService(FloorStore(tmp_path), store=_LabStore(), bus=Bus(),
                           floor_data=data, interval_sec=60, probe_factory=probes)
    app = create_app(floor_data=data, verifier=verifier or _StubVerifier(),
                     user_floors=service, public_base_url=ORIGIN)
    if vision is not None:
        # Rebuild the router with a fake AI (no shipped adapter reads pictures yet).
        from fastapi import FastAPI
        from floormon.userfloors.api import create_router
        app = FastAPI()
        app.include_router(create_router(service, verifier=_StubVerifier(),
                                         allowed_origins=frozenset({ORIGIN}), vision=vision))
    return TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 50000),
                      headers={"origin": ORIGIN})


def test_api_create_read_update_delete(tmp_path):
    with _client(tmp_path) as client:
        created = client.post("/api/v1/floorplans", json=PLAN)
        assert created.status_code == 201, created.text
        floor_id = created.json()["data"]["id"]
        listed = client.get("/api/v1/floorplans").json()["data"]
        assert listed["plans"][0]["devices"] == 4 and listed["image_draft"] is False
        assert client.get(f"/api/v1/floorplans/{floor_id}").json()["data"]["plan"]["name"] == PLAN["name"]
        assert client.get(f"/api/v1/floorplans/{floor_id}/floor.cub").text.startswith("NO ")
        layout = client.get(f"/api/v1/floorplans/{floor_id}/floor.json")
        assert layout.json()["cub"] == "floor.cub" and "192.168" not in layout.text
        assert client.put(f"/api/v1/floorplans/{floor_id}",
                          json=plan_with(name="new")).status_code == 200
        assert client.delete(f"/api/v1/floorplans/{floor_id}").status_code == 200
        assert client.get(f"/api/v1/floorplans/{floor_id}").status_code == 404
        assert client.delete("/api/v1/floorplans/u-ffffffff").status_code == 404


@pytest.mark.parametrize("role, allowed, keeps", [("it_admin", False, True), ("it_admin", True, False), ("owner", False, False)])
def test_only_the_mac_right_lets_a_plan_edit_forget_a_mac(tmp_path, role, allowed, keeps):
    from fastapi import FastAPI
    from floormon.userfloors.api import create_router

    class Verifier:
        def verify(self, request):
            return {"user_id": "boss", "role": role}

    told: list = []
    service = FloorService(FloorStore(tmp_path), store=_LabStore(), bus=Bus(), floor_data={},
                           interval_sec=60, probe_factory=FakeProbeFactory())
    service.on_removed = lambda ids, keep_mac=False: told.append(keep_mac)
    app = FastAPI()
    app.include_router(create_router(service, verifier=Verifier(), allowed_origins=frozenset({ORIGIN}),
                                     may_forget_mac=lambda session: allowed))
    with TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 50000), headers={"origin": ORIGIN}) as client:
        floor_id = client.post("/api/v1/floorplans", json=PLAN).json()["data"]["id"]
        assert client.delete(f"/api/v1/floorplans/{floor_id}").status_code == 200
    assert told == [keeps]


def test_api_reports_every_problem(tmp_path):
    with _client(tmp_path) as client:
        reply = client.post("/api/v1/floorplans", json=device_with(ip="8.8.8.8", type="x"))
        error = reply.json()["error"]
        assert reply.status_code == 400 and error["code"] == "invalid_plan"
        assert len(error["details"]) == 2


@pytest.mark.parametrize("method, path", [
    ("get", "/api/v1/floorplans"), ("post", "/api/v1/floorplans"),
    ("get", "/api/v1/floorplans/u-00000000"), ("put", "/api/v1/floorplans/u-00000000"),
    ("delete", "/api/v1/floorplans/u-00000000"),
    ("get", "/api/v1/floorplans/u-00000000/floor.json"),
    ("get", "/api/v1/floorplans/u-00000000/floor.cub"),
    ("post", "/api/v1/floorplans/draft"),
])
def test_api_is_closed_to_strangers(tmp_path, method, path):
    with _client(tmp_path) as client:
        proxied = client.request(method, path, headers={"x-forwarded-for": "1.2.3.4"})
        assert proxied.status_code == 403
    with _client(tmp_path, verifier=_NullVerifier()) as client:
        assert client.request(method, path).status_code == 403


def test_api_write_needs_allowed_origin_and_json(tmp_path):
    with _client(tmp_path) as client:
        evil = client.post("/api/v1/floorplans", json=PLAN, headers={"origin": "http://evil.example"})
        assert evil.status_code == 403
        form = client.post("/api/v1/floorplans", content=json.dumps(PLAN),
                           headers={"content-type": "text/plain"})
        assert form.status_code == 415
        huge = client.post("/api/v1/floorplans", json={"name": "x" * 600_000})
        assert huge.status_code == 413
        assert client.post("/api/v1/floorplans", json=[1]).status_code == 400


def test_api_draft_without_ai_says_so(tmp_path):
    with _client(tmp_path) as client:
        reply = client.post("/api/v1/floorplans/draft", json={"consent": True})
        assert reply.status_code == 503 and reply.json()["error"]["code"] == "no_vision_ai"


def test_api_draft_needs_consent_and_returns_rooms(tmp_path):
    calls = []

    def vision(prompt, image, mime):
        calls.append(mime)
        return REPLY

    image = base64.b64encode(PNG).decode()
    with _client(tmp_path, vision=vision) as client:
        refused = client.post("/api/v1/floorplans/draft", json={"image": image})
        assert refused.json()["error"]["code"] == "consent_required" and calls == []
        bad = client.post("/api/v1/floorplans/draft", json={"image": "!!", "consent": True})
        assert bad.json()["error"]["code"] == "bad_image" and calls == []
        good = client.post("/api/v1/floorplans/draft", json={"image": image, "consent": True})
        assert good.status_code == 200 and good.json()["data"]["rooms"] == 2
        assert calls == ["image/png"]


# ── ARP check for devices that ignore ping ──────────────────────────────────

def _ping_says(monkeypatch, alive: bool) -> None:
    from floormon.probes import real

    monkeypatch.setattr(real, "ping_host", lambda host, timeout_ms=1000: ping.PingResult(
        host=host, alive=alive, latency_ms=3.0 if alive else None))


@pytest.mark.parametrize("answer, ok", [(True, True), (False, False), (None, False)])
def test_arp_decides_only_when_ping_fails(monkeypatch, answer, ok):
    from floormon.probes.real import RealProbe

    asked: list[str] = []

    def arp(host):
        asked.append(host)
        return answer

    _ping_says(monkeypatch, False)
    result = RealProbe("192.168.1.35", arp=arp).check("tv")
    assert result.ok is ok and asked == ["192.168.1.35"]
    assert ("answers ARP" in result.detail) is ok

    asked.clear()
    _ping_says(monkeypatch, True)
    assert RealProbe("192.168.1.35", arp=arp).check("tv").ok and asked == []


def test_arp_failure_never_raises(monkeypatch):
    from floormon.probes.real import RealProbe

    def broken(host):
        raise OSError("no adapter")

    _ping_says(monkeypatch, False)
    assert RealProbe("192.168.1.35", arp=broken).check("tv").ok is False
    assert RealProbe("192.168.1.35").check("tv").ok is False      # no ARP check set


def test_user_floors_use_the_arp_check():
    from floormon.probes.arp import arp_alive
    from floormon.userfloors.monitor import FloorService, lan_probe

    assert lan_probe("192.168.1.35")._arp is arp_alive
    assert FloorService.__init__.__kwdefaults__["probe_factory"] is lan_probe


@pytest.mark.parametrize("host", ["printer.local", "", "127.0.0.1", "224.0.0.1",
                                  "0.0.0.0", "fe80::1"])
def test_arp_cannot_tell_for_non_lan_addresses(monkeypatch, host):
    from floormon.probes import arp

    monkeypatch.setattr(arp, "_resolve", lambda *a: pytest.fail("must not send"))
    assert arp.arp_alive(host) is None


def test_arp_only_for_on_link_addresses_on_windows(monkeypatch):
    from floormon.probes import arp

    sent = []
    monkeypatch.setattr(arp, "_resolve", lambda address, i: sent.append((str(address), i)) or True)
    monkeypatch.setattr(arp.sys, "platform", "win32")
    monkeypatch.setattr(arp, "_direct_interface", lambda address: None)   # via a router
    assert arp.arp_alive("10.9.9.9") is None and sent == []
    monkeypatch.setattr(arp, "_direct_interface", lambda address: 7)
    assert arp.arp_alive("192.168.1.35") is True and sent == [("192.168.1.35", 7)]
    monkeypatch.setattr(arp.sys, "platform", "linux")
    assert arp.arp_alive("192.168.1.35") is None


# ── free walls ──────────────────────────────────────────────────────────────

def test_walls_are_normalised_saved_and_in_the_viewer_file(tmp_path):
    plan = parse_plan(plan_with(walls=[[6, 3, 1, 3], [1, 3, 6, 3], [4, 0, 4, 10]]))
    assert plan.data["walls"] == [[4, 0, 4, 10], [1, 3, 6, 3]]
    cub, floor = to_floor_files(plan, "u-0000abcd")
    assert floor["walls"] == plan.data["walls"]
    (tmp_path / "floor.cub").write_text(cub, encoding="utf-8")
    (tmp_path / "floor.json").write_text(json.dumps(floor), encoding="utf-8")
    assert validate_floor(tmp_path / "floor.cub", tmp_path / "floor.json").ok
    files = FloorStore(tmp_path / "store")
    files.save("u-0000abcd", plan)
    assert files.load("u-0000abcd").data["walls"] == plan.data["walls"]


def test_plans_without_walls_still_load():
    assert parse_plan(PLAN).data["walls"] == []


@pytest.mark.parametrize("walls", [
    "x", [[1, 1, 2, 2]], [[1, 1, 1, 1]], [[1, 1, 17, 1]], [[-1, 1, 3, 1]], [[1, 1, 3]],
    [[1, 1, 3.5, 1]], [[True, 1, 3, 1]], [[0, 0, 1, 0]] * 601,
])
def test_bad_walls_are_refused(walls):
    with pytest.raises(PlanError, match="wall"):
        parse_plan(plan_with(walls=walls))


# ── doors ───────────────────────────────────────────────────────────────────
# PLAN rooms: Bedroom x 1..6, Desk x 7..11, both y 1..5, grid 16 x 10.

def test_doors_are_saved_and_pass_the_floor_validator(tmp_path):
    doors = [[7, 3, "v"], [2, 1, "h"], [7, 3, "v"], [3, 6, "h"], [3, 3, "h"]]
    plan = parse_plan(plan_with(walls=[[1, 3, 6, 3]], doors=doors))
    assert plan.data["doors"] == [[2, 1, "h"], [3, 3, "h"], [7, 3, "v"], [3, 6, "h"]]
    cub, floor = to_floor_files(plan, "u-0000abcd")
    assert floor["doors"] == plan.data["doors"]
    (tmp_path / "floor.cub").write_text(cub, encoding="utf-8")
    (tmp_path / "floor.json").write_text(json.dumps(floor), encoding="utf-8")
    assert validate_floor(tmp_path / "floor.cub", tmp_path / "floor.json").ok


def test_plans_without_doors_still_load():
    assert parse_plan(PLAN).data["doors"] == []


@pytest.mark.parametrize("doors", [
    "x", [[3, 3, "h"]], [[14, 8, "v"]], [[2, 1, "x"]], [[2, 1]], [[2.0, 1, "h"]],
    [[True, 1, "h"]], [[2, 1, "h"]] * 401,
])
def test_bad_doors_are_refused(doors):
    with pytest.raises(PlanError, match="door"):
        parse_plan(plan_with(doors=doors))


# ── finding devices on the network (fakes only: no real traffic) ────────────

def _net(address="192.168.1.33", mask="255.255.255.0", gateway="192.168.1.1"):
    import ipaddress

    from floormon.probes.lan_scan import plan_network
    return plan_network(ipaddress.IPv4Address(address), ipaddress.IPv4Address(mask),
                        ipaddress.IPv4Address(gateway), 7)


def test_scan_lists_only_addresses_that_answer():
    from floormon.probes.lan_scan import scan_lan

    asked = []
    answers = {"192.168.1.1": bytes.fromhex("6420e411c524"), "192.168.1.33": b"\x00\xd4\x9e\xac\x9f'",
               "192.168.1.35": b"\xf4R\x93S\xb7\xf1"}

    def resolve(address, interface):
        asked.append((str(address), interface))
        return answers.get(str(address))

    result = scan_lan(local=_net, resolve=resolve,
                      name_of=lambda ip: "LAPTOP.local" if ip.endswith(".33") else ip)
    assert len(asked) == 254 and {i for _, i in asked} == {7}
    assert result["network"] == "192.168.1.0/24" and result["truncated"] is False
    assert [d["ip"] for d in result["devices"]] == list(answers)
    router, me, other = result["devices"]
    assert router["gateway"] and not router["self"] and router["name"] == ""
    assert me["self"] and me["name"] == "LAPTOP.local"
    assert other["mac"] == "F4-52-93-53-B7-F1"


def test_scan_is_limited_to_256_private_addresses():
    from floormon.probes.lan_scan import LanScanError

    wide = _net("10.20.30.40", "255.0.0.0", "10.0.0.1")
    assert str(wide.network) == "10.20.30.0/24" and wide.truncated
    assert str(_net(mask="255.255.255.192").network) == "192.168.1.0/26"
    with pytest.raises(LanScanError, match="private"):
        _net("8.8.4.4", "255.255.255.0", "8.8.4.1")


def test_scan_route_needs_sign_in_and_origin(tmp_path, monkeypatch):
    from floormon.probes import lan_scan

    calls = []
    monkeypatch.setattr(lan_scan, "scan_lan", lambda: calls.append(1) or
                        {"network": "192.168.1.0/24", "truncated": False, "devices": []})
    url = "/api/v1/floorplans/lan-scan"
    assert _client(tmp_path / "anon", _NullVerifier()).post(url, json={}).status_code == 403
    client = _client(tmp_path)
    assert client.post(url, json={}, headers={"Origin": "http://evil.example"}).status_code == 403
    assert client.post(url, json={},
                       headers={"x-forwarded-for": "203.0.113.9"}).status_code == 403
    assert calls == []
    for _ in range(3):                                   # reused for a few seconds
        reply = client.post(url, json={})
        assert reply.status_code == 200
        assert reply.json()["data"]["network"] == "192.168.1.0/24"
    assert calls == [1]


def test_scan_route_reports_why_it_cannot(tmp_path, monkeypatch):
    from floormon.probes import lan_scan

    def refuse():
        raise lan_scan.LanScanError("no default network")

    monkeypatch.setattr(lan_scan, "scan_lan", refuse)
    reply = _client(tmp_path).post("/api/v1/floorplans/lan-scan", json={})
    assert reply.status_code == 503
    assert reply.json()["error"] == {"code": "scan_unavailable", "msg": "no default network"}


@pytest.mark.parametrize("switch, role, status, code", [
    ("off", "owner", 503, "ai_off"),
    ("on", "it_admin", 403, "owner_only"),
])
def test_api_draft_obeys_the_ai_switch_and_the_subscription_rule(
        tmp_path, monkeypatch, switch, role, status, code):
    calls = []

    class Verifier(_StubVerifier):
        def verify(self, request):
            return {**super().verify(request), "role": role}

    from fastapi import FastAPI
    from floormon.userfloors.api import create_router
    app = FastAPI()
    app.include_router(create_router(None, verifier=Verifier(), allowed_origins=frozenset({ORIGIN}),
                                     vision=lambda *a: calls.append(a) or REPLY))
    monkeypatch.setenv("FM_AI", switch)
    with TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 50000),
                    headers={"origin": ORIGIN}) as client:
        reply = client.post("/api/v1/floorplans/draft",
                            json={"image": base64.b64encode(PNG).decode(), "consent": True})
    assert reply.status_code == status and reply.json()["error"]["code"] == code
    assert calls == []


def test_codex_does_not_run_when_ai_is_off(tmp_path, monkeypatch):
    monkeypatch.setenv("FM_AI", "off")
    with pytest.raises(draft.DraftError) as caught:
        _codex(tmp_path)("hello", PNG, "image/png")
    assert caught.value.code == "ai_off"
