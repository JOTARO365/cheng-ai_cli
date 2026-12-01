"""
Live integration tests for floormon.irc.gateway — WS↔IRC gateway.

Each test starts an in-process FakeIRCServer (127.0.0.1 ephemeral port) and
mounts Gateway._handle_client on a real websockets asyncio server (also
127.0.0.1 ephemeral port).  Real websockets clients connect against it.
vendor/ircserv is never started.

FM_DEV_STUB_AUTH=1 is set only inside each test's async context, never
globally.

Coverage:
  L1.  No session cookie → closed 1008 (authentication required)
  L2.  Unknown/invalid cookie value → closed 1008
  L3.  Token field in hello frame is NOT used for auth (cookie-only); no
       cookie means rejected 1008 regardless of hello content
  L4.  Channel allowlist: HR dept_member write to #it-ops → forbidden error
  L5.  +m #alerts write refused for any web user (even IT staff)
  L6.  Thai message relayed intact across the 400-byte split (all chunks
       received by FakeIRC, concatenated == original)
  L7.  Rate limit: burst > max_per_second → rate_limited error returned
  L8.  1 WS session = 1 IRC connection (FakeIRC connection_count per WS)
  L9.  IRC connection closed when WebSocket closes
  G1.  Golden chat_send is accepted and reaches IRC
  G2.  A channel message from IRC comes out in the golden chat_msg shape
  G3.  Every error frame has the golden error shape
  G4.  Wrong or missing protocol version → error, then disconnect
  G5.  Newlines in chat text cannot add IRC commands
  G6.  Private messages to the session nick are not forwarded
  G7.  Server PINGs are answered after registration
  H1.  #alerts is readable by every signed-in user; #it-ops only by IT roles
  H2.  A lost or silent IRC link is reported and the WebSocket is closed
  H3.  An unreachable or stalling IRC server is reported, never a hang
  H4.  A second tab of the same session gets another nick
  H5.  Pages of the web server (not the gateway port) are the allowed origins
  H6.  main() starts only with the dev stub on a loopback host
  N1.  chat_ready lists the channels and write access of this user
  N2.  Accepted messages are echoed to the sender; names follow web senders only

Servers: 127.0.0.1 only; shut down after each test; no port left listening.
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import pytest
import websockets.exceptions
from websockets.asyncio.client import connect as _ws_connect
from websockets.asyncio.server import serve as _ws_serve

from floormon.irc.gateway import Gateway
from floormon.irc.session import DevStubVerifier, SessionUser

# ---------------------------------------------------------------------------
# Shared golden fixture (Gate B check 2)
# ---------------------------------------------------------------------------

_GOLDEN_PATH = (
    Path(__file__).parent.parent / "fixtures" / "golden" / "protocol_v1.json"
)


def _load_golden() -> dict:
    """Load tests/fixtures/golden/protocol_v1.json — shared with e2e and server suites."""
    return json.loads(_GOLDEN_PATH.read_text(encoding="utf-8"))

# ---------------------------------------------------------------------------
# Shared test data
# ---------------------------------------------------------------------------

_IT_STAFF = SessionUser("u-it-01", "it_staff", "it", "s-it-01")
_HR_MEMBER = SessionUser("u-hr-01", "dept_member", "hr", "s-hr-01")

_DEFAULT_USERS: dict[str, SessionUser] = {
    "valid-it-staff": _IT_STAFF,
    "valid-hr-member": _HR_MEMBER,
}

# 140 Thai characters × 3 bytes each = 420 UTF-8 bytes
# split_utf8 at 400 bytes → chunk 1: 133 chars (399 bytes), chunk 2: 7 chars
_THAI_MSG: str = "สวัสดีครับ" * 14   # 10 × 14 = 140 chars = 420 bytes


# ---------------------------------------------------------------------------
# FakeIRCServer
# ---------------------------------------------------------------------------


class FakeIRCServer:
    """
    Minimal in-process IRC server for testing.

    Binds 127.0.0.1 ephemeral port.  Accepts connections, responds to
    NICK/USER/JOIN/PRIVMSG/QUIT, records received PRIVMSG lines, and
    tracks connect / disconnect counts.
    """

    host: str = "127.0.0.1"

    def __init__(self) -> None:
        self.port: int = 0
        self._server: asyncio.Server | None = None
        self.connection_count: int = 0
        self.disconnection_count: int = 0
        self.messages: list[tuple[str, str, str]] = []  # (nick, channel, text)
        self.lines: list[str] = []                      # every line received
        self._writers: list[asyncio.StreamWriter] = []
        self.nicks: list[str] = []                      # registered nicks
        self.welcome = True                             # False: never register
        self.answer_ping = True

    async def start(self) -> None:
        self._server = await asyncio.start_server(
            self._handle, self.host, 0
        )
        self.port = self._server.sockets[0].getsockname()[1]

    async def push(self, line: str) -> None:
        """Send one server line to every connected client."""
        for writer in self._writers:
            if not writer.is_closing():
                writer.write(f"{line}\r\n".encode("utf-8"))
                await writer.drain()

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
        self._writers.append(writer)
        nick = "anonymous"
        registered = False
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
                self.lines.append(line)
                if line.startswith("NICK "):
                    nick = line[5:].strip()
                    if nick.lower() in (n.lower() for n in self.nicks):
                        writer.write(
                            f":irc.test 433 * {nick} :Nickname is already in use\r\n"
                            .encode("utf-8"))
                        await writer.drain()
                    elif registered:
                        self.nicks.append(nick)
                        writer.write(
                            f":irc.test 001 {nick} :Welcome to FakeIRC\r\n".encode("utf-8"))
                        await writer.drain()
                elif line.startswith("USER "):
                    registered = True
                    if nick.lower() in (n.lower() for n in self.nicks) or not self.welcome:
                        continue
                    self.nicks.append(nick)
                    writer.write(
                        f":irc.test 001 {nick} :Welcome to FakeIRC\r\n".encode("utf-8")
                    )
                    await writer.drain()
                elif line.startswith("JOIN "):
                    ch = line[5:].strip().split()[0]
                    writer.write(
                        f":{nick}!u@test JOIN {ch}\r\n".encode("utf-8")
                    )
                    await writer.drain()
                elif line.startswith("PRIVMSG "):
                    rest = line[8:]
                    sp = rest.split(" :", 1)
                    if len(sp) == 2:
                        channel = sp[0].strip()
                        text = sp[1]
                        self.messages.append((nick, channel, text))
                elif line.upper().startswith("PING ") and self.answer_ping:
                    tok = line[5:]
                    writer.write(
                        f":irc.test PONG :{tok}\r\n".encode("utf-8")
                    )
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
# Helpers
# ---------------------------------------------------------------------------


async def _wait_until(
    cond_fn,
    timeout: float = 5.0,
    interval: float = 0.05,
) -> None:
    """Poll until cond_fn() is truthy or raise TimeoutError."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond_fn():
            return
        await asyncio.sleep(interval)
    raise TimeoutError(f"condition not met within {timeout}s")


