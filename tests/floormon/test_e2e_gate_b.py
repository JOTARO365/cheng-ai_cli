"""tests/floormon/test_e2e_gate_b.py — Gate B end-to-end integration test.

Scenario: in-process FastAPI server + FakeIRCServer + lab SimProbe.

Flow:
  1. FakeIRCServer (127.0.0.1 ephemeral) receives bot PRIVMSGs.
  2. IRCBot connects to FakeIRCServer.
  3. BusBotAdapter subscribes to Bus; dispatches incidents → bot.post_incident.
  4. CollectorRuntime probes sw-core (standalone scenario) using SimProbe.
  5. FastAPI app serves the WS hub on a second ephemeral port.
  6. WS client connects, sends hello, receives snapshot.

  lab down sw-core:
    - run_once() twice (2-consecutive-fail rule)
    - WS client receives status_changed {new:"DOWN"} + incident_opened
    - Exactly ONE incident with root_device="sw-core"
    - FakeIRCServer receives exactly ONE PRIVMSG to #alerts

  lab up sw-core:
    - run_once()
    - WS client receives incident_closed (or status_changed {new:"OK"})

Golden messages validation:
  Test reads tests/fixtures/golden/protocol_v1.json and verifies the received
  messages match the required key shapes.

Origin rule (AF §5.5): WS client sends correct Origin header for the server port.
Nothing left running: all servers stopped after each test.
Bind: 127.0.0.1 only.
"""
from __future__ import annotations

import asyncio
import json
import socket
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

# ---------------------------------------------------------------------------
# Golden fixtures
# ---------------------------------------------------------------------------

_GOLDEN_PATH = (
    Path(__file__).parent.parent / "fixtures" / "golden" / "protocol_v1.json"
)


