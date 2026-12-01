"""A small chat relay for one machine, so team chat works without a separate IRC server.

It speaks just what the bot and the web gateway use (PASS, NICK, USER, PING,
JOIN, PART, PRIVMSG, QUIT), keeps nothing, and listens on this machine only: it
refuses to bind anywhere else.  A password is required, so another program on the
machine cannot read or post without it.  For a network of several machines run a
real IRC server instead.
"""
from __future__ import annotations

import asyncio
import hmac
import logging
import re

log = logging.getLogger(__name__)

LOOPBACK = ("127.0.0.1", "::1")
LINE_MAX = 1024                 # bytes in one line, longer ones end the connection
CLIENTS_MAX = 100
CHANNELS_MAX = 20               # per client
SEND_BUFFER_MAX = 256 * 1024    # a reader this far behind is dropped

_NICK = re.compile(r"[^\s,:!@*?#&]{1,30}")
_CHANNEL = re.compile(r"#[^\s,:\x07]{1,48}")


class LocalRelay:
    def __init__(self, password: str, host: str = "127.0.0.1", port: int = 0) -> None:
        if host not in LOOPBACK:
            raise ValueError("the chat relay listens on this machine only")
        if not password or not password.isascii() or any(c.isspace() for c in password):
            raise ValueError("the chat relay needs a password without spaces")
        self._password = password
        self._host = host
        self._wanted_port = port
        self._server: asyncio.AbstractServer | None = None
        self._nicks: dict[asyncio.StreamWriter, str] = {}
        self._channels: dict[str, set[asyncio.StreamWriter]] = {}
        self._clients: set[asyncio.StreamWriter] = set()

    @property
    def port(self) -> int:
        assert self._server is not None, "not started"
        return self._server.sockets[0].getsockname()[1]

    async def start(self) -> None:
        self._server = await asyncio.start_server(
            self._serve, self._host, self._wanted_port, limit=LINE_MAX)

    async def close(self) -> None:
        if self._server is None:
            return
        self._server.close()
        for writer in list(self._clients):
            writer.close()
        await self._server.wait_closed()
        self._server = None

    # ── one connection ──────────────────────────────────────────────────────

    def _send(self, writer: asyncio.StreamWriter, line: str) -> None:
        if writer.is_closing():
            return
        if writer.transport.get_write_buffer_size() > SEND_BUFFER_MAX:
            writer.close()
            return
        writer.write((line + "\r\n").encode("utf-8", "replace"))

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if len(self._clients) >= CLIENTS_MAX:
            writer.close()
            return
        self._clients.add(writer)
        passed = user_seen = welcomed = False
        try:
            while data := await reader.readline():
                line = data.decode("utf-8", "replace").rstrip("\r\n")
                command, _, rest = line.partition(" ")
                command = command.upper()
                if command == "QUIT":
                    break
                if command == "PASS":
                    passed = hmac.compare_digest(rest.lstrip(":").encode(), self._password.encode())
                    if not passed:
                        self._send(writer, ":relay 464 * :Password incorrect")
                        break
                    continue
                if not passed:
                    self._send(writer, ":relay 464 * :Password required")
                    break
                if command == "NICK":
                    self._nick(writer, rest.lstrip(":"))
                elif command == "USER":
                    user_seen = True
                elif command == "PING":
                    self._send(writer, f":relay PONG relay {rest}")
                elif welcomed:
                    self._chat(writer, command, rest)
                if not welcomed and user_seen and writer in self._nicks:
                    welcomed = True
                    self._send(writer, f":relay 001 {self._nicks[writer]} :Welcome")
        except (ConnectionError, asyncio.LimitOverrunError, ValueError):
            pass                                   # a dropped or over-long connection
        finally:
            self._forget(writer)

    def _nick(self, writer: asyncio.StreamWriter, nick: str) -> None:
        if not _NICK.fullmatch(nick):
            self._send(writer, ":relay 432 * :Erroneous nickname")
        elif any(n.lower() == nick.lower() for w, n in self._nicks.items() if w is not writer):
            self._send(writer, f":relay 433 * {nick} :Nickname is already in use")
        else:
            self._nicks[writer] = nick

    def _chat(self, writer: asyncio.StreamWriter, command: str, rest: str) -> None:
        nick = self._nicks[writer]
        source = f":{nick}!user@local"
        if command == "JOIN":
            channel = rest.split(" ")[0].lstrip(":")
            joined = sum(writer in members for members in self._channels.values())
            if not _CHANNEL.fullmatch(channel) or joined >= CHANNELS_MAX:
                self._send(writer, f":relay 403 {nick} {channel[:50]} :No such channel")
                return
            members = self._channels.setdefault(channel.lower(), set())
            members.add(writer)
            for member in members:
                self._send(member, f"{source} JOIN {channel}")
        elif command == "PART":
            channel = rest.split(" ")[0]
            self._channels.get(channel.lower(), set()).discard(writer)
        elif command in ("PRIVMSG", "NOTICE"):
            target, separator, text = rest.partition(" :")
            members = self._channels.get(target.lower(), set())
            if separator and writer in members:    # only to channels one has joined
                for member in members - {writer}:
                    self._send(member, f"{source} {command} {target} :{text}")

    def _forget(self, writer: asyncio.StreamWriter) -> None:
        self._nicks.pop(writer, None)
        self._clients.discard(writer)
        for members in self._channels.values():
            members.discard(writer)
        writer.close()