@asynccontextmanager
async def _test_session(
    users: dict[str, SessionUser] | None = None,
    max_msg: int = 5,
    **gateway_options,
):
    """
    Async context manager: start FakeIRCServer + WS gateway server.

    Yields (gw_port: int, fake_irc: FakeIRCServer).
    FM_DEV_STUB_AUTH=1 is set only for this context.
    Both servers are stopped on exit; nothing left listening.

    Origin check: after the WS server binds to an ephemeral port, we set
    gw._allowed_origins to the loopback origins for that port.  Tests that
    want a valid connection must send Origin: http://127.0.0.1:<gw_port>.
    """
    from floormon.origin import build_allowed_origins
    resolved = {**_DEFAULT_USERS, **(users or {})}
    with patch.dict(os.environ, {"FM_DEV_STUB_AUTH": "1"}):
        verifier = DevStubVerifier(resolved)
        fake_irc = FakeIRCServer()
        await fake_irc.start()
        gw = Gateway(
            session_verifier=verifier,
            irc_host="127.0.0.1",
            irc_port=fake_irc.port,
            max_msg_per_second=max_msg,
            **gateway_options,
        )
        async with _ws_serve(gw._handle_client, "127.0.0.1", 0) as ws_server:
            gw_port: int = ws_server.sockets[0].getsockname()[1]
            # Set allowed origins NOW that we know the ephemeral port.
            # Tests that send Origin: http://127.0.0.1:<gw_port> will pass.
            gw._allowed_origins = build_allowed_origins(server_port=gw_port)
            fake_irc.gateway = gw
            yield gw_port, fake_irc
        await fake_irc.stop()


def _url(port: int) -> str:
    return f"ws://127.0.0.1:{port}/"


# ---------------------------------------------------------------------------
# L1 — No session cookie → closed 1008
# ---------------------------------------------------------------------------


def test_l1_no_cookie_rejected():
    """No Cookie header → gateway closes with 1008."""
    async def _t():
        async with _test_session() as (gw_port, _):
            async with _ws_connect(
                _url(gw_port),
                additional_headers={},
                open_timeout=5,
            ) as ws:
                await asyncio.wait_for(ws.wait_closed(), timeout=5.0)
            assert ws.close_code == 1008, f"Expected 1008, got {ws.close_code}"

    asyncio.run(_t())


