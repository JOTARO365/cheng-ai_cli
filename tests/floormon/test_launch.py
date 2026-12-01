"""
tests/floormon/test_launch.py
-----------------------------
The start command and its small chat relay.

Run:
    .venv/Scripts/python.exe -m pytest tests/floormon/test_launch.py -q
"""
from __future__ import annotations

import asyncio
import socket
from pathlib import Path

import pytest

from floormon import launch
from floormon.irc.bot import IRCBot
from floormon.irc.local_server import LocalRelay

PASSWORD = "relay-test-word"


def run(coroutine):
    return asyncio.run(asyncio.wait_for(coroutine, 20))


# ── the environment ─────────────────────────────────────────────────────────

def _env(argv=(), base=None, scenario=Path("s.json")):
    return launch.build_env(launch.parse(list(argv)), "chat-word", 4567, scenario, base or {})


def test_leftover_test_switches_do_not_apply():
    env = _env(base={"FM_DEV_STUB_AUTH": "1", "FM_TUNNEL_TOKEN": "t", "FM_SERVER_HOST": "0.0.0.0",
                     "FM_AUTH": "demo", "FM_STORE": "memory", "fm_gw_host": "0.0.0.0",
                     "PATH": "p", "FM_PG_DB": "other", "FM_SECRETS_DIR": "d"})
    assert "FM_DEV_STUB_AUTH" not in env and "FM_TUNNEL_TOKEN" not in env
    assert "fm_gw_host" not in env
    assert (env["FM_SERVER_HOST"], env["FM_GW_HOST"], env["FM_IRC_HOST"]) == ("127.0.0.1",) * 3
    assert (env["FM_AUTH"], env["FM_STORE"]) == ("password", "postgres")
    assert env["PATH"] == "p" and env["FM_PG_DB"] == "other" and env["FM_SECRETS_DIR"] == "d"


def test_defaults_and_options():
    env = _env()
    assert (env["FM_SERVER_PORT"], env["FM_GW_PORT"], env["FM_IRC_PORT"]) == ("8785", "8766", "4567")
    assert env["FM_IRC_PASS"] == "chat-word" and "FM_FLOOR_AI" not in env
    assert env["FM_LAB_SCENARIO"] == "s.json" and "rpd1" in env["FM_MONITOR_FLOORS"]
    env = _env(["--floor-ai", "--port", "9000"], scenario=None)
    assert env["FM_FLOOR_AI"] == "codex" and env["FM_SERVER_PORT"] == "9000"
    assert "FM_LAB_SCENARIO" not in env and "FM_MONITOR_FLOORS" not in env


def test_a_busy_port_is_noticed():
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        port = taken.getsockname()[1]
        assert launch.port_busy(port)
        with pytest.raises(launch.LaunchError, match="already in use"):
            run(launch.run(launch.parse(["--port", str(port)])))
    assert not launch.port_busy(port)


def test_a_missing_password_file_is_explained(tmp_path):
    with pytest.raises(launch.LaunchError, match="password file"):
        launch.check_database({"FM_PG_PASS_FILE": str(tmp_path / "none")})


def test_an_unreachable_database_is_explained(tmp_path):
    secret = tmp_path / "pw"
    secret.write_text("x")
    with pytest.raises(launch.LaunchError, match="cannot connect"):
        launch.check_database({"FM_PG_PASS_FILE": str(secret), "FM_PG_PORT": "1"})


# ── the chat relay ──────────────────────────────────────────────────────────

class Client:
    def __init__(self, reader, writer):
        self.reader, self.writer = reader, writer

    @classmethod
    async def open(cls, relay, nick=None, password=PASSWORD):
        self = cls(*await asyncio.open_connection("127.0.0.1", relay.port))
        if password is not None:
            self.send(f"PASS {password}")
        if nick:
            self.send(f"NICK {nick}")
            self.send(f"USER {nick} 0 * :x")
        return self

    def send(self, line):
        self.writer.write((line + "\r\n").encode())

    async def line(self):
        return (await asyncio.wait_for(self.reader.readline(), 5)).decode().rstrip("\r\n")

    async def until(self, text):
        while True:
            got = await self.line()
            assert got, f"closed before {text!r}"
            if text in got:
                return got

    async def silent(self):
        try:
            got = await asyncio.wait_for(self.reader.readline(), 0.4)
        except asyncio.TimeoutError:
            return True
        raise AssertionError(f"unexpected {got!r}")


def with_relay(scenario):
    async def main():
        relay = LocalRelay(PASSWORD)
        await relay.start()
        try:
            await scenario(relay)
        finally:
            await relay.close()
    run(main())


@pytest.mark.parametrize("host", ["0.0.0.0", "192.168.1.2", "localhost", "::"])
def test_it_only_listens_on_this_machine(host):
    with pytest.raises(ValueError, match="this machine"):
        LocalRelay(PASSWORD, host)


@pytest.mark.parametrize("password", ["", "two words", "ไทย"])
def test_it_needs_a_usable_password(password):
    with pytest.raises(ValueError, match="password"):
        LocalRelay(password)


@pytest.mark.parametrize("password", [None, "wrong"])
def test_without_the_password_nothing_happens(password):
    async def scenario(relay):
        client = await Client.open(relay, "eve", password)
        assert " 464 " in await client.line()
        assert await client.line() == ""                      # closed

    with_relay(scenario)


def test_messages_reach_the_others_in_the_channel_only():
    async def scenario(relay):
        a, b, c = [await Client.open(relay, n) for n in ("ann", "bob", "cat")]
        for client in (a, b, c):
            await client.until(" 001 ")
        a.send("JOIN #it")
        await a.until("JOIN #it")
        b.send("JOIN #IT")
        await b.until("JOIN #IT")
        await a.until("bob!")
        a.send("PRIVMSG #it :สวัสดี :) ครับ")
        assert (await b.line()).endswith("PRIVMSG #it :สวัสดี :) ครับ")
        await c.silent()
        c.send("PRIVMSG #it :outsider")                       # not joined: dropped
        await a.silent()
        c.send("PRIVMSG bob :private")                        # no private messages
        await b.silent()
        b.send("PART #it")
        a.send("PRIVMSG #it :again")
        await b.silent()
        a.send("PING :x")
        assert "PONG" in await a.line()

    with_relay(scenario)


def test_a_nick_is_used_once_and_bad_ones_refused():
    async def scenario(relay):
        first = await Client.open(relay, "ann")
        await first.until(" 001 ")
        second = await Client.open(relay, "ANN")
        assert " 433 " in await second.line()
        second.send("NICK a,b")
        assert " 432 " in await second.line()
        second.send("NICK ann2")
        await second.until(" 001 ")
        first.send("QUIT")
        assert await first.line() == ""
        third = await Client.open(relay, "ann")
        await third.until(" 001 ")

    with_relay(scenario)


def test_an_endless_line_ends_the_connection():
    async def scenario(relay):
        client = await Client.open(relay, "ann")
        await client.until(" 001 ")
        client.writer.write(b"x" * 5000)
        assert await client.line() == ""

    with_relay(scenario)


def test_the_alert_bot_works_with_it():
    async def scenario(relay):
        watcher = await Client.open(relay, "ann")
        await watcher.until(" 001 ")
        watcher.send("JOIN #alerts")
        await watcher.until("JOIN #alerts")
        bot = IRCBot(host="127.0.0.1", port=relay.port, password=PASSWORD)
        task = asyncio.create_task(bot.run_forever())
        try:
            await watcher.until("JOIN #alerts")               # the bot arriving
        finally:
            await bot.stop()
            await task

    with_relay(scenario)