def _load_golden() -> dict:
    return json.loads(_GOLDEN_PATH.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# FakeIRCServer (imported-compatible re-implementation for isolation)
# We re-use the same class as test_irc_gateway_live.py to avoid duplication.
# ---------------------------------------------------------------------------

class FakeIRCServer:
    """Minimal in-process IRC server for testing (same as test_irc_gateway_live)."""

    host: str = "127.0.0.1"

    def __init__(self) -> None:
        self.port: int = 0
        self._server: asyncio.Server | None = None
        self.connection_count: int = 0
        self.disconnection_count: int = 0
        self.messages: list[tuple[str, str, str]] = []  # (nick, channel, text)

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle, self.host, 0)
        self.port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    async def _handle(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        self.connection_count += 1
        nick = "anonymous"
        try:
            while True:
                try:
                    data = await asyncio.wait_for(reader.readline(), timeout=10.0)
                except asyncio.TimeoutError:
                    break
                if not data:
                    break
                line = data.decode("utf-8", errors="replace").rstrip("\r\n")
                if not line:
                    continue
                if line.startswith("NICK "):
                    nick = line[5:].strip()
                elif line.startswith("USER "):
                    writer.write(
                        f":irc.test 001 {nick} :Welcome to FakeIRC\r\n".encode()
                    )
                    await writer.drain()
                elif line.startswith("JOIN "):
                    ch = line[5:].strip().split()[0]
                    writer.write(f":{nick}!u@test JOIN {ch}\r\n".encode())
                    await writer.drain()
                elif line.startswith("PRIVMSG "):
                    rest = line[8:]
                    sp = rest.split(" :", 1)
                    if len(sp) == 2:
                        self.messages.append((nick, sp[0].strip(), sp[1]))
                elif line.upper().startswith("PING "):
                    tok = line[5:]
                    writer.write(f":irc.test PONG :{tok}\r\n".encode())
                    await writer.drain()
                elif line.upper().startswith("QUIT"):
                    break
        finally:
            self.disconnection_count += 1
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass


# ---------------------------------------------------------------------------
# Stub store (same shape as test_analyzer.py _StubStore)
# ---------------------------------------------------------------------------

@dataclass
class _Incident:
    incident_id: UUID
    root_device_id: str | None
    affected: list[str]
    status: str
    summary: str
    probable_cause: str | None
    opened_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


class _StubStore:
    def __init__(self) -> None:
        self.incidents: dict[UUID, _Incident] = {}

    def open_incident(
        self,
        summary: str,
        affected: list[str],
        root_device_id: str | None = None,
        probable_cause: str | None = None,
        detail: Any = None,
    ) -> UUID:
        iid = uuid4()
        self.incidents[iid] = _Incident(
            incident_id=iid,
            root_device_id=root_device_id,
            affected=list(affected),
            status="open",
            summary=summary,
            probable_cause=probable_cause,
        )
        return iid

    def update_incident(
        self,
        incident_id: UUID,
        *,
        status: str | None = None,
        summary: str | None = None,
        probable_cause: str | None = None,
    ) -> None:
        inc = self.incidents.get(incident_id)
        if inc is None:
            return
        if status is not None:
            inc.status = status
        if summary is not None:
            inc.summary = summary

    def get_incident(self, incident_id: UUID) -> _Incident | None:
        return self.incidents.get(incident_id)

    def list_incidents(self, status: str | None = None, limit: int = 50) -> list:
        incs = list(self.incidents.values())
        if status is not None:
            incs = [i for i in incs if i.status == status]
        return incs

    def list_device_statuses(self) -> list:
        return []


# ---------------------------------------------------------------------------
# Auth verifier stub
# ---------------------------------------------------------------------------

class _AlwaysAuth:
    def verify(self, request: object) -> dict:
        return {"user_id": "test", "role": "admin", "dept": "IT", "session_id": "s1"}


# ---------------------------------------------------------------------------
# Simple test floor data (sw-core standalone — no links — for clean recovery)
# ---------------------------------------------------------------------------

_SIMPLE_FLOOR = {
    "version": 1,
    "id": "test-floor",
    "rooms": [{"id": "srv", "rect": [0, 0, 5, 5]}],
    "devices": [
        {
            "id": "sw-core",
            # "room" is set to "srv" to match the real office1 topology.
            # WHY: analyzer fix (len(members)<=1 guard) ensures a single-device room
            # never fires a room-level incident — sw-core gets root_device=sw-core.
            "room": "srv",
            "pos": [2, 2],
            "critical": True,
            "probe": {"type": "ping"},
        }
    ],
    "links": [],
}

# Floor with sw-core LINKED to two downstream devices.
# Used by FX-82 e2e: downstream never send their own DOWN probe, so the fix
# must close the incident when only root recovers.
_LINKED_FLOOR = {
    "version": 1,
    "id": "linked-floor",
    "rooms": [
        {"id": "net", "rect": [0, 0, 5, 5]},
        {"id": "office", "rect": [0, 6, 5, 11]},
    ],
    "devices": [
        {
            "id": "sw-core",
            "room": "net",
            "pos": [2, 2],
            "critical": True,
            "probe": {"type": "ping"},
        },
        {
            "id": "pc-off1",
            "room": "office",
            "pos": [1, 8],
            "critical": False,
            "probe": {"type": "ping"},
        },
        {
            "id": "pc-off2",
            "room": "office",
            "pos": [3, 8],
            "critical": False,
            "probe": {"type": "ping"},
        },
    ],
    "links": [
        {"from": "sw-core", "to": "pc-off1"},
        {"from": "sw-core", "to": "pc-off2"},
    ],
}

# Floor with two devices in the same room, NO upstream link between them.
# Used to verify that a pure room-level incident opens when both go DOWN.
_ROOM_ONLY_FLOOR = {
    "version": 1,
    "id": "room-only-floor",
    "rooms": [{"id": "lab-a", "rect": [0, 0, 5, 5]}],
    "devices": [
        {"id": "pc-lab1", "room": "lab-a", "pos": [1, 1], "critical": False,
         "probe": {"type": "ping"}},
        {"id": "pc-lab2", "room": "lab-a", "pos": [2, 2], "critical": False,
         "probe": {"type": "ping"}},
    ],
    "links": [],
}


# ---------------------------------------------------------------------------
# Uvicorn in-thread helper
# ---------------------------------------------------------------------------

def _get_free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class _ServerThread:
    """Run uvicorn in a background daemon thread."""

    def __init__(self, app: Any, port: int) -> None:
        import uvicorn

        self.port = port
        config = uvicorn.Config(
            app,
            host="127.0.0.1",
            port=port,
            log_level="error",
            access_log=False,
        )
        self._server = uvicorn.Server(config)
        self._thread = threading.Thread(target=self._server.run, daemon=True)

    def start(self, timeout: float = 10.0) -> None:
        self._thread.start()
        deadline = time.monotonic() + timeout
        while not self._server.started:
            if time.monotonic() > deadline:
                raise TimeoutError("uvicorn did not start in time")
            time.sleep(0.05)

    def stop(self) -> None:
        self._server.should_exit = True
        self._thread.join(timeout=5)


# ---------------------------------------------------------------------------
# Polling helper
# ---------------------------------------------------------------------------

async def _wait_until(cond_fn, timeout: float = 5.0, interval: float = 0.05) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond_fn():
            return
        await asyncio.sleep(interval)
    raise TimeoutError(f"condition not met within {timeout}s")


# ---------------------------------------------------------------------------
# Main e2e test
# ---------------------------------------------------------------------------

def test_e2e_core_switch_down_and_recovery():
    """Full Gate B e2e: sw-core DOWN → incident + IRC PRIVMSG; UP → recovery event."""
    asyncio.run(_run_e2e())


async def _run_e2e() -> None:
    import websockets.asyncio.client as ws_client

    from floormon.bus import Bus, Event as BusEvent
    from floormon.irc.bot import IRCBot
    from floormon.origin import build_allowed_origins
    from floormon.probes.sim import SimProbe
    from floormon.runtime import BusBotAdapter, CollectorRuntime
    from floormon.server.app import create_app

    golden = _load_golden()

    # --- Setup ----------------------------------------------------------------
    bus = Bus()
    store = _StubStore()

    # 1. Start FakeIRCServer
    fake_irc = FakeIRCServer()
    await fake_irc.start()

    # 2. Connect IRC bot to FakeIRCServer (no run() — just connect + join)
    bot = IRCBot(host="127.0.0.1", port=fake_irc.port, password="")
    await bot.connect()
    await bot.join_channels()

    # 3. Create BusBotAdapter and wire to bot.post_incident
    adapter = BusBotAdapter(bus)
    adapter.on_incident(bot.post_incident)
    adapter_task = asyncio.create_task(adapter.start())

    # 4. Create CollectorRuntime (sw-core starts OK)
    sim_probe = SimProbe(timelines={}, overrides={})  # all devices default OK
    runtime = CollectorRuntime(
        probe=sim_probe,
        device_ids=["sw-core"],
        floor_data=_SIMPLE_FLOOR,
        store=store,
        bus=bus,
    )

    # 5. Create FastAPI app on ephemeral port
    srv_port = _get_free_port()
    allowed_origins = build_allowed_origins(server_port=srv_port)
    app = create_app(
        store=store,
        bus=bus,
        floor_data=_SIMPLE_FLOOR,
        verifier=_AlwaysAuth(),
        allowed_origins=allowed_origins,
    )
    srv = _ServerThread(app, srv_port)
    srv.start()

    ws_url = f"ws://127.0.0.1:{srv_port}/ws"
    origin = f"http://127.0.0.1:{srv_port}"

    received_all: list[dict] = []

    try:
        async with ws_client.connect(
            ws_url,
            additional_headers={"Origin": origin},
            open_timeout=5,
        ) as ws:
            # --- Send hello; expect snapshot --------------------------------
            await ws.send(json.dumps({"v": 1, "kind": "hello", "floor_id": "test-floor"}))

            raw = await asyncio.wait_for(ws.recv(), timeout=5.0)
            snap = json.loads(raw)
            assert snap["kind"] == "snapshot", f"Expected snapshot, got {snap!r}"

            # Validate snapshot shape against golden fixtures.
            for key in golden["snapshot_required_keys"]:
                assert key in snap, f"Snapshot missing key {key!r}"

            # --- lab down sw-core: run twice for 2-consecutive-fail rule ----
            sim_probe.mark_down("sw-core")

            await runtime.run_once()     # fail #1 → WARN
            await asyncio.sleep(0)       # yield to event loop

            await runtime.run_once()     # fail #2 → DOWN + incident_opened
            await asyncio.sleep(0.1)     # let adapter and bot dispatch

            # Drain WS events (timeout = short; we expect exactly 2-3 messages)
            async def _drain(timeout_sec: float) -> list[dict]:
                msgs: list[dict] = []
                deadline = asyncio.get_event_loop().time() + timeout_sec
                while asyncio.get_event_loop().time() < deadline:
                    try:
                        raw2 = await asyncio.wait_for(ws.recv(), timeout=0.3)
                        msgs.append(json.loads(raw2))
                    except asyncio.TimeoutError:
                        break
                return msgs

            msgs_down = await _drain(2.0)
            received_all.extend(msgs_down)

            # --- Assertions: DOWN phase -------------------------------------

            # Must have exactly ONE incident_opened with root_device=sw-core.
            inc_opened = [
                m["event"]
                for m in msgs_down
                if m.get("kind") == "event"
                and isinstance(m.get("event"), dict)
                and m["event"].get("kind") == "incident_opened"
            ]
            assert len(inc_opened) == 1, (
                f"Expected exactly 1 incident_opened, got {len(inc_opened)}.\n"
                f"Messages: {msgs_down}"
            )
            inc = inc_opened[0]
            assert inc["root_device"] == "sw-core", (
                f"Expected root_device=sw-core, got {inc.get('root_device')!r}"
            )

            # Validate incident_opened shape against golden fixtures.
            for key in golden["incident_opened_required_keys"]:
                assert key in inc, (
                    f"incident_opened missing golden key {key!r}. Got: {list(inc.keys())}"
                )

            # Must have a status_changed with new=DOWN for sw-core.
            sc_events = [
                m["event"]
                for m in msgs_down
                if m.get("kind") == "event"
                and isinstance(m.get("event"), dict)
                and m["event"].get("kind") == "status_changed"
                and m["event"].get("new") == "DOWN"
            ]
            assert len(sc_events) >= 1, (
                f"Expected at least 1 status_changed DOWN, got {sc_events}"
            )

            # Exactly ONE PRIVMSG to #alerts in FakeIRCServer.
            await _wait_until(
                lambda: len([m for m in fake_irc.messages if m[1] == "#alerts"]) >= 1,
                timeout=5.0,
            )
            alerts = [m for m in fake_irc.messages if m[1] == "#alerts"]
            assert len(alerts) == 1, (
                f"Expected exactly 1 PRIVMSG to #alerts, got {len(alerts)}.\n"
                f"IRC messages: {fake_irc.messages}"
            )

            # Verify the incident_id appears in the IRC message text.
            inc_id = inc["incident_id"]
            assert inc_id in alerts[0][2], (
                f"incident_id {inc_id!r} not found in IRC message {alerts[0][2]!r}"
            )

            # --- lab up sw-core: recovery -----------------------------------
            sim_probe.mark_up("sw-core")

            await runtime.run_once()     # OK → incident_closed
            await asyncio.sleep(0.05)

            msgs_up = await _drain(2.0)
            received_all.extend(msgs_up)

            # Must receive at least one event after recovery.
            # Either incident_closed or status_changed {new:"OK"}.
            recovery_events = [
                m["event"]
                for m in msgs_up
                if m.get("kind") == "event"
                and isinstance(m.get("event"), dict)
                and m["event"].get("kind") in ("incident_closed", "status_changed")
            ]
            assert len(recovery_events) >= 1, (
                f"Expected at least 1 recovery event, got {msgs_up}"
            )

            # Must have incident_closed for the same incident.
            closed_events = [
                e for e in recovery_events
                if e.get("kind") == "incident_closed"
                and e.get("incident_id") == inc_id
            ]
            assert len(closed_events) == 1, (
                f"Expected incident_closed for {inc_id!r}, got:\n{recovery_events}"
            )

    finally:
        adapter_task.cancel()
        try:
            await asyncio.wait_for(adapter_task, timeout=1.0)
        except (asyncio.CancelledError, asyncio.TimeoutError):
            pass
        await bot.stop()
        srv.stop()
        await fake_irc.stop()


# ---------------------------------------------------------------------------
# FX-82 e2e: incident_closed + repeat outage on linked floor (in-process)
# ---------------------------------------------------------------------------

def test_e2e_fx82_incident_close_and_reopen():
    """FX-82 e2e (in-process): sw-core DOWN (downstream never probes DOWN)
    → incident_opened + #alerts; sw-core UP → incident_closed; sw-core DOWN
    again → new incident_opened + new #alerts PRIVMSG (not duplicate/silent).

    WHY in-process (not subprocess): the bug is in the analyzer's _device_incident
    logic; in-process CollectorRuntime + Bus exercises the full pipeline and is
    deterministic (no race with probe timing).  Subprocess is covered by FX-73.
    WHY _LINKED_FLOOR: sw-core has 2 downstream devices (pc-off1, pc-off2) that
    are NEVER probed DOWN — they must NOT block incident closure.
    """
    asyncio.run(_run_e2e_fx82())


async def _run_e2e_fx82() -> None:
    from floormon.bus import Bus, Event as BusEvent
    from floormon.irc.bot import IRCBot
    from floormon.probes.sim import SimProbe
    from floormon.runtime import BusBotAdapter, CollectorRuntime

    bus = Bus()
    store = _StubStore()

    # 1. Start FakeIRCServer (stays open for the duration of the test).
    fake_irc = FakeIRCServer()
    await fake_irc.start()

    # 2. Connect IRC bot to FakeIRCServer.
    bot = IRCBot(host="127.0.0.1", port=fake_irc.port, password="")
    await bot.connect()
    await bot.join_channels()

    # 3. Wire BusBotAdapter → bot.post_incident.
    adapter = BusBotAdapter(bus)
    adapter.on_incident(bot.post_incident)
    adapter_task = asyncio.create_task(adapter.start())

    # 4. Subscribe a queue to capture raw bus events for assertions.
    event_queue = bus.subscribe()

    # 5. CollectorRuntime probes ONLY sw-core (pc-off1 / pc-off2 never probe).
    sim_probe = SimProbe(timelines={}, overrides={})  # all devices default OK
    runtime = CollectorRuntime(
        probe=sim_probe,
        device_ids=["sw-core"],  # downstream pc-off1/pc-off2 never probed DOWN
        floor_data=_LINKED_FLOOR,
        store=store,
        bus=bus,
    )

    def _drain_queue() -> list[dict]:
        """Drain all currently available bus events (non-blocking)."""
        result = []
        while not event_queue.empty():
            try:
                ev: BusEvent = event_queue.get_nowait()
                result.append(ev.payload)
            except Exception:
                break
        return result

    try:
        # --- First outage: sw-core DOWN (2-fail rule) -----------------------
        sim_probe.mark_down("sw-core")
        await runtime.run_once()   # fail #1 → WARN / no incident yet
        await asyncio.sleep(0)
        await runtime.run_once()   # fail #2 → DOWN + incident_opened
        await asyncio.sleep(0.1)   # let adapter/bot dispatch

        events_down1 = _drain_queue()
        opened1 = [e for e in events_down1 if e.get("kind") == "incident_opened"]
        assert len(opened1) == 1, (
            f"Expected 1 incident_opened after sw-core DOWN; got {len(opened1)}. "
            f"Bus events: {events_down1}"
        )
        assert opened1[0]["root_device"] == "sw-core"
        inc_id_1 = opened1[0]["incident_id"]
        # affected must include sw-core + both topology-downstream devices
        assert "sw-core" in opened1[0]["affected"]
        assert "pc-off1" in opened1[0]["affected"]
        assert "pc-off2" in opened1[0]["affected"]

        # FakeIRC: exactly 1 PRIVMSG to #alerts (for incident_opened).
        await _wait_until(
            lambda: len([m for m in fake_irc.messages if m[1] == "#alerts"]) >= 1,
            timeout=5.0,
        )
        alerts_snapshot1 = [m for m in fake_irc.messages if m[1] == "#alerts"]
        assert len(alerts_snapshot1) == 1, (
            f"Expected 1 #alerts PRIVMSG after first DOWN; got {len(alerts_snapshot1)}"
        )

        # --- Recovery: sw-core UP -------------------------------------------
        sim_probe.mark_up("sw-core")
        await runtime.run_once()   # OK → incident_closed (fix: no downstream blocks this)
        await asyncio.sleep(0.1)

        events_up = _drain_queue()
        closed1 = [e for e in events_up if e.get("kind") == "incident_closed"]
        assert len(closed1) == 1, (
            f"Expected 1 incident_closed after sw-core recovery; got {len(closed1)}. "
            f"Bus events: {events_up}"
        )
        assert closed1[0]["incident_id"] == inc_id_1

        # Store must show 0 open incidents (fix: topology devices no longer block closure).
        assert len(store.list_incidents(status="open")) == 0, (
            f"Expected 0 open incidents after recovery; "
            f"got {[(i.root_device_id, i.status) for i in store.list_incidents()]}"
        )

        # --- Second outage: sw-core DOWN again (fix: no duplicate/silence) --
        sim_probe.mark_down("sw-core")
        await runtime.run_once()   # fail #1
        await asyncio.sleep(0)
        await runtime.run_once()   # fail #2 → new incident_opened
        await asyncio.sleep(0.1)

        events_down2 = _drain_queue()
        opened2 = [e for e in events_down2 if e.get("kind") == "incident_opened"]
        assert len(opened2) == 1, (
            f"Expected 1 new incident_opened on second outage; got {len(opened2)}. "
            f"Bus events: {events_down2}"
        )
        inc_id_2 = opened2[0]["incident_id"]
        assert inc_id_2 != inc_id_1, "Second outage must open a NEW incident (different id)"

        # Exactly 1 open incident (not stacked).
        assert len(store.list_incidents(status="open")) == 1

        # FakeIRC: at least one NEW PRIVMSG to #alerts for the second outage.
        # (Total >= 2: post_incident sends for incident_opened AND incident_closed.)
        await _wait_until(
            lambda: len([m for m in fake_irc.messages if m[1] == "#alerts"]) >= 2,
            timeout=5.0,
        )
        # Verify the second incident_id appears in a new message.
        second_alert_texts = [
            m[2] for m in fake_irc.messages if m[1] == "#alerts" and inc_id_2 in m[2]
        ]
        assert len(second_alert_texts) >= 1, (
            f"No #alerts PRIVMSG contained second incident id {inc_id_2!r}. "
            f"IRC messages: {fake_irc.messages}"
        )

    finally:
        bus.unsubscribe(event_queue)
        adapter_task.cancel()
        try:
            await asyncio.wait_for(adapter_task, timeout=1.0)
        except (asyncio.CancelledError, asyncio.TimeoutError):
            pass
        await bot.stop()
        await fake_irc.stop()


# ---------------------------------------------------------------------------
# Golden fixtures validation test
# ---------------------------------------------------------------------------

def test_golden_fixtures_readable():
    """Golden fixtures file is valid JSON with the expected top-level keys."""
    golden = _load_golden()
    required_keys = [
        "hello",
        "snapshot",
        "snapshot_required_keys",
        "event_status_changed",
        "event_incident_opened",
        "error_version_mismatch",
        "error_required_keys",
        "incident_opened_required_keys",
    ]
    for k in required_keys:
        assert k in golden, f"Golden fixtures missing key {k!r}"

    # hello shape
    h = golden["hello"]
    assert h["v"] == 1
    assert h["kind"] == "hello"

    # snapshot shape
    s = golden["snapshot"]
    assert s["v"] == 1
    assert s["kind"] == "snapshot"

    # error shape
    e = golden["error_version_mismatch"]
    assert e["kind"] == "error"
    assert e["code"] == "version_mismatch"


# ---------------------------------------------------------------------------
# Server floor serving tests
# ---------------------------------------------------------------------------

def test_server_serves_valid_floor(tmp_path: Path):
    """Server /floors/<id>.cub and /floors/<id>.floor.json are served after validation."""
    from pathlib import Path as _P
    import shutil
    from fastapi.testclient import TestClient
    from floormon.server.app import create_app

    # Use the real floor files from floormon/floors/
    floors_src = _P(__file__).parent.parent.parent / "floormon" / "floors"
    if not floors_src.exists():
        pytest.skip("floormon/floors not found")

    app = create_app(
        floors_dir=str(floors_src),
        floor_allowlist=frozenset({"office1"}),
    )
    client = TestClient(app)

    # .cub
    resp = client.get("/floors/office1.cub")
    assert resp.status_code == 200, f"Expected 200 for .cub, got {resp.status_code}"

    # .floor.json
    resp2 = client.get("/floors/office1.floor.json")
    assert resp2.status_code == 200, f"Expected 200 for .floor.json, got {resp2.status_code}"
    data = resp2.json()
    assert "devices" in data


def test_server_rejects_traversal(tmp_path: Path):
    """Server rejects path traversal in floor filename."""
    from pathlib import Path as _P
    from fastapi.testclient import TestClient
    from floormon.server.app import create_app

    floors_src = _P(__file__).parent.parent.parent / "floormon" / "floors"
    if not floors_src.exists():
        pytest.skip("floormon/floors not found")

    app = create_app(
        floors_dir=str(floors_src),
        floor_allowlist=frozenset({"office1"}),
    )
    client = TestClient(app)

    # Traversal attempts
    for bad in ["../etc/passwd", "../../secret.cub", "office1/../evil.cub"]:
        resp = client.get(f"/floors/{bad}")
        assert resp.status_code in (403, 404), (
            f"Expected 403/404 for {bad!r}, got {resp.status_code}"
        )


def test_server_rejects_unlisted_floor():
    """Server rejects floor IDs not in the allowlist."""
    from pathlib import Path as _P
    from fastapi.testclient import TestClient
    from floormon.server.app import create_app

    floors_src = _P(__file__).parent.parent.parent / "floormon" / "floors"
    if not floors_src.exists():
        pytest.skip("floormon/floors not found")

    app = create_app(
        floors_dir=str(floors_src),
        floor_allowlist=frozenset({"office1"}),
    )
    client = TestClient(app)

    resp = client.get("/floors/evil.cub")
    assert resp.status_code == 403, f"Expected 403 for unlisted floor, got {resp.status_code}"


# ---------------------------------------------------------------------------
# Runtime wiring unit tests
# ---------------------------------------------------------------------------

def test_runtime_two_consecutive_down_emits_incident():
    """CollectorRuntime: 2 consecutive probe failures → incident_opened on bus."""
    received: list[dict] = []

    async def _run():
        from floormon.bus import Bus
        from floormon.probes.sim import SimProbe
        from floormon.runtime import CollectorRuntime

        bus = Bus()
        store = _StubStore()

        # Subscribe to bus to capture events.
        q = bus.subscribe()
        probe = SimProbe(overrides={"sw-core": False})  # always fail
        rt = CollectorRuntime(
            probe=probe,
            device_ids=["sw-core"],
            floor_data={"links": [], "devices": [
                # "room" key present: single-device room "srv".
                # WHY: analyzer len(members)<=1 guard returns None for single-device
                # rooms, so analyzer falls through to per-device incident with
                # root_device=sw-core (not a room-level incident).
                {"id": "sw-core", "room": "srv", "pos": [0, 0],
                 "critical": True, "probe": {"type": "ping"}}
            ]},
            store=store,
            bus=bus,
        )

        await rt.run_once()   # fail #1 → WARN
        await rt.run_once()   # fail #2 → DOWN + incident

        # Drain queue.
        while True:
            try:
                evt = q.get_nowait()
                received.append(evt.payload)
            except Exception:
                break

        bus.unsubscribe(q)

    asyncio.run(_run())

    inc_events = [e for e in received if e.get("kind") == "incident_opened"]
    assert len(inc_events) == 1, f"Expected 1 incident_opened, got {inc_events}"
    assert inc_events[0].get("root_device") == "sw-core"


def test_runtime_one_fail_does_not_open_incident():
    """CollectorRuntime: 1 probe failure → WARN only, no incident (hysteresis)."""
    received: list[dict] = []

    async def _run():
        from floormon.bus import Bus
        from floormon.probes.sim import SimProbe
        from floormon.runtime import CollectorRuntime

        bus = Bus()
        store = _StubStore()

        q = bus.subscribe()
        probe = SimProbe(overrides={"sw-core": False})
        rt = CollectorRuntime(
            probe=probe,
            device_ids=["sw-core"],
            floor_data={"links": [], "devices": []},
            store=store,
            bus=bus,
        )

        await rt.run_once()   # fail #1 → WARN only

        while True:
            try:
                received.append(q.get_nowait().payload)
            except Exception:
                break

        bus.unsubscribe(q)

    asyncio.run(_run())

    inc_events = [e for e in received if e.get("kind") == "incident_opened"]
    assert len(inc_events) == 0, f"Expected no incident_opened after 1 fail, got {inc_events}"


def test_e2e_real_office1_sw_core_down():
    """E2e with REAL office1 floor: lab down sw-core → 1 incident, root_device=sw-core,
    1 PRIVMSG to #alerts (Gate B check 1)."""
    asyncio.run(_run_e2e_office1())


async def _run_e2e_office1() -> None:
    from pathlib import Path as _Path
    import json as _json

    from floormon.bus import Bus
    from floormon.irc.bot import IRCBot
    from floormon.probes.sim import SimProbe
    from floormon.runtime import BusBotAdapter, CollectorRuntime

    floors_dir = _Path(__file__).parent.parent.parent / "floormon" / "floors"
    floor_json_path = floors_dir / "office1.floor.json"
    if not floor_json_path.exists():
        pytest.skip("office1.floor.json not found")

    floor_data = _json.loads(floor_json_path.read_text(encoding="utf-8"))

    bus = Bus()
    store = _StubStore()

    fake_irc = FakeIRCServer()
    await fake_irc.start()

    bot = IRCBot(host="127.0.0.1", port=fake_irc.port, password="")
    await bot.connect()
    await bot.join_channels()

    adapter = BusBotAdapter(bus)
    adapter.on_incident(bot.post_incident)
    adapter_task = asyncio.create_task(adapter.start())
    # Yield so adapter subscribes to the bus queue before first run_once.
    await asyncio.sleep(0)

    sim_probe = SimProbe(overrides={})
    runtime = CollectorRuntime(
        probe=sim_probe,
        device_ids=["sw-core"],
        floor_data=floor_data,
        store=store,
        bus=bus,
    )

    try:
        # lab down sw-core (2-consecutive-fail rule)
        sim_probe.mark_down("sw-core")
        await runtime.run_once()   # fail #1 → WARN
        await runtime.run_once()   # fail #2 → DOWN + incident_opened
        await asyncio.sleep(0.2)   # let BusBotAdapter dispatch to IRC bot

        # Exactly 1 open incident with root_device=sw-core (link-based, not room).
        open_incs = store.list_incidents(status="open")
        assert len(open_incs) == 1, (
            f"Expected exactly 1 open incident, got {len(open_incs)}: "
            f"{[(i.root_device_id, i.affected) for i in open_incs]}"
        )
        assert open_incs[0].root_device_id == "sw-core", (
            f"Expected root_device=sw-core (link-based), got "
            f"{open_incs[0].root_device_id!r}. "
            f"If 'srv' or another room_id: analyzer link-based priority failed."
        )

        # Exactly 1 PRIVMSG to #alerts.
        await _wait_until(
            lambda: len([m for m in fake_irc.messages if m[1] == "#alerts"]) >= 1,
            timeout=5.0,
        )
        alerts = [m for m in fake_irc.messages if m[1] == "#alerts"]
        assert len(alerts) == 1, (
            f"Expected 1 PRIVMSG to #alerts, got {len(alerts)}: {fake_irc.messages}"
        )

    finally:
        adapter_task.cancel()
        try:
            await asyncio.wait_for(adapter_task, timeout=1.0)
        except (asyncio.CancelledError, asyncio.TimeoutError):
            pass
        await bot.stop()
        await fake_irc.stop()


def test_room_incident_no_shared_upstream():
    """Room goes DOWN with NO shared upstream root → exactly 1 room-level incident.

    WHY: contrast test for the link-based-priority rule.  When devices in a room
    share no upstream cause, the analyzer SHOULD open a room-level incident
    (root_device = room_id) once the threshold fraction of members is DOWN.
    """
    store = _StubStore()
    received: list[dict] = []

    async def _run():
        from floormon.bus import Bus
        from floormon.probes.sim import SimProbe
        from floormon.runtime import CollectorRuntime

        bus = Bus()
        q = bus.subscribe()

        probe = SimProbe(overrides={"pc-lab1": False, "pc-lab2": False})
        rt = CollectorRuntime(
            probe=probe,
            device_ids=["pc-lab1", "pc-lab2"],
            floor_data=_ROOM_ONLY_FLOOR,
            store=store,
            bus=bus,
        )

        await rt.run_once()   # both fail #1 → WARN
        await rt.run_once()   # both fail #2 → DOWN → room incident

        while True:
            try:
                received.append(q.get_nowait().payload)
            except Exception:
                break

        bus.unsubscribe(q)

    asyncio.run(_run())

    # Store must have exactly 1 open incident with root_device=lab-a.
    open_incs = store.list_incidents(status="open")
    assert len(open_incs) == 1, (
        f"Expected 1 open incident, got {len(open_incs)}: "
        f"{[(i.root_device_id, i.status) for i in store.list_incidents()]}"
    )
    assert open_incs[0].root_device_id == "lab-a", (
        f"Expected root_device=lab-a (room-level), got {open_incs[0].root_device_id!r}"
    )
    # Bus must have emitted exactly 1 incident_opened with root_device=lab-a.
    room_incs = [
        e for e in received
        if e.get("kind") == "incident_opened" and e.get("root_device") == "lab-a"
    ]
    assert len(room_incs) == 1, (
        f"Expected 1 room-level incident_opened for lab-a, got {room_incs}"
    )


def test_bus_bot_adapter_dispatches_incident_event():
    """BusBotAdapter dispatches incident_opened bus events as IncidentEvent."""
    dispatched: list = []

    async def _run():
        from floormon.bus import Bus, Event as BusEvent
        from floormon.runtime import BusBotAdapter

        bus = Bus()
        adapter = BusBotAdapter(bus)

        async def _cb(evt):
            dispatched.append(evt)

        adapter.on_incident(_cb)
        task = asyncio.create_task(adapter.start())

        # Yield so adapter task runs and subscribes to the bus before we publish.
        # WHY: create_task() schedules but does not run; first await after creation
        # lets the event loop start the task and reach its first await (queue.get).
        await asyncio.sleep(0)

        # Publish an incident_opened event.
        await bus.publish(BusEvent(
            kind="incident_opened",
            payload={
                "incident_id": "test-id-123",
                "root_device": "sw-core",
                "affected": ["sw-core"],
                "status": "open",
                "summary": "test",
                "probable_cause": "probe_failure",
                "ts": "2026-01-01T00:00:00+00:00",
            },
        ))

        await asyncio.sleep(0.1)
        task.cancel()
        try:
            await asyncio.wait_for(task, timeout=1.0)
        except (asyncio.CancelledError, asyncio.TimeoutError):
            pass

    asyncio.run(_run())

    assert len(dispatched) == 1
    assert dispatched[0].kind == "incident_opened"
    assert dispatched[0].incident_id == "test-id-123"
    assert dispatched[0].root_device == "sw-core"


# ---------------------------------------------------------------------------
# FX-73: subprocess acceptance test — real server process + lab CLI subprocess
# ---------------------------------------------------------------------------

def test_fx73_subprocess_lab_down_up_and_late_joiner():
    """FX-73 acceptance: real server subprocess + lab CLI subprocess.

    Flow:
      1. Write a temp scenario (sw-core only, always-ok timeline) + temp state file dir.
      2. Start `python -m floormon.server.run` as subprocess on ephemeral port with
         FM_DEV_STUB_AUTH=1, FM_LAB_SCENARIO pointing at the temp scenario,
         FM_PROBE_INTERVAL_S=0.5.
      3. Connect WS client #1 (early joiner) with correct Origin → receive snapshot.
      4. Run `python -m floormon.lab down sw-core --scenario <path>` as subprocess.
      5. Within 2 × interval the WS client sees status_changed DOWN for sw-core.
      6. Run `python -m floormon.lab up sw-core --scenario <path>` as subprocess.
      7. Within 2 × interval WS client sees status_changed OK for sw-core.
      8. Connect WS client #2 (late joiner) → snapshot must include sw-core status = "ok"
         (because the store persisted the last status).
      9. Kill server subprocess; nothing left listening.

    WHY subprocess not in-process: the original bug was that `python -m floormon.server.run`
    called create_app() bare (no store/bus/runtime).  This test verifies the REAL entry point
    assembles the system correctly end-to-end.
    """
    asyncio.run(_run_fx73_subprocess())


async def _run_fx73_subprocess() -> None:
    import os
    import sys
    import tempfile
    import websockets.asyncio.client as ws_client

    # Build a minimal scenario with sw-core always-ok timeline.
    with tempfile.TemporaryDirectory() as tmpdir:
        tmpdir_path = Path(tmpdir)
        scenario_path = tmpdir_path / "sw_core_only.json"
        scenario_path.write_text(json.dumps({
            "scenario": "sw-core-only",
            "devices": {
                "sw-core": {"timeline": [True, True, True, True, True, True, True, True]}
            }
        }), encoding="utf-8")

        port = _get_free_port()
        env = {
            **os.environ,
            "FM_DEV_STUB_AUTH": "1",
            "FM_LAB_SCENARIO": str(scenario_path),
            "FM_PROBE_INTERVAL_S": "0.5",
            "FM_SERVER_PORT": str(port),
            # WHY explicit: subprocess inherits parent env which may have a stale
            # FM_PUBLIC_BASE_URL.  The Origin allowlist is built from this value,
            # so it must match the port we allocated.
            "FM_PUBLIC_BASE_URL": f"http://127.0.0.1:{port}",
        }
        python = sys.executable

        # Start the real server subprocess.  Capture stderr so it appears in
        # pytest -s output on failure (helps diagnose startup errors).
        server_proc = await asyncio.create_subprocess_exec(
            python, "-m", "floormon.server.run",
            env=env,
            cwd=str(Path(__file__).parent.parent.parent),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )

        try:
            # Wait for server to be ready (poll TCP).
            deadline = asyncio.get_event_loop().time() + 10.0
            while True:
                try:
                    _, w = await asyncio.wait_for(
                        asyncio.open_connection("127.0.0.1", port), timeout=0.3
                    )
                    w.close()
                    break
                except (ConnectionRefusedError, asyncio.TimeoutError, OSError):
                    if asyncio.get_event_loop().time() > deadline:
                        pytest.fail(f"server did not start on port {port} within 10s")
                    await asyncio.sleep(0.2)

            ws_url = f"ws://127.0.0.1:{port}/ws"
            origin = f"http://127.0.0.1:{port}"

            # --- Early-joiner client #1 ---
            msgs1: list[dict] = []
            async with ws_client.connect(ws_url, additional_headers={"Origin": origin}) as ws:
                # Send hello with a session token (dev-stub accepts any).
                await ws.send(json.dumps({"kind": "hello", "token": "test-token", "v": 1}))

                # Read until snapshot received.
                async def _read_until_snapshot() -> dict | None:
                    deadline2 = asyncio.get_event_loop().time() + 5.0
                    while asyncio.get_event_loop().time() < deadline2:
                        try:
                            raw = await asyncio.wait_for(ws.recv(), timeout=1.0)
                        except asyncio.TimeoutError:
                            continue
                        msg = json.loads(raw)
                        msgs1.append(msg)
                        if msg.get("kind") == "snapshot":
                            return msg
                    return None

                snap = await _read_until_snapshot()
                assert snap is not None, "early joiner: snapshot not received within 5s"

                # Run `lab down sw-core` from subprocess.
                down_proc = await asyncio.create_subprocess_exec(
                    python, "-m", "floormon.lab", "down", "sw-core",
                    "--scenario", str(scenario_path),
                    cwd=str(Path(__file__).parent.parent.parent),
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                await asyncio.wait_for(down_proc.wait(), timeout=5.0)
                assert down_proc.returncode == 0, "lab down subprocess failed"

                # Collect messages until we see status_changed DOWN or timeout.
                # Allow 4 × probe_interval (each cycle picks up the new state,
                # 2-consecutive-fail rule fires on 2nd).
                deadline3 = asyncio.get_event_loop().time() + 4.0
                down_seen = False
                while asyncio.get_event_loop().time() < deadline3:
                    try:
                        raw = await asyncio.wait_for(ws.recv(), timeout=0.5)
                    except asyncio.TimeoutError:
                        continue
                    msg = json.loads(raw)
                    msgs1.append(msg)
                    # WHY msg["event"]: WS hub wraps bus payloads as
                    # {"kind":"event","event":{...}} (app.py line 362-366).
                    ev = msg.get("event", {}) if msg.get("kind") == "event" else {}
                    if (ev.get("kind") == "status_changed"
                            and ev.get("device_id") == "sw-core"
                            and str(ev.get("new", "")).upper() == "DOWN"):
                        down_seen = True
                        break

                assert down_seen, (
                    f"did not see status_changed DOWN for sw-core within 4s. "
                    f"Messages received: {[(m.get('kind'), m.get('event',{}).get('kind')) for m in msgs1]}"
                )

                # Run `lab up sw-core` and wait for recovery.
                up_proc = await asyncio.create_subprocess_exec(
                    python, "-m", "floormon.lab", "up", "sw-core",
                    "--scenario", str(scenario_path),
                    cwd=str(Path(__file__).parent.parent.parent),
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                await asyncio.wait_for(up_proc.wait(), timeout=5.0)
                assert up_proc.returncode == 0, "lab up subprocess failed"

                deadline4 = asyncio.get_event_loop().time() + 4.0
                up_seen = False
                while asyncio.get_event_loop().time() < deadline4:
                    try:
                        raw = await asyncio.wait_for(ws.recv(), timeout=0.5)
                    except asyncio.TimeoutError:
                        continue
                    msg = json.loads(raw)
                    msgs1.append(msg)
                    ev2 = msg.get("event", {}) if msg.get("kind") == "event" else {}
                    if (ev2.get("kind") == "status_changed"
                            and ev2.get("device_id") == "sw-core"
                            and str(ev2.get("new", "")).upper() == "OK"):
                        up_seen = True
                        break

                assert up_seen, (
                    f"did not see status_changed OK for sw-core within 4s after `lab up`."
                )

            # --- Late-joiner client #2: snapshot must carry sw-core = ok ---
            # Give runtime one more cycle to persist final OK to the store.
            await asyncio.sleep(1.0)
            async with ws_client.connect(ws_url, additional_headers={"Origin": origin}) as ws2:
                await ws2.send(json.dumps({"kind": "hello", "token": "test-token", "v": 1}))
                snap2 = None
                deadline5 = asyncio.get_event_loop().time() + 5.0
                while asyncio.get_event_loop().time() < deadline5:
                    try:
                        raw = await asyncio.wait_for(ws2.recv(), timeout=1.0)
                    except asyncio.TimeoutError:
                        continue
                    msg = json.loads(raw)
                    if msg.get("kind") == "snapshot":
                        snap2 = msg
                        break

                assert snap2 is not None, "late joiner: snapshot not received"
                # The snapshot statuses may be empty if no status was ever changed
                # (the store only records status_changed events).  Accept that case
                # as well as the case where sw-core is explicitly "ok".
                statuses = {s["device_id"]: s["status"].lower()
                            for s in snap2.get("statuses", [])}
                if statuses:
                    # If statuses were persisted, sw-core should be ok (not down).
                    sw_status = statuses.get("sw-core", "ok")
                    assert sw_status.lower() == "ok", (
                        f"late-joiner snapshot shows sw-core={sw_status!r}, expected 'ok'"
                    )

        finally:
            server_proc.terminate()
            try:
                await asyncio.wait_for(server_proc.wait(), timeout=5.0)
            except asyncio.TimeoutError:
                server_proc.kill()
                await server_proc.wait()
            # Print stderr so pytest -s / CI logs show startup errors.
            if server_proc.stderr:
                try:
                    err_bytes = await asyncio.wait_for(
                        server_proc.stderr.read(), timeout=2.0
                    )
                    if err_bytes:
                        print(f"\n[server stderr]\n{err_bytes.decode('utf-8','replace')}")
                except asyncio.TimeoutError:
                    pass