# ---------------------------------------------------------------------------
# L2 — Invalid cookie → closed 1008
# ---------------------------------------------------------------------------


def test_l2_invalid_cookie_rejected():
    """Unknown fm_session cookie value → gateway closes with 1008."""
    async def _t():
        async with _test_session() as (gw_port, _):
            async with _ws_connect(
                _url(gw_port),
                additional_headers={"Cookie": "fm_session=no-such-session"},
                open_timeout=5,
            ) as ws:
                await asyncio.wait_for(ws.wait_closed(), timeout=5.0)
            assert ws.close_code == 1008, f"Expected 1008, got {ws.close_code}"

    asyncio.run(_t())


# ---------------------------------------------------------------------------
# L3 — Token in hello frame is NOT used for auth (AF §5.5 / AUDIT A-2)
# ---------------------------------------------------------------------------


def test_l3_token_in_hello_ignored():
    """
    Sending a 'token' field in the hello WebSocket frame must not grant access.
    Identity is ONLY from the session cookie; no cookie → rejected 1008.
    """
    async def _t():
        async with _test_session() as (gw_port, _):
            async with _ws_connect(
                _url(gw_port),
                additional_headers={},   # No cookie
                open_timeout=5,
            ) as ws:
                # Try to authenticate via token in first frame (must be ignored)
                try:
                    await ws.send(
                        json.dumps({"v": 1, "kind": "hello", "token": "valid-it-staff"})
                    )
                except websockets.exceptions.ConnectionClosed:
                    pass  # server may have already closed
                await asyncio.wait_for(ws.wait_closed(), timeout=5.0)
            assert ws.close_code == 1008, f"Expected 1008, got {ws.close_code}"

    asyncio.run(_t())


# ---------------------------------------------------------------------------
# L4 — Channel allowlist: HR dept_member write to #it-ops → forbidden
# ---------------------------------------------------------------------------


def test_l4_dept_mismatch_forbidden():
    """HR dept_member trying to send to #it-ops receives forbidden error."""
    async def _t():
        async with _test_session() as (gw_port, fake_irc):
            async with _ws_connect(
                _url(gw_port),
                additional_headers={
                    "Cookie": "fm_session=valid-hr-member",
                    "Origin": f"http://127.0.0.1:{gw_port}",
                },
                open_timeout=5,
            ) as ws:
                # Wait for IRC connection to establish
                await _wait_until(lambda: fake_irc.connection_count >= 1)
                await asyncio.sleep(0.2)  # allow IRC handshake (001) to complete

                await ws.send(json.dumps({
                    "v": 1,
                    "kind": "chat_send",
                    "channel": "#it-ops",
                    "text": "Hello from HR",
                }))
                await _ready(ws)
                reply = await _recv_json(ws)

            assert reply.get("kind") == "error", (
                f"Expected an error frame, got: {reply}"
            )
            assert reply.get("code") == "forbidden", (
                f"Expected forbidden code, got: {reply}"
            )

    asyncio.run(_t())


# ---------------------------------------------------------------------------
# L5 — +m #alerts write refused for all web users (§5.8 / AUDIT A-2)
# ---------------------------------------------------------------------------


def test_l5_alerts_write_refused():
    """
    #alerts is +m (bot-only).  Even IT staff cannot write to it via gateway.
    """
    async def _t():
        async with _test_session() as (gw_port, fake_irc):
            async with _ws_connect(
                _url(gw_port),
                additional_headers={
                    "Cookie": "fm_session=valid-it-staff",
                    "Origin": f"http://127.0.0.1:{gw_port}",
                },
                open_timeout=5,
            ) as ws:
                await _wait_until(lambda: fake_irc.connection_count >= 1)
                await asyncio.sleep(0.2)

                await ws.send(json.dumps({
                    "v": 1,
                    "kind": "chat_send",
                    "channel": "#alerts",
                    "text": "trying to post to alerts",
                }))
                await _ready(ws)
                reply = await _recv_json(ws)

            assert reply.get("kind") == "error", (
                f"Expected an error frame, got: {reply}"
            )
            assert reply.get("code") == "forbidden", (
                f"Expected forbidden code, got: {reply}"
            )

    asyncio.run(_t())


# ---------------------------------------------------------------------------
# L6 — Thai message relayed intact across the 400-byte split
# ---------------------------------------------------------------------------


