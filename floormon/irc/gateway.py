"""
CHENG WS↔IRC Gateway.

Bridges WebSocket clients (browser) to the IRC server.

Security model (§5.9, D13, AUDIT A-2, A-21):
  - Every WebSocket connection must carry a valid session cookie verified by
    SessionVerifier (the real one is T-42; until then use the dev stub).
  - Token in the hello message is NOT accepted (§5.5 / AUDIT A-2).
  - One WebSocket connection = one IRC connection; nick = w-<session_id[:8]>,
    or a random one when the server says that nick is taken (second tab).
  - Only channels in CHANNEL_ALLOWLIST that the user may read are joined and
    forwarded (see _can_read); write access is stricter (see _can_write).
  - Rate limit: MAX_MSG_PER_SECOND messages per WebSocket connection.
  - !approve / !deny in messages are dropped (UI-only, AUDIT A-1).
  - One chat message is always one IRC command: CR, LF and NUL become spaces,
    so chat text cannot add IRC commands.

Frames (WebSocket protocol v1, AF §5.5; shapes in
tests/fixtures/golden/protocol_v1.json).  Every frame carries v and kind:
  C→S  chat_send{channel, text}      other kinds are ignored
  S→C  chat_ready{nick, name, channels[{name, write}]}   once, after joining
       chat_msg{channel, nick, name, text, ts}   name = signed-in user's name
                                     when the sender uses this gateway, else "";
                                     an accepted chat_send is echoed back to
                                     its sender (IRC itself does not echo)
       error{code, msg}              codes: bad_message, version_mismatch (then
                                     disconnect), approval_on_ui, forbidden,
                                     rate_limited, irc_unavailable (then
                                     disconnect with 1011)

Run (needs an IRC server and the 'websockets' package):
  FM_DEV_STUB_AUTH=1 python -m floormon.irc.gateway
  Until the real session verifier (T-42) exists the gateway starts only with
  the dev stub, on a loopback host, for requests made on this machine.

Environment variables:
  FM_GW_HOST          bind host (default 127.0.0.1)
  FM_GW_PORT          bind port (default 8766)
  FM_IRC_HOST         IRC server host (default 127.0.0.1)
  FM_IRC_PORT         IRC server port (default 6667)
  FM_IRC_PASS         IRC server password (default "")
  FM_IRC_PASS_FILE    file holding the password (preferred over FM_IRC_PASS)
  FM_SERVER_PORT      port of the web server whose pages may connect (default 8765)
  FM_PUBLIC_BASE_URL  public origin of the web server, also allowed
  FM_ALLOWED_ORIGINS  more allowed origins, comma separated
  FM_DEV_USER_NAME    display name of the dev stub user
  FM_GW_RATE_LIMIT    max messages per second per session (default 5)
  FM_DEV_STUB_AUTH    set to 1 to enable DevStubVerifier (never in production)
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import secrets
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit

from floormon.irc.session import SessionUser, SessionVerifier
from floormon.irc.split import split_utf8
from floormon.origin import build_allowed_origins, check_ws_origin, extract_origin
from floormon.server.auth import dev_stub_enabled
from floormon.server.locality import is_direct_local

__all__ = ["Gateway", "CHANNEL_ALLOWLIST", "default_origins", "main"]

logger = logging.getLogger(__name__)

# --- Configuration -----------------------------------------------------------

GW_HOST: str = os.getenv("FM_GW_HOST", "127.0.0.1")
GW_PORT: int = int(os.getenv("FM_GW_PORT", "8766"))  # WHY 8766 not 8765: server default is 8765 — same port would prevent both running together
IRC_HOST: str = os.getenv("FM_IRC_HOST", "127.0.0.1")
IRC_PORT: int = int(os.getenv("FM_IRC_PORT", "6667"))
IRC_PASS: str = os.getenv("FM_IRC_PASS", "")
MAX_MSG_PER_SECOND: int = int(os.getenv("FM_GW_RATE_LIMIT", "5"))
MAX_LINE_BYTES: int = 400
PROTOCOL_VERSION: int = 1
LOOPBACK_HOSTS: tuple[str, ...] = ("127.0.0.1", "::1", "localhost")

CONNECT_TIMEOUT_SEC: float = 30.0   # TCP open + registration
SEND_TIMEOUT_SEC: float = 10.0      # one line to the IRC server
IDLE_TIMEOUT_SEC: float = 180.0     # silence before we PING; twice this = dead link
NICK_ATTEMPTS: int = 5
MAX_NAME_CHARS: int = 60
DEV_USER_NAME: str = "ผู้ดูแลระบบ (เดโม)"

# CR and LF end an IRC command and NUL is not allowed inside one.
_LINE_BREAKERS = str.maketrans({"\r": " ", "\n": " ", "\0": " "})


def _frame(kind: str, **fields: Any) -> str:
    """One server→client WebSocket frame."""
    return json.dumps({"v": PROTOCOL_VERSION, "kind": kind, **fields})


def _error(code: str, msg: str) -> str:
    return _frame("error", code=code, msg=msg)


def _chat_msg(channel: str, nick: str, name: str, text: str) -> str:
    return _frame("chat_msg", channel=channel, nick=nick, name=name, text=text,
                  ts=datetime.now(timezone.utc).isoformat())


def _display_name(user: SessionUser) -> str:
    return user.name.translate(_LINE_BREAKERS).strip()[:MAX_NAME_CHARS]

# --- Channel allowlist -------------------------------------------------------

#: Defines which roles may send PRIVMSG to each channel.
#: "*" means any authenticated user.  Missing channels are not forwarded.
CHANNEL_ALLOWLIST: dict[str, set[str]] = {
    "#alerts":  {"bot"},                              # bot-only (+m); users cannot write
    "#it-help": {"*"},                                # all authenticated users
    "#it-ops":  {"owner", "it_admin", "it_staff"},    # IT team only
}

#: Roles considered "IT" (may send to #it-ops, receive +o in future).
IT_ROLES: frozenset[str] = frozenset({"owner", "it_admin", "it_staff"})

def default_origins() -> frozenset[str]:
    """Origins of the web pages that may open a chat socket.

    The pages come from the web server, not from the gateway, so its port and
    public URL are what the browser sends (AF §5.5).
    """
    return build_allowed_origins(
        server_port=int(os.getenv("FM_SERVER_PORT", "8765")),
        public_base_url=os.getenv("FM_PUBLIC_BASE_URL") or None,
    )


# --- Rate limiter ------------------------------------------------------------


@dataclass
class _RateLimiter:
    """Token-bucket rate limiter per WebSocket connection."""
    max_per_second: int = MAX_MSG_PER_SECOND
    _tokens: float = field(init=False)
    _last_check: float = field(init=False)

    def __post_init__(self) -> None:
        self._tokens = float(self.max_per_second)
        self._last_check = time.monotonic()

    def allow(self) -> bool:
        """Return True if a message may be sent; consume one token."""
        now = time.monotonic()
        elapsed = now - self._last_check
        self._last_check = now
        self._tokens = min(
            float(self.max_per_second),
            self._tokens + elapsed * self.max_per_second,
        )
        if self._tokens >= 1.0:
            self._tokens -= 1.0
            return True
        return False


# --- Department/channel access -----------------------------------------------


def _can_write(user: SessionUser, channel: str) -> bool:
    """
    Return True if *user* is allowed to write to *channel*.

    Rules (§5.9, AUDIT A-2):
    - Channel must be in CHANNEL_ALLOWLIST.
    - Allowed set "*" means any authenticated user.
    - Otherwise user.role must be in the allowed set.
    - "bot" entries are reserved for the internal bot nick; web users never get it.
    """
    allowed = CHANNEL_ALLOWLIST.get(channel)
    if allowed is None:
        return False          # channel not in allowlist → not forwarded
    if "*" in allowed:
        return True           # open to all authenticated users
    if "bot" in allowed and "bot" not in IT_ROLES:
        return False          # bot-only channel; web users cannot write
    return user.role in allowed


def _dept_allowed(user: SessionUser, channel: str) -> bool:
    """
    Return True if the user's department is allowed to write to *channel*.

    At Gate B this may be extended to check dept-specific channels.
    Currently: IT-role users are allowed everywhere they can write; non-IT
    users are limited to #it-help (write) and can join #alerts read-only.

    Per D20 "IRC is for IT only" — non-IT users access IRC through the
    gateway for read and limited write in #it-help only.
    """
    # Covers role-level gating already done in _can_write.
    # Additional dept check: dept_member / guest cannot write to #it-ops.
    if channel == "#it-ops" and user.role not in IT_ROLES:
        return False
    return True


def _can_read(user: SessionUser, channel: str,
              allowlist: dict[str, set[str]]) -> bool:
    """
    Return True if *user* may see *channel*.

    A bot-only channel (#alerts) is read-only for everyone signed in (AF §5.8);
    every other channel is visible to the roles that may write to it.
    """
    allowed = allowlist.get(channel)
    if allowed is None:
        return False
    return "*" in allowed or "bot" in allowed or user.role in allowed


# --- Per-session IRC connection -----------------------------------------------


class _IRCSession:
    """
    Manages one IRC connection for one WebSocket session.

    Nick = w-<session_id[:8]>; replaced by a random one if the server refuses
    it (the same session in a second tab).
    """

    def __init__(
        self,
        session_user: SessionUser,
        host: str,
        port: int,
        password: str,
        channels: list[str],
    ) -> None:
        self._user = session_user
        self._host = host
        self._port = port
        self._password = password
        self._channels = channels
        nick_suffix = session_user.session_id[:8]
        self._nick = f"w-{nick_suffix}"
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._lock = asyncio.Lock()

    @property
    def nick(self) -> str:
        return self._nick

    async def connect(self) -> None:
        self._reader, self._writer = await asyncio.open_connection(
            self._host, self._port
        )
        if self._password:
            await self._send_raw(f"PASS {self._password}")
        await self._send_raw(f"NICK {self._nick}")
        await self._send_raw(
            f"USER {self._nick} 0 * :{self._user.role}@{self._user.dept or 'none'}"
        )
        # Wait for welcome (001).
        await self._wait_welcome()
        for ch in self._channels:
            await self._send_raw(f"JOIN {ch}")

    async def _wait_welcome(self) -> None:
        assert self._reader is not None
        attempts = 1
        while True:
            line = await self._readline()
            if line is None:
                raise ConnectionError("IRC closed before welcome")
            if line.startswith("PING"):
                await self.pong(line)
                continue
            parts = line.split(" ", 2)
            numeric = parts[1] if line.startswith(":") and len(parts) > 1 else ""
            if numeric == "001":
                return
            if numeric in ("432", "433"):       # nick refused or already in use
                if attempts >= NICK_ATTEMPTS:
                    raise ConnectionError("IRC refused every nick")
                attempts += 1
                self._nick = f"w-{secrets.token_hex(4)}"
                await self._send_raw(f"NICK {self._nick}")
            elif numeric in ("464", "465"):     # bad password / banned
                raise ConnectionError(f"IRC refused the connection ({numeric})")

    async def _readline(self) -> str | None:
        assert self._reader is not None
        try:
            data = await self._reader.readline()
        except (ConnectionError, asyncio.IncompleteReadError):
            return None
        if not data:
            return None
        return data.decode("utf-8", errors="replace").rstrip("\r\n")

    async def _send_raw(self, line: str) -> None:
        if self._writer is None:
            return
        line = line.translate(_LINE_BREAKERS)
        async with self._lock:
            writer = self._writer
            if writer is None or writer.is_closing():
                raise ConnectionError("IRC: not connected")
            writer.write((line + "\r\n").encode("utf-8"))
            await asyncio.wait_for(writer.drain(), SEND_TIMEOUT_SEC)

    async def ping(self) -> None:
        """Ask the server for a sign of life."""
        await self._send_raw("PING :fm-keepalive")

    async def pong(self, ping_line: str) -> None:
        """Answer a server PING line."""
        await self._send_raw(f"PONG :{ping_line.split(':', 1)[-1]}")

    async def send_privmsg(self, channel: str, text: str) -> None:
        for chunk in split_utf8(text, MAX_LINE_BYTES):
            await self._send_raw(f"PRIVMSG {channel} :{chunk}")

    async def read_line(self) -> str | None:
        return await self._readline()

    async def disconnect(self) -> None:
        writer = self._writer
        if writer is None:
            return
        try:
            await self._send_raw("QUIT :session closed")
        except Exception:       # a dead link cannot be told goodbye
            pass
        self._writer = None
        writer.close()
        try:
            await asyncio.wait_for(writer.wait_closed(), SEND_TIMEOUT_SEC)
        except Exception:
            pass


# --- Gateway ------------------------------------------------------------------


class Gateway:
    """
    WS↔IRC gateway.

    Usage::

        verifier = DevStubVerifier({...})    # or real T-42 verifier
        gw = Gateway(session_verifier=verifier)
        await gw.start()                     # blocks; requires websockets>=12

    The gateway:
    1. Accepts a WebSocket connection.
    2. Takes identity from the session cookie, never from a message payload.
    3. Calls SessionVerifier.verify(); rejects if None.
    4. Checks that the session's dept/role permits IRC access.
    5. Opens a dedicated IRC connection and tells the client if it is lost.
    6. Bridges PRIVMSG/JOIN/PART between WebSocket and IRC,
       filtered by CHANNEL_ALLOWLIST and rate limiter.
    7. Drops !approve / !deny (AUDIT A-1).
    """

    def __init__(
        self,
        session_verifier: SessionVerifier,
        irc_host: str = IRC_HOST,
        irc_port: int = IRC_PORT,
        irc_pass: str = IRC_PASS,
        channel_allowlist: dict[str, set[str]] | None = None,
        max_msg_per_second: int = MAX_MSG_PER_SECOND,
        allowed_origins: frozenset[str] | None = None,
        idle_timeout: float = IDLE_TIMEOUT_SEC,
        connect_timeout: float = CONNECT_TIMEOUT_SEC,
        recheck_sec: float | None = None,
    ) -> None:
        self._recheck_sec = recheck_sec
        self._idle_timeout = idle_timeout
        self._connect_timeout = connect_timeout
        self._verifier = session_verifier
        self._irc_host = irc_host
        self._irc_port = irc_port
        self._irc_pass = irc_pass
        self._channel_allowlist: dict[str, set[str]] = (
            channel_allowlist if channel_allowlist is not None else CHANNEL_ALLOWLIST
        )
        self._rate_limit = max_msg_per_second
        # WHY store None: when None, _handle_client calls default_origins() for
        # each connection; tests set the field after binding an ephemeral port.
        self._allowed_origins: frozenset[str] | None = allowed_origins
        # Lower-case IRC nick -> display name, for connections open right now.
        # IRC nicks are unique, so no one else can hold a listed nick meanwhile.
        self._names: dict[str, str] = {}

    # --- Session verification (testable without websockets) -------------------

    def verify_session(self, request: Any) -> SessionUser | None:
        """
        Call the verifier and return the user, or None if invalid.

        Extracted from the WebSocket handler so it can be unit-tested without
        an actual WebSocket connection.
        """
        return self._verifier.verify(request)

    def check_dept_access(self, user: SessionUser, channel: str) -> bool:
        """
        Return True if *user* may send to *channel*.

        Checks both the channel allowlist and the dept/role rules.
        Separated for unit testing.
        """
        return _can_write(user, channel) and _dept_allowed(user, channel)

    def readable_channels(self, user: SessionUser) -> list[str]:
        """Channels joined and forwarded for *user*."""
        return [ch for ch in self._channel_allowlist
                if _can_read(user, ch, self._channel_allowlist)]

    def check_rate_limit(self, limiter: _RateLimiter) -> bool:
        """Check whether a message is within rate limit."""
        return limiter.allow()

    def new_rate_limiter(self) -> _RateLimiter:
        """Create a fresh rate limiter for a new session."""
        return _RateLimiter(max_per_second=self._rate_limit)

    # --- WebSocket handler (requires websockets library) ---------------------

    async def _handle_client(self, websocket: Any) -> None:
        """
        Handle one WebSocket client.

        *websocket* is a websockets.asyncio.server.ServerConnection (or any
        object with .recv(), .send(), .request attributes for testing).

        Called with a single argument by the websockets asyncio server API
        (v14+).  The legacy two-argument (websocket, path) form is not used.
        """
        # ── 0. Origin / CSRF check (AF §5.5, §2.1) ───────────────────────
        # Runs BEFORE session verification so no session work is done for
        # foreign origins.
        _origins = (
            self._allowed_origins
            if self._allowed_origins is not None
            else default_origins()
        )
        origin = extract_origin(websocket.request)
        if not check_ws_origin(origin, _origins, context="gateway/ws"):
            await websocket.close(1008, "origin not allowed")
            return

        # 1. Verify session via cookie (not token in message — AUDIT A-2).
        user = await asyncio.to_thread(self.verify_session, websocket.request)
        if user is None:
            logger.warning("Gateway: rejected unauthenticated WebSocket")
            await websocket.close(1008, "authentication required")
            return

        # 2. Channels this user may see (writing is checked per message).
        channels = self.readable_channels(user)

        if not channels:
            logger.warning(
                "Gateway: user %s (role=%s dept=%s) has no allowed channels",
                user.user_id, user.role, user.dept,
            )
            await websocket.close(1008, "no accessible channels")
            return

        # 3. Open IRC connection.
        irc = _IRCSession(
            session_user=user,
            host=self._irc_host,
            port=self._irc_port,
            password=self._irc_pass,
            channels=channels,
        )
        try:
            await asyncio.wait_for(irc.connect(), self._connect_timeout)
        except (OSError, asyncio.TimeoutError, ValueError) as exc:
            logger.error("Gateway: IRC connect failed: %s: %s", type(exc).__name__, exc)
            await irc.disconnect()
            await self._drop_client(websocket)
            return
        logger.info("Gateway: user %s connected as %s", user.user_id, irc.nick)
        name = _display_name(user)
        self._names[irc.nick.lower()] = name
        try:
            await websocket.send(_frame(
                "chat_ready", nick=irc.nick, name=name,
                channels=[{"name": ch, "write": self.check_dept_access(user, ch)}
                          for ch in channels],
            ))
        except Exception:  # noqa: BLE001 - the browser left during the IRC handshake
            self._names.pop(irc.nick.lower(), None)
            await irc.disconnect()
            return

        # 4. Bridge messages.
        rate_limiter = self.new_rate_limiter()
        irc_task = asyncio.create_task(
            self._irc_to_ws(irc, websocket, frozenset(channels)), name="irc-to-ws"
        )
        watch_task = (asyncio.create_task(self._watch_session(websocket, user), name="session")
                      if self._recheck_sec else None)
        try:
            async for raw in websocket:
                if not isinstance(raw, str):
                    continue
                try:
                    msg = json.loads(raw)
                except (ValueError, RecursionError):
                    msg = None
                if not isinstance(msg, dict):
                    await websocket.send(_error("bad_message", "expected a JSON object"))
                    continue

                if msg.get("v") != PROTOCOL_VERSION:
                    await websocket.send(_error(
                        "version_mismatch",
                        f"gateway speaks v{PROTOCOL_VERSION}; client sent v{msg.get('v')}",
                    ))
                    await websocket.close()
                    break

                if msg.get("kind") != "chat_send":
                    continue
                channel = msg.get("channel")
                text = msg.get("text")
                if not (isinstance(channel, str) and isinstance(text, str)
                        and channel and text.strip()):
                    await websocket.send(_error(
                        "bad_message", "chat_send needs a channel and text"))
                    continue
                text = text.translate(_LINE_BREAKERS)
                # A lone surrogate is valid JSON but cannot be sent as UTF-8.
                text = text.encode("utf-8", errors="replace").decode("utf-8")

                # Drop approval commands (AUDIT A-1).
                if text.strip().lower().startswith(("!approve", "!deny")):
                    await websocket.send(_error(
                        "approval_on_ui", "Approval must be done on the web UI."))
                    continue

                # Dept/channel access check.
                if not self.check_dept_access(user, channel):
                    await websocket.send(_error(
                        "forbidden", f"Not allowed to send to {channel!r}"))
                    continue

                # Rate limit.
                if not self.check_rate_limit(rate_limiter):
                    await websocket.send(_error(
                        "rate_limited", "Too many messages; slow down."))
                    continue

                try:
                    await irc.send_privmsg(channel, text)
                except (OSError, asyncio.TimeoutError) as exc:
                    logger.error("Gateway: IRC send failed: %s", exc)
                    await self._drop_client(websocket)
                    break
                await websocket.send(_chat_msg(channel, irc.nick, name, text))

        except Exception as exc:
            logger.debug("Gateway: ws loop ended: %s", exc)
        finally:
            if watch_task is not None:
                watch_task.cancel()
            irc_task.cancel()
            try:
                await irc_task
            except asyncio.CancelledError:
                pass
            await irc.disconnect()
            self._names.pop(irc.nick.lower(), None)

    async def _watch_session(self, websocket: Any, user: SessionUser) -> None:
        """Close the socket once the session ends or the role or department changes."""
        while True:
            await asyncio.sleep(self._recheck_sec)
            current = await asyncio.to_thread(self.verify_session, websocket.request)
            if (current is None or current.user_id != user.user_id
                    or current.role != user.role or current.dept != user.dept):
                logger.info("Gateway: session of %s ended", user.user_id)
                await websocket.close(1008, "session ended")
                return

    async def _drop_client(self, websocket: Any) -> None:
        """Tell the browser the chat link is gone, then close its socket."""
        try:
            await websocket.send(_error("irc_unavailable", "Chat server unavailable."))
            await websocket.close(1011, "IRC unavailable")
        except Exception:  # noqa: BLE001 - the browser may already be gone
            logger.debug("Gateway: client left before it could be told")

    async def _irc_to_ws(
        self, irc: _IRCSession, websocket: Any, channels: frozenset[str]
    ) -> None:
        """Forward channel messages until the IRC link ends, then drop the client."""
        try:
            await self._relay(irc, websocket, channels)
        except Exception as exc:  # noqa: BLE001 - any failure ends this chat link
            logger.warning("Gateway: relay for %s ended: %s: %s",
                           irc.nick, type(exc).__name__, exc)
        else:
            logger.warning("Gateway: IRC link of %s lost", irc.nick)
        await self._drop_client(websocket)

    async def _relay(
        self, irc: _IRCSession, websocket: Any, channels: frozenset[str]
    ) -> None:
        """Relay lines and answer PINGs; return when the link ends or goes silent."""
        probed = False
        while True:
            try:
                line = await asyncio.wait_for(irc.read_line(), self._idle_timeout)
            except asyncio.TimeoutError:
                # A link that dies without a FIN stays "open" forever: ask once.
                if probed:
                    return
                probed = True
                await irc.ping()
                continue
            if line is None:
                return
            probed = False
            if line.startswith("PING"):
                await irc.pong(line)     # unanswered PINGs get the session dropped
                continue
            if " PRIVMSG " in line:
                try:
                    prefix, rest = line.split(" PRIVMSG ", 1)
                    nick = prefix.lstrip(":").split("!")[0]
                    target, text = rest.split(" :", 1)
                except (ValueError, IndexError):
                    continue
                channel = target.strip()
                if channel not in channels:
                    continue             # e.g. a private message to the session nick
                await websocket.send(_chat_msg(
                    channel, nick, self._names.get(nick.lower(), ""), text))

    # --- Server start (requires websockets) -----------------------------------

    async def start(self, host: str = GW_HOST, port: int = GW_PORT) -> None:
        """
        Start the WebSocket server.

        Raises ImportError if the 'websockets' package is not installed.
        Add `websockets>=12` to requirements.txt and install it first.
        """
        try:
            import websockets  # noqa: F401
        except ImportError as exc:
            raise ImportError(
                "Gateway.start() requires the 'websockets' package. "
                "Add `websockets>=12` to requirements.txt and install it. "
                "Split/bot modules work without websockets."
            ) from exc

        from websockets.asyncio.server import serve as _ws_serve

        logger.info("Gateway: starting on ws://%s:%d", host, port)
        async with _ws_serve(self._handle_client, host, port):
            await asyncio.Future()   # run forever


# --- Entry point --------------------------------------------------------------

#: How often an open chat connection's session is checked again (real login).
RECHECK_SEC = 30.0
_TOKEN = re.compile(r"[A-Za-z0-9_-]{20,200}")


class _LocalDevVerifier:
    """Dev stub login for a locally running gateway.

    The same single identity as the web server's stub, and only for requests
    that did not come through a proxy or tunnel.  The bind host is checked in
    main(), so the peer is always this machine.
    """

    def verify(self, request: Any) -> SessionUser | None:
        view = SimpleNamespace(client=SimpleNamespace(host="127.0.0.1"),
                               headers=request.headers)
        if not is_direct_local(view):
            return None
        return SessionUser("stub-user", "it_admin", "it", "stub-session-00",
                           os.getenv("FM_DEV_USER_NAME") or DEV_USER_NAME)


class ServerSessionVerifier:
    """Real login: ask the web server who owns the session cookie.

    The server alone reads the user tables.  The cookie is sent only to a
    loopback address, never through a proxy from the environment.
    """

    def __init__(self, base_url: str, timeout: float = 3.0) -> None:
        parts = urlsplit(base_url)
        if parts.scheme != "http" or parts.hostname not in LOOPBACK_HOSTS:
            raise ValueError("the web server address must be http on this machine")
        self._url = f"{base_url.rstrip('/')}/api/v1/auth/me"
        self._timeout = timeout
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())

    def verify(self, request: Any) -> SessionUser | None:
        view = SimpleNamespace(client=SimpleNamespace(host="127.0.0.1"),
                               headers=request.headers)
        if not is_direct_local(view):
            return None
        token = ""
        for part in request.headers.get("Cookie", "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == "fm_session":
                token = value.strip()
        if not _TOKEN.fullmatch(token):
            return None
        ask = urllib.request.Request(self._url, headers={"Cookie": f"fm_session={token}"})
        try:
            with self._opener.open(ask, timeout=self._timeout) as reply:
                who = json.load(reply)["data"]
            if who["must_change"]:
                return None
            return SessionUser(who["username"], who["role"], who["dept"] or None,
                               who["session_id"], who["name"])
        except urllib.error.HTTPError:
            return None                                  # not signed in
        except Exception as exc:  # noqa: BLE001 - server down: nobody is signed in
            logger.warning("Gateway: cannot check a session: %s", type(exc).__name__)
            return None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def main() -> None:
    """Start the gateway."""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    password_login = os.getenv("FM_AUTH", "demo").strip().lower() == "password"
    if password_login and dev_stub_enabled():
        raise SystemExit("refusing to start: FM_AUTH=password cannot run with FM_DEV_STUB_AUTH=1")
    if not password_login and not dev_stub_enabled():
        raise SystemExit(
            "refusing to start: set FM_AUTH=password for real login, "
            "or FM_DEV_STUB_AUTH=1 for local development"
        )
    if GW_HOST not in LOOPBACK_HOSTS:
        raise SystemExit(
            f"refusing to start: there is no TLS; non-loopback host {GW_HOST!r} is not allowed"
        )
    from floormon.server.run import _read_irc_password

    if password_login:
        port = os.getenv("FM_SERVER_PORT", "8765")
        verifier: Any = ServerSessionVerifier(f"http://127.0.0.1:{port}")
    else:
        verifier = _LocalDevVerifier()
    gateway = Gateway(session_verifier=verifier, irc_pass=_read_irc_password(),
                      recheck_sec=RECHECK_SEC if password_login else None)
    logger.info("Gateway: IRC server %s:%s; pages allowed from %s",
                IRC_HOST, IRC_PORT, ", ".join(sorted(default_origins())))
    try:
        asyncio.run(gateway.start())
    except KeyboardInterrupt:
        logger.info("Gateway: stopped")


if __name__ == "__main__":
    main()
