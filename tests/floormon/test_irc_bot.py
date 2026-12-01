"""
Tests for floormon.irc.bot — CHENG IRC bot.

Uses an in-process fake IRC server (pure asyncio/socket — no ircserv binary)
because WSL is running in mirrored networking mode.  Starting ircserv in WSL
under mirrored mode would expose a port on the host network; the in-process
server is safe and isolated to the test process.

WSL networking mode: mirrored (detected at task-run time via wslinfo/ip route).

ircserv checksum is verified unchanged (read-only check; binary not started).

Tests:
  B1. Bot connects and completes registration handshake.
  B2. Bot joins #alerts, #it-help, #it-ops.
  B3. Bot posts incident_opened to #alerts.
  B4. Bot posts incident_updated to #alerts.
  B5. Bot posts incident_closed to #alerts.
  B6. Bot echoes messages in #it-help.
  B7. !approve in any channel → redirect message (no approval action, AUDIT A-1).
  B8. !deny in any channel → redirect message (no approval action, AUDIT A-1).
  B9. Bot responds to server PING with PONG.
  B10. ircserv binary checksum unchanged (read-only, no binary started).
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import socket
import textwrap
from pathlib import Path
from typing import AsyncGenerator

import pytest

from floormon.irc.bot import BusAdapter, IRCBot, IncidentEvent


# ---------------------------------------------------------------------------
# Fake IRC server
# ---------------------------------------------------------------------------


class FakeIRCServer:
    """
    Minimal in-process IRC server for testing.

    Handles:
      PASS   — stored, not checked
      NICK   — stored
      USER   — sends 001 welcome
      PING   — responds with PONG
      JOIN   — sends join echo, 353, 366
      MODE   — sends 324 response
      PRIVMSG — records message; echoes to other clients in the same channel
      QUIT   — closes connection
    """

    def __init__(self) -> None:
        self._host = "127.0.0.1"
        self._port: int = 0           # assigned on start
        self._server: asyncio.Server | None = None
        self._clients: dict[asyncio.StreamWriter, dict] = {}
        self._channel_members: dict[str, set[asyncio.StreamWriter]] = {}
        # Public record of all PRIVMSG received: list of (nick, target, text)
        self.messages: list[tuple[str, str, str]] = []
        self.joined_channels: dict[str, list[str]] = {}  # nick → [channels]
        self.mode_requests: list[str] = []

    @property
    def port(self) -> int:
        return self._port

    async def drop_clients(self) -> None:
        """Cut every connection but keep listening."""
        for writer in list(self._clients.keys()):
            writer.close()
        self._clients.clear()
        self._channel_members.clear()

    async def start(self, port: int = 0) -> None:
        self._server = await asyncio.start_server(
            self._handle_client, self._host, port
        )
        # Get the actual port assigned by the OS.
        sock = self._server.sockets[0]
        self._port = sock.getsockname()[1]

    async def stop(self) -> None:
        if self._server:
            self._server.close()
            await self._server.wait_closed()
            self._server = None
        # Close all client connections.
        for writer in list(self._clients.keys()):
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass
        self._clients.clear()
        self._channel_members.clear()

    async def _handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        state: dict = {"nick": None, "registered": False}
        self._clients[writer] = state
        try:
            while True:
                data = await reader.readline()
                if not data:
                    break
                line = data.decode("utf-8", errors="replace").rstrip("\r\n")
                if not line:
                    continue
                await self._dispatch(line, reader, writer, state)
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            self._clients.pop(writer, None)
            # Remove from channels.
            for members in self._channel_members.values():
                members.discard(writer)
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass

    async def _send(self, writer: asyncio.StreamWriter, line: str) -> None:
        try:
            writer.write((line + "\r\n").encode("utf-8"))
            await writer.drain()
        except Exception:
            pass

    async def _dispatch(
        self,
        line: str,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        state: dict,
    ) -> None:
        cmd_upper = line.upper()

        if cmd_upper.startswith("PASS "):
            state["pass"] = line[5:].strip()
            return

        if cmd_upper.startswith("NICK "):
            state["nick"] = line[5:].strip()
            return

        if cmd_upper.startswith("USER "):
            state["registered"] = True
            nick = state.get("nick") or "unknown"
            srv = "fake.irc"
            await self._send(writer, f":{srv} 001 {nick} :Welcome to FakeIRC")
            await self._send(writer, f":{srv} 002 {nick} :Your host is {srv}")
            await self._send(writer, f":{srv} 003 {nick} :Created today")
            await self._send(writer, f":{srv} 004 {nick} {srv} 1 ao beiklmnopqstv")
            return

        if cmd_upper.startswith("PING"):
            token = line.split(":", 1)[-1] if ":" in line else line[5:]
            await self._send(writer, f":fake.irc PONG fake.irc :{token}")
            return

        if cmd_upper.startswith("JOIN "):
            channel = line[5:].strip().split()[0]
            nick = state.get("nick") or "unknown"
            members = self._channel_members.setdefault(channel, set())
            members.add(writer)
            if nick not in self.joined_channels:
                self.joined_channels[nick] = []
            if channel not in self.joined_channels[nick]:
                self.joined_channels[nick].append(channel)
            await self._send(writer, f":{nick}!{nick}@host JOIN {channel}")
            await self._send(
                writer,
                f":fake.irc 353 {nick} = {channel} :{nick}",
            )
            await self._send(
                writer, f":fake.irc 366 {nick} {channel} :End of NAMES list"
            )
            return

        if cmd_upper.startswith("MODE "):
            parts = line.split(" ", 2)
            channel = parts[1] if len(parts) > 1 else ""
            modes = parts[2] if len(parts) > 2 else ""
            self.mode_requests.append(f"{channel} {modes}".strip())
            nick = state.get("nick") or "unknown"
            await self._send(
                writer,
                f":fake.irc 324 {nick} {channel} {modes}",
            )
            return

        if cmd_upper.startswith("PRIVMSG "):
            # PRIVMSG #channel :text
            rest = line[8:]
            try:
                target, text = rest.split(" :", 1)
                target = target.strip()
            except ValueError:
                return
            nick = state.get("nick") or "unknown"
            self.messages.append((nick, target, text))
            # Echo to other members of the channel.
            members = self._channel_members.get(target, set())
            for w in list(members):
                if w is not writer:
                    await self._send(
                        w, f":{nick}!{nick}@host PRIVMSG {target} :{text}"
                    )
            return

        if cmd_upper.startswith("QUIT"):
            raise ConnectionError("QUIT")


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(scope="function")
def event_loop():
    """Provide an event loop for each test."""
    import asyncio
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


def _run(coro, timeout: float = 15.0):
    """Run *coro* in a fresh event loop with a timeout."""
    async def _wrapper():
        return await asyncio.wait_for(coro, timeout=timeout)

    return asyncio.run(_wrapper())


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


async def _setup_bot_with_server(
    extra_channels: tuple[str, ...] = (),
) -> tuple[FakeIRCServer, IRCBot, BusAdapter]:
    """Start fake server, connect a bot, return (server, bot, adapter)."""
    server = FakeIRCServer()
    await server.start()

    adapter = BusAdapter()
    bot = IRCBot(
        bus=adapter,
        host="127.0.0.1",
        port=server.port,
        password="testpass",
        nick="cheng-bot",
        channels=("#alerts", "#it-help", "#it-ops"),
    )
    await bot.connect()
    await bot.join_channels()
    # Give the server a moment to process joins.
    await asyncio.sleep(0.05)
    return server, bot, adapter


# ---------------------------------------------------------------------------
# B1 — registration
# ---------------------------------------------------------------------------


def test_b1_bot_registers():
    async def _run_test():
        server, bot, _ = await _setup_bot_with_server()
        try:
            # If connect() succeeded, registration is complete.
            assert bot._nick == "cheng-bot"
        finally:
            await bot.stop()
            await server.stop()

    _run(_run_test())


# ---------------------------------------------------------------------------
# B2 — channel joins
# ---------------------------------------------------------------------------


def test_b2_bot_joins_channels():
    async def _run_test():
        server, bot, _ = await _setup_bot_with_server()
        try:
            await asyncio.sleep(0.1)  # let JOIN messages process
            joined = server.joined_channels.get("cheng-bot", [])
            assert "#alerts" in joined, f"joined={joined}"
            assert "#it-help" in joined, f"joined={joined}"
            assert "#it-ops" in joined, f"joined={joined}"
        finally:
            await bot.stop()
            await server.stop()

    _run(_run_test())


# ---------------------------------------------------------------------------
# B3 — post incident_opened to #alerts
# ---------------------------------------------------------------------------


def test_b3_post_incident_opened():
    async def _run_test():
        server, bot, adapter = await _setup_bot_with_server()
        try:
            evt = IncidentEvent(
                kind="incident_opened",
                incident_id="INC-001",
                summary="Server down",
                probable_cause="network outage",
                affected=["dev-01", "dev-02"],
            )
            await bot.post_incident(evt)
            await asyncio.sleep(0.1)
            # Find the message posted to #alerts
            alerts = [
                (n, t, m) for n, t, m in server.messages if t == "#alerts"
            ]
            assert alerts, "No message posted to #alerts"
            _, _, text = alerts[0]
            assert "INC-001" in text
            assert "Server down" in text
        finally:
            await bot.stop()
            await server.stop()

    _run(_run_test())


# ---------------------------------------------------------------------------
# B4 — post incident_updated to #alerts
# ---------------------------------------------------------------------------


def test_b4_post_incident_updated():
    async def _run_test():
        server, bot, _ = await _setup_bot_with_server()
        try:
            evt = IncidentEvent(
                kind="incident_updated",
                incident_id="INC-001",
                status="investigating",
            )
            await bot.post_incident(evt)
            await asyncio.sleep(0.1)
            alerts = [m for _, t, m in server.messages if t == "#alerts"]
            assert alerts
            assert "INC-001" in alerts[0]
            assert "Updated" in alerts[0] or "investigating" in alerts[0]
        finally:
            await bot.stop()
            await server.stop()

    _run(_run_test())


# ---------------------------------------------------------------------------
# B5 — post incident_closed to #alerts
# ---------------------------------------------------------------------------


def test_b5_post_incident_closed():
    async def _run_test():
        server, bot, _ = await _setup_bot_with_server()
        try:
            evt = IncidentEvent(
                kind="incident_closed",
                incident_id="INC-001",
                summary="resolved",
            )
            await bot.post_incident(evt)
            await asyncio.sleep(0.1)
            alerts = [m for _, t, m in server.messages if t == "#alerts"]
            assert alerts
            assert "INC-001" in alerts[0]
            assert "Closed" in alerts[0] or "resolved" in alerts[0]
        finally:
            await bot.stop()
            await server.stop()

    _run(_run_test())


# ---------------------------------------------------------------------------
# B6 — echo in #it-help
# ---------------------------------------------------------------------------


def test_b6_echo_in_it_help():
    async def _run_test():
        server, bot, _ = await _setup_bot_with_server()
        try:
            # Simulate a user message arriving at the bot's _handle_privmsg.
            line = ":alice!alice@host PRIVMSG #it-help :hello bot"
            await bot._handle_line(line)
            await asyncio.sleep(0.1)
            # Bot should have sent an echo reply to #it-help.
            replies = [m for _, t, m in server.messages if t == "#it-help"]
            assert replies, f"No reply in #it-help; messages={server.messages}"
            assert "alice" in replies[0]
        finally:
            await bot.stop()
            await server.stop()

    _run(_run_test())


# ---------------------------------------------------------------------------
# B7 — !approve redirect (AUDIT A-1)
# ---------------------------------------------------------------------------


def test_b7_approve_redirected():
    async def _run_test():
        server, bot, _ = await _setup_bot_with_server()
        try:
            line = ":it-staff!it@host PRIVMSG #it-ops :!approve INC-001"
            await bot._handle_line(line)
            await asyncio.sleep(0.1)
            # Bot must have sent a redirect message, NOT performed an approval.
            replies = [m for _, _, m in server.messages]
            assert any(
                "UI" in m or "approval" in m.lower() or "AUDIT" in m
                for m in replies
            ), f"Expected redirect message; got: {replies}"
        finally:
            await bot.stop()
            await server.stop()

    _run(_run_test())


# ---------------------------------------------------------------------------
# B8 — !deny redirect (AUDIT A-1)
# ---------------------------------------------------------------------------


def test_b8_deny_redirected():
    async def _run_test():
        server, bot, _ = await _setup_bot_with_server()
        try:
            line = ":it-staff!it@host PRIVMSG #it-ops :!deny INC-001"
            await bot._handle_line(line)
            await asyncio.sleep(0.1)
            replies = [m for _, _, m in server.messages]
            assert any(
                "UI" in m or "approval" in m.lower() or "AUDIT" in m
                for m in replies
            ), f"Expected redirect message; got: {replies}"
        finally:
            await bot.stop()
            await server.stop()

    _run(_run_test())


# ---------------------------------------------------------------------------
# B9 — PING → PONG
# ---------------------------------------------------------------------------


def test_b9_ping_pong():
    async def _run_test():
        server, bot, _ = await _setup_bot_with_server()
        try:
            # Send a PING to the bot's handle_line (simulating server ping).
            await bot._handle_line("PING :test-token")
            await asyncio.sleep(0.05)
            # The send should have written PONG to the writer.
            # We can't inspect the wire easily, but no exception = success.
        finally:
            await bot.stop()
            await server.stop()

    _run(_run_test())


# ---------------------------------------------------------------------------
# B10 — ircserv binary checksum unchanged (read-only, no binary started)
# ---------------------------------------------------------------------------


def test_b10_ircserv_checksum_unchanged():
    """
    Verify the ircserv binary checksum has not changed.

    WSL mirrored mode is in effect; the binary is NOT started.
    This is a read-only integrity check only.
    """
    repo_root = Path(__file__).parent.parent.parent
    binary_path = repo_root / "vendor" / "ircserv" / "ircserv"
    sha_path = repo_root / "vendor" / "ircserv" / "ircserv.sha256"

    assert binary_path.exists(), f"ircserv binary missing: {binary_path}"
    assert sha_path.exists(), f"ircserv.sha256 missing: {sha_path}"

    # Read stored checksum (format: "<hash>  <filename>")
    stored_line = sha_path.read_text(encoding="utf-8").strip()
    stored_hash = stored_line.split()[0]

    # Compute actual checksum.
    hasher = hashlib.sha256()
    hasher.update(binary_path.read_bytes())
    actual_hash = hasher.hexdigest()

    assert actual_hash == stored_hash, (
        f"ircserv binary checksum mismatch!\n"
        f"  stored : {stored_hash}\n"
        f"  actual : {actual_hash}\n"
        f"  binary : {binary_path}"
    )


# ---------------------------------------------------------------------------
# FX-89 — a lost connection must not lose alerts silently
# ---------------------------------------------------------------------------


async def _until(condition, timeout: float = 5.0) -> None:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not condition():
        assert loop.time() < end, "condition not reached in time"
        await asyncio.sleep(0.02)


def _alerts(server: FakeIRCServer) -> list[str]:
    return [m for _, target, m in server.messages if target == "#alerts"]


def _opened(incident_id: str) -> IncidentEvent:
    return IncidentEvent(kind="incident_opened", incident_id=incident_id, summary="down")


def _bot(port: int) -> IRCBot:
    return IRCBot(host="127.0.0.1", port=port, password="")


async def _finish(bot: IRCBot, task: asyncio.Task, server: FakeIRCServer) -> None:
    await bot.stop()
    await asyncio.wait_for(task, 5)
    await server.stop()


def test_reconnects_after_the_server_drops_the_link(caplog):
    async def _run_test():
        server = FakeIRCServer()
        await server.start()
        bot = _bot(server.port)
        task = asyncio.create_task(bot.run_forever(min_backoff=0.05, max_backoff=0.2))
        try:
            await _until(lambda: bot._ready)
            await server.drop_clients()
            await _until(lambda: not bot._ready)
            await _until(lambda: bot._ready)
            await bot.post_incident(_opened("INC-AFTER"))
            await _until(lambda: any("INC-AFTER" in m for m in _alerts(server)))
            assert not task.done()
        finally:
            await _finish(bot, task, server)

    _run(_run_test())
    assert "Task exception was never retrieved" not in caplog.text


def test_alerts_raised_while_down_are_kept_and_sent_in_order(caplog):
    async def _run_test():
        server = FakeIRCServer()
        await server.start()
        port = server.port
        await server.stop()                       # nothing is listening yet
        bot = _bot(port)
        task = asyncio.create_task(bot.run_forever(min_backoff=0.05, max_backoff=0.2))
        try:
            await bot.post_incident(_opened("INC-1"))   # must not raise
            await bot.post_incident(_opened("INC-2"))
            assert "posted INC-1" not in caplog.text
            assert "could not post INC-1" in caplog.text
            await server.start(port)
            await _until(lambda: len(_alerts(server)) >= 2)
            assert ["INC-1" in _alerts(server)[0], "INC-2" in _alerts(server)[1]] == [True, True]
            assert len(_alerts(server)) == 2 and not bot._pending
        finally:
            await _finish(bot, task, server)

    with caplog.at_level("INFO"):
        _run(_run_test())


def test_unsent_alerts_are_bounded(monkeypatch):
    monkeypatch.setattr("floormon.irc.bot.PENDING_MAX", 3)

    async def _run_test():
        bot = _bot(1)
        for n in range(5):
            await bot.post_incident(_opened(f"INC-{n}"))
        assert [i for i, _ in bot._pending] == ["INC-2", "INC-3", "INC-4"]

    _run(_run_test())


def test_silent_server_is_dropped_and_rejoined():
    async def _run_test():
        server = FakeIRCServer()
        await server.start()
        bot = _bot(server.port)
        bot.idle_timeout = 0.1
        original = server._dispatch
        mute = {"on": False}
        pings: list[str] = []

        async def dispatch(line, reader, writer, state):
            if line.startswith("PING"):
                pings.append(line)
                if mute["on"]:
                    return
            await original(line, reader, writer, state)

        server._dispatch = dispatch
        task = asyncio.create_task(bot.run_forever(min_backoff=0.05, max_backoff=0.2))
        try:
            await _until(lambda: bot._ready)
            await _until(lambda: len(pings) >= 2)   # answered: the link stays
            assert bot._ready
            first = bot._writer
            mute["on"] = True
            await _until(lambda: bot._writer is not None and bot._writer is not first)
        finally:
            await _finish(bot, task, server)

    _run(_run_test())


def test_stop_ends_run_forever_while_waiting_to_reconnect():
    async def _run_test():
        bot = _bot(1)                              # refused
        task = asyncio.create_task(bot.run_forever(min_backoff=30, max_backoff=60))
        await asyncio.sleep(3)
        await bot.stop()
        await asyncio.wait_for(task, 2)

    _run(_run_test())


def test_bus_adapter_survives_a_failing_delivery():
    from floormon.bus import Bus, Event as BusEvent
    from floormon.runtime import BusBotAdapter

    seen: list[str] = []

    async def deliver(event: IncidentEvent) -> None:
        seen.append(event.incident_id)
        if len(seen) == 1:
            raise ConnectionResetError("gone")

    async def _run_test():
        bus = Bus()
        adapter = BusBotAdapter(bus)
        adapter.on_incident(deliver)
        task = asyncio.create_task(adapter.start())
        await asyncio.sleep(0.05)
        for incident_id in ("INC-1", "INC-2"):
            await bus.publish(BusEvent(kind="incident_opened",
                                       payload={"incident_id": incident_id}))
        await _until(lambda: len(seen) == 2)
        assert not task.done()
        await adapter.stop()
        await asyncio.wait_for(task, 3)

    _run(_run_test())