def test_l6_thai_message_intact():
    """
    A 420-byte Thai message is split into 2 PRIVMSG chunks by the gateway.
    FakeIRC receives both; concatenated they equal the original message.
    Each chunk is ≤ 400 UTF-8 bytes.
    """
    async def _t():
        async with _test_session() as (gw_port, fake_irc):
            async with _ws_connect(
                _url(gw_port),
                additional_headers={
                    "Cookie": "fm_session=valid-it-staff",
                    "Origin": f"http://127.0.0.1:{gw_port}",
                },
                open_timeout=5,
            ) as ws:
                await _wait_until(lambda: fake_irc.connection_count >= 1)
                await asyncio.sleep(0.2)

                await ws.send(json.dumps({
                    "v": 1,
                    "kind": "chat_send",
                    "channel": "#it-help",
                    "text": _THAI_MSG,
                }))

                # Wait for FakeIRC to receive at least 2 PRIVMSG chunks
                await _wait_until(
                    lambda: len(
                        [m for m in fake_irc.messages if m[1] == "#it-help"]
                    ) >= 2,
                    timeout=5.0,
                )

        # Verify: all #it-help messages concatenated == original
        it_help_texts = [text for (_, ch, text) in fake_irc.messages if ch == "#it-help"]
        assert len(it_help_texts) >= 2, (
            f"Expected ≥2 chunks, got {len(it_help_texts)}: {it_help_texts}"
        )
        assert "".join(it_help_texts) == _THAI_MSG, (
            "Thai message corrupted or characters lost in split"
        )
        for chunk in it_help_texts:
            byte_len = len(chunk.encode("utf-8"))
            assert byte_len <= 400, (
                f"Chunk exceeds 400 bytes: {byte_len} bytes"
            )

    asyncio.run(_t())


# ---------------------------------------------------------------------------
# L7 — Rate limit: burst > max_per_second → rate_limited error
# ---------------------------------------------------------------------------


def test_l7_rate_limit():
    """
    Sending more messages than max_per_second in quick succession triggers
    rate_limited errors.  First max_msg messages pass through; excess get errors.
    """
    async def _t():
        # max_msg=3: tokens start at 3; 4th message triggers rate_limited
        async with _test_session(max_msg=3) as (gw_port, fake_irc):
            async with _ws_connect(
                _url(gw_port),
                additional_headers={
                    "Cookie": "fm_session=valid-it-staff",
                    "Origin": f"http://127.0.0.1:{gw_port}",
                },
                open_timeout=5,
            ) as ws:
                await _wait_until(lambda: fake_irc.connection_count >= 1)
                await asyncio.sleep(0.2)

                # Send 7 messages without sleeping (tokens exhausted after 3)
                for i in range(7):
                    await ws.send(json.dumps({
                        "v": 1,
                        "kind": "chat_send",
                        "channel": "#it-help",
                        "text": f"msg{i}",
                    }))

                # Collect WS responses (only errors come back; allowed msgs are silent)
                rate_limited_errors: list[dict] = []
                while True:
                    try:
                        raw = await asyncio.wait_for(ws.recv(), timeout=1.0)
                        parsed = json.loads(raw)
                        if parsed.get("code") == "rate_limited":
                            rate_limited_errors.append(parsed)
                    except (asyncio.TimeoutError, websockets.exceptions.ConnectionClosed):
                        break

        assert len(rate_limited_errors) >= 1, (
            f"Expected ≥1 rate_limited error; got {rate_limited_errors}"
        )

    asyncio.run(_t())


# ---------------------------------------------------------------------------
# L8 — 1 WebSocket session = 1 IRC connection
# ---------------------------------------------------------------------------


def test_l8_one_ws_one_irc():
    """
    Two concurrent WebSocket connections each create exactly one IRC
    connection.  FakeIRC connection_count == number of WS sessions.
    """
    async def _t():
        async with _test_session() as (gw_port, fake_irc):
            async with _ws_connect(
                _url(gw_port),
                additional_headers={
                    "Cookie": "fm_session=valid-it-staff",
                    "Origin": f"http://127.0.0.1:{gw_port}",
                },
                open_timeout=5,
            ) as ws1:
                async with _ws_connect(
                    _url(gw_port),
                    additional_headers={
                        "Cookie": "fm_session=valid-hr-member",
                        "Origin": f"http://127.0.0.1:{gw_port}",
                    },
                    open_timeout=5,
                ) as ws2:
                    await _wait_until(
                        lambda: fake_irc.connection_count >= 2, timeout=5.0
                    )
                    # Keep both connections alive briefly to confirm count
                    await asyncio.sleep(0.1)
                    assert fake_irc.connection_count == 2, (
                        f"Expected 2 IRC connections, got {fake_irc.connection_count}"
                    )

    asyncio.run(_t())


# ---------------------------------------------------------------------------
# L9 — IRC connection closed when WebSocket closes
# ---------------------------------------------------------------------------


def test_l9_irc_closes_on_ws_close():
    """
    When the WebSocket closes, the gateway closes the matching IRC connection.
    FakeIRC disconnection_count increments exactly once.
    """
    async def _t():
        async with _test_session() as (gw_port, fake_irc):
            async with _ws_connect(
                _url(gw_port),
                additional_headers={
                    "Cookie": "fm_session=valid-it-staff",
                    "Origin": f"http://127.0.0.1:{gw_port}",
                },
                open_timeout=5,
            ) as ws:
                await _wait_until(lambda: fake_irc.connection_count >= 1, timeout=5.0)
                pre_disc = fake_irc.disconnection_count
                # WS context exits here → gateway closes IRC

            await _wait_until(
                lambda: fake_irc.disconnection_count > pre_disc,
                timeout=5.0,
            )

        assert fake_irc.disconnection_count == pre_disc + 1, (
            f"Expected {pre_disc + 1} disconnections, "
            f"got {fake_irc.disconnection_count}"
        )

    asyncio.run(_t())


# ---------------------------------------------------------------------------
# Golden protocol v1 frames through the real gateway (Gate B check 2, FX-76)
# ---------------------------------------------------------------------------


def _assert_same_shape(golden, actual, where: str = "frame") -> None:
    """Same keys and same JSON types as the golden sample, recursively."""
    assert type(actual) is type(golden), f"{where}: {actual!r} is not like {golden!r}"
    if isinstance(golden, dict) and golden:
        assert set(actual) == set(golden), f"{where}: keys {set(actual)} != {set(golden)}"
        for key, value in golden.items():
            _assert_same_shape(value, actual[key], f"{where}.{key}")


@asynccontextmanager
async def _joined_client(cookie: str = "valid-it-staff"):
    """A signed-in WebSocket client whose IRC session has joined its channels."""
    async with _test_session() as (gw_port, fake_irc):
        async with _ws_connect(
            _url(gw_port),
            additional_headers={
                "Cookie": f"fm_session={cookie}",
                "Origin": f"http://127.0.0.1:{gw_port}",
            },
            open_timeout=5,
        ) as ws:
            await _ready(ws)
            await _wait_until(lambda: "JOIN #it-help" in fake_irc.lines)
            yield ws, fake_irc


async def _recv_json(ws) -> dict:
    return json.loads(await asyncio.wait_for(ws.recv(), timeout=5.0))


async def _ready(ws) -> dict:
    frame = await _recv_json(ws)
    assert frame["kind"] == "chat_ready", frame
    return frame


def test_g1_golden_chat_send_reaches_irc():
    golden = _load_golden()["chat_send"]

    async def _t():
        async with _joined_client() as (ws, fake_irc):
            await ws.send(json.dumps(golden))
            await _wait_until(lambda: fake_irc.messages)
            assert fake_irc.messages[0][1:] == (golden["channel"], golden["text"])

    asyncio.run(_t())


def test_g2_irc_message_becomes_golden_chat_msg():
    golden = _load_golden()["chat_msg"]

    async def _t():
        async with _joined_client() as (ws, fake_irc):
            await fake_irc.push(":somchai!u@test PRIVMSG #it-help :เน็ตล่ม : ชั้น 2")
            frame = await _recv_json(ws)
        _assert_same_shape(golden, frame)
        assert (frame["v"], frame["kind"]) == (golden["v"], golden["kind"])
        assert (frame["channel"], frame["nick"], frame["text"]) == (
            "#it-help", "somchai", "เน็ตล่ม : ชั้น 2")
        assert datetime.fromisoformat(frame["ts"]).utcoffset() is not None

    asyncio.run(_t())


@pytest.mark.parametrize("raw, code", [
    ("not json", "bad_message"),
    ("[1]", "bad_message"),
    ('{"v":1,"kind":"chat_send","channel":["#it-help"],"text":"x"}', "bad_message"),
    ('{"v":1,"kind":"chat_send","channel":"#it-help","text":7}', "bad_message"),
    ('{"v":1,"kind":"chat_send","channel":"#it-help","text":"  "}', "bad_message"),
    ('{"v":1,"kind":"chat_send","channel":"#alerts","text":"x"}', "forbidden"),
    ('{"v":1,"kind":"chat_send","channel":"#it-help","text":"\\n !APPROVE 1"}',
     "approval_on_ui"),
])
def test_g3_error_frames_have_golden_shape(raw, code):
    golden = _load_golden()["error_forbidden"]

    async def _t():
        async with _joined_client() as (ws, fake_irc):
            await ws.send(raw)
            frame = await _recv_json(ws)
            _assert_same_shape(golden, frame)
            assert (frame["v"], frame["kind"], frame["code"]) == (1, "error", code)
            # The session survives the error and the bad frame reached nobody.
            await ws.send(json.dumps(_load_golden()["chat_send"]))
            await _wait_until(lambda: fake_irc.messages)
            assert len(fake_irc.messages) == 1

    asyncio.run(_t())


def test_g3b_rate_limited_frame_has_golden_shape():
    golden = _load_golden()

    async def _t():
        async with _joined_client() as (ws, _):
            for _i in range(8):
                await ws.send(json.dumps(golden["chat_send"]))
            frame = await _recv_json(ws)
            while frame["kind"] == "chat_msg":       # echoes of the accepted ones
                frame = await _recv_json(ws)
        _assert_same_shape(golden["error_forbidden"], frame)
        assert frame["code"] == "rate_limited"

    asyncio.run(_t())


@pytest.mark.parametrize("version", [{"v": 999}, {}])
def test_g4_version_mismatch_disconnects(version):
    golden = _load_golden()

    async def _t():
        async with _joined_client() as (ws, fake_irc):
            await ws.send(json.dumps({**version, "kind": "chat_send",
                                      "channel": "#it-help", "text": "x"}))
            frame = await _recv_json(ws)
            await asyncio.wait_for(ws.wait_closed(), timeout=5.0)
        _assert_same_shape(golden["error_version_mismatch"], frame)
        assert frame["code"] == golden["error_version_mismatch"]["code"]
        assert fake_irc.messages == []

    asyncio.run(_t())


@pytest.mark.parametrize("breaker", ["\r\n", "\n", "\r", "\0"])
def test_g5_chat_text_cannot_inject_irc_commands(breaker):
    async def _t():
        async with _joined_client("valid-hr-member") as (ws, fake_irc):
            await ws.send(json.dumps({
                "v": 1, "kind": "chat_send", "channel": "#it-help",
                "text": f"hi{breaker}PRIVMSG #it-ops :injected",
            }))
            await _wait_until(lambda: fake_irc.messages)
            await asyncio.sleep(0.3)
        assert [m[1] for m in fake_irc.messages] == ["#it-help"]
        assert not any(line.startswith("PRIVMSG #it-ops") for line in fake_irc.lines)
        assert not any(c in line for line in fake_irc.lines for c in "\r\0")

    asyncio.run(_t())


def test_g6_private_message_not_forwarded():
    async def _t():
        async with _joined_client() as (ws, fake_irc):
            await fake_irc.push(":stranger!u@test PRIVMSG w-s-it-01 :psst")
            await fake_irc.push(":stranger!u@test PRIVMSG #other :psst")
            await fake_irc.push(":somchai!u@test PRIVMSG #it-help :visible")
            assert (await _recv_json(ws))["text"] == "visible"

    asyncio.run(_t())


def test_g7_ping_answered_after_registration():
    async def _t():
        async with _joined_client() as (_, fake_irc):
            await fake_irc.push("PING :irc.test")
            await _wait_until(lambda: "PONG :irc.test" in fake_irc.lines)

    asyncio.run(_t())


# ---------------------------------------------------------------------------
# Gateway gaps closed before the chat panel (H1..H6)
# ---------------------------------------------------------------------------


def _headers(port: int, cookie: str = "valid-it-staff") -> dict:
    return {"Cookie": f"fm_session={cookie}", "Origin": f"http://127.0.0.1:{port}"}


@pytest.mark.parametrize("cookie, joined", [
    ("valid-hr-member", {"#alerts", "#it-help"}),
    ("valid-it-staff", {"#alerts", "#it-help", "#it-ops"}),
])
def test_h1_read_access(cookie, joined):
    async def _t():
        async with _joined_client(cookie) as (ws, fake_irc):
            await _wait_until(lambda: {l[5:] for l in fake_irc.lines
                                       if l.startswith("JOIN ")} == joined)
            await fake_irc.push(":x!u@test PRIVMSG #it-ops :team only")
            await fake_irc.push(":cheng-bot!u@test PRIVMSG #alerts :sw-core down")
            frame = await _recv_json(ws)
            if "#it-ops" in joined:
                assert frame["channel"] == "#it-ops"
                frame = await _recv_json(ws)
        assert (frame["channel"], frame["text"]) == ("#alerts", "sw-core down")

    asyncio.run(_t())


async def _expect_dropped(ws) -> None:
    frame = await _recv_json(ws)
    _assert_same_shape(_load_golden()["error_forbidden"], frame)
    assert frame["code"] == "irc_unavailable"
    await asyncio.wait_for(ws.wait_closed(), timeout=5.0)
    assert ws.close_code == 1011


def test_h2_lost_irc_link_closes_the_socket():
    async def _t():
        async with _joined_client() as (ws, fake_irc):
            for writer in fake_irc._writers:
                writer.close()
            await _expect_dropped(ws)

    asyncio.run(_t())


def test_h2b_silent_irc_link_is_probed_then_dropped():
    async def _t():
        async with _test_session(idle_timeout=0.3) as (gw_port, fake_irc):
            async with _ws_connect(_url(gw_port),
                                   additional_headers=_headers(gw_port)) as ws:
                # FakeIRC answers PING with PONG, so stop it answering.
                await _ready(ws)
                await _wait_until(lambda: "JOIN #it-help" in fake_irc.lines)
                fake_irc.answer_ping = False
                await _expect_dropped(ws)
        assert "PING :fm-keepalive" in fake_irc.lines

    asyncio.run(_t())


def test_h2c_answered_probe_keeps_the_link():
    async def _t():
        async with _test_session(idle_timeout=0.2) as (gw_port, fake_irc):
            async with _ws_connect(_url(gw_port),
                                   additional_headers=_headers(gw_port)) as ws:
                await _ready(ws)
                await _wait_until(
                    lambda: fake_irc.lines.count("PING :fm-keepalive") >= 3)
                await fake_irc.push(":a!u@test PRIVMSG #it-help :still here")
                assert (await _recv_json(ws))["text"] == "still here"

    asyncio.run(_t())


def test_h3_stalled_registration_times_out():
    async def _t():
        async with _test_session(connect_timeout=0.5) as (gw_port, fake_irc):
            fake_irc.welcome = False
            async with _ws_connect(_url(gw_port),
                                   additional_headers=_headers(gw_port)) as ws:
                await _expect_dropped(ws)
            await _wait_until(lambda: fake_irc.disconnection_count == 1)

    asyncio.run(_t())


def test_h3b_unreachable_irc_is_reported():
    async def _t():
        async with _test_session() as (gw_port, fake_irc):
            await fake_irc.stop()
            async with _ws_connect(_url(gw_port),
                                   additional_headers=_headers(gw_port)) as ws:
                await _expect_dropped(ws)

    asyncio.run(_t())


def test_h4_second_tab_gets_another_nick():
    async def _t():
        async with _test_session() as (gw_port, fake_irc):
            async with _ws_connect(_url(gw_port),
                                   additional_headers=_headers(gw_port)) as ws1:
                await _wait_until(lambda: len(fake_irc.nicks) == 1)
                async with _ws_connect(_url(gw_port),
                                       additional_headers=_headers(gw_port)) as ws2:
                    await _wait_until(lambda: len(fake_irc.nicks) == 2)
                    await _ready(ws1)
                    await _ready(ws2)
                    await fake_irc.push(":a!u@test PRIVMSG #it-help :both")
                    assert (await _recv_json(ws1))["text"] == "both"
                    assert (await _recv_json(ws2))["text"] == "both"
        first, second = fake_irc.nicks
        assert first == "w-s-it-01" and second != first
        assert second.startswith("w-") and len(second) <= 10

    asyncio.run(_t())


def test_h5_default_origins_are_the_web_server(monkeypatch):
    from floormon.irc.gateway import default_origins

    for name in ("FM_SERVER_PORT", "FM_PUBLIC_BASE_URL", "FM_ALLOWED_ORIGINS"):
        monkeypatch.delenv(name, raising=False)
    assert default_origins() == {"http://127.0.0.1:8765", "http://localhost:8765"}
    monkeypatch.setenv("FM_SERVER_PORT", "9000")
    monkeypatch.setenv("FM_PUBLIC_BASE_URL", "https://it.example.com/app")
    assert default_origins() == {"http://127.0.0.1:9000", "http://localhost:9000",
                                 "https://it.example.com"}


@pytest.mark.parametrize("origin, accepted", [
    ("http://127.0.0.1:8765", True),
    ("http://localhost:8765", True),
    ("http://127.0.0.1:8766", False),
    ("http://evil.example", False),
])
def test_h5b_gateway_without_explicit_origins(origin, accepted, monkeypatch):
    for name in ("FM_SERVER_PORT", "FM_PUBLIC_BASE_URL", "FM_ALLOWED_ORIGINS"):
        monkeypatch.delenv(name, raising=False)

    async def _t():
        async with _test_session() as (gw_port, fake_irc):
            gw_headers = {"Cookie": "fm_session=valid-it-staff", "Origin": origin}
            fake_irc.gateway._allowed_origins = None
            async with _ws_connect(_url(gw_port), additional_headers=gw_headers) as ws:
                if accepted:
                    await _wait_until(lambda: fake_irc.connection_count == 1)
                else:
                    await asyncio.wait_for(ws.wait_closed(), timeout=5.0)
                    assert ws.close_code == 1008

    asyncio.run(_t())


@pytest.mark.parametrize("env, host, reason", [
    ({}, "127.0.0.1", "FM_AUTH=password"),   # neither real nor stub login chosen
    ({"FM_DEV_STUB_AUTH": "1"}, "0.0.0.0", "non-loopback"),
])
def test_h6_main_refuses_unsafe_start(env, host, reason, monkeypatch):
    from floormon.irc import gateway as gateway_module

    monkeypatch.delenv("FM_AUTH", raising=False)
    monkeypatch.delenv("FM_DEV_STUB_AUTH", raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(gateway_module, "GW_HOST", host)
    with pytest.raises(SystemExit, match=reason):
        gateway_module.main()


@pytest.mark.parametrize("headers, ok", [
    ({"host": "127.0.0.1:8766"}, True),
    ({"host": "localhost:8766"}, True),
    ({"host": "chat.example.com"}, False),
    ({"host": "127.0.0.1:8766", "x-forwarded-for": "203.0.113.9"}, False),
    ({"host": "127.0.0.1:8766", "cf-connecting-ip": "203.0.113.9"}, False),
])
def test_h6b_dev_login_only_for_direct_local(headers, ok):
    from types import SimpleNamespace
    from floormon.irc.gateway import _LocalDevVerifier

    user = _LocalDevVerifier().verify(SimpleNamespace(headers=headers))
    assert (user is not None) is ok
    if ok:
        assert user.role == "it_admin"


# ---------------------------------------------------------------------------
# Names, send confirmation and channel list for the chat panel (N1, N2)
# ---------------------------------------------------------------------------

_NAMED = {
    "named-it": SessionUser("u-a", "it_staff", "it", "s-a", "สมชาย ใจดี"),
    "named-hr": SessionUser("u-b", "dept_member", "hr", "s-b", "  นภา\r\n" + "x" * 80),
}


@pytest.mark.parametrize("cookie, expected", [
    ("valid-hr-member", [("#alerts", False), ("#it-help", True)]),
    ("valid-it-staff", [("#alerts", False), ("#it-help", True), ("#it-ops", True)]),
])
def test_n1_chat_ready_lists_channels(cookie, expected):
    golden = _load_golden()["chat_ready"]

    async def _t():
        async with _test_session() as (gw_port, _):
            async with _ws_connect(_url(gw_port),
                                   additional_headers=_headers(gw_port, cookie)) as ws:
                frame = await _ready(ws)
        _assert_same_shape(golden, frame)
        _assert_same_shape(golden["channels"][0], frame["channels"][0])
        assert [(c["name"], c["write"]) for c in frame["channels"]] == expected
        assert frame["nick"].startswith("w-") and frame["name"] == ""

    asyncio.run(_t())


def test_n2_echo_and_names():
    golden = _load_golden()

    async def _t():
        async with _test_session(users=_NAMED) as (gw_port, fake_irc):
            async with _ws_connect(_url(gw_port),
                                   additional_headers=_headers(gw_port, "named-it")) as it, \
                    _ws_connect(_url(gw_port),
                                additional_headers=_headers(gw_port, "named-hr")) as hr:
                it_ready, hr_ready = await _ready(it), await _ready(hr)
                assert it_ready["name"] == "สมชาย ใจดี"
                assert "\n" not in hr_ready["name"] and len(hr_ready["name"]) <= 60
                assert hr_ready["name"].startswith("นภา")

                # Echo to the sender, in the golden shape.
                await it.send(json.dumps(golden["chat_send"]))
                echo = await _recv_json(it)
                _assert_same_shape(golden["chat_msg"], echo)
                assert (echo["nick"], echo["name"]) == (it_ready["nick"], "สมชาย ใจดี")

                # The same message relayed by the IRC server carries the name.
                await fake_irc.push(
                    f":{it_ready['nick'].upper()}!u@t PRIVMSG #it-help :hello")
                relayed = await _recv_json(hr)
                assert relayed["name"] == "สมชาย ใจดี"

                # Anyone else (native IRC client, bot) gets no name.
                await fake_irc.push(":somchai!u@t PRIVMSG #it-help :native")
                assert (await _recv_json(hr))["name"] == ""

                # A refused message is not echoed.
                await hr.send(json.dumps({**golden["chat_send"], "channel": "#alerts"}))
                assert (await _recv_json(hr))["kind"] == "error"
            # After disconnect the nick no longer carries anyone's name.
            async with _ws_connect(_url(gw_port),
                                   additional_headers=_headers(gw_port, "named-hr")) as hr:
                await _ready(hr)
                await _wait_until(
                    lambda: fake_irc.disconnection_count >= 2)
                await fake_irc.push(f":{it_ready['nick']}!u@t PRIVMSG #it-help :reused")
                assert (await _recv_json(hr))["name"] == ""

    asyncio.run(_t())
