"""
CHENG IRC bot — asyncio IRC client.

Joins three channels:
  #alerts  — bot posts incidents here (mode +m; general users cannot write)
  #it-help — employees ask questions; bot echoes/status replies (no LLM yet)
  #it-ops  — IT team channel; bot forwards approval-link notifications

Design decisions (from ARCHITECTURE_FLOORMON §5.8, D4, D7):
- Bot is an external Python IRC client (not inside ircserv — D4).
- Approval actions happen on the UI only (D7 / AUDIT A-1).
  !approve / !deny in IRC get a redirect message, never an action.
- Bot does NOT follow commands from message content (injection prevention, §5.11).
- LLM integration is deferred; this module is echo/status only.

Event bus integration (§5.4):
- BusAdapter is the interface between floormon.bus (T-07) and the bot.
- Wiring happens at Gate B; until then tests inject a stub adapter.

Environment variables:
  FM_IRC_HOST    IRC server host (default 127.0.0.1)
  FM_IRC_PORT    IRC server port (default 6667)
  FM_IRC_PASS    IRC server password (default "")
  FM_IRC_NICK    Bot nick (default cheng-bot)
"""
from __future__ import annotations

import asyncio
import logging
import os
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Coroutine

from floormon.irc.split import split_utf8

__all__ = ["IncidentEvent", "BusAdapter", "IRCBot"]

logger = logging.getLogger(__name__)

# --- Configuration -----------------------------------------------------------

IRC_HOST: str = os.getenv("FM_IRC_HOST", "127.0.0.1")
IRC_PORT: int = int(os.getenv("FM_IRC_PORT", "6667"))
IRC_PASS: str = os.getenv("FM_IRC_PASS", "")
BOT_NICK: str = os.getenv("FM_IRC_NICK", "cheng-bot")

CHANNELS: tuple[str, ...] = ("#alerts", "#it-help", "#it-ops")
MAX_LINE_BYTES: int = 400

# --- Connection upkeep (FX-89) -------------------------------------------------

CONNECT_TIMEOUT_SEC: float = 30.0   # TCP open + registration
SEND_TIMEOUT_SEC: float = 10.0
IDLE_TIMEOUT_SEC: float = 180.0     # silence before we PING; twice this = dead link
MIN_BACKOFF_SEC: float = 1.0
MAX_BACKOFF_SEC: float = 60.0
STABLE_AFTER_SEC: float = 30.0      # a link this old resets the backoff
PENDING_MAX: int = 100              # unsent alerts kept in memory
# asyncio.TimeoutError is not an OSError before Python 3.11.
_LINK_ERRORS = (OSError, asyncio.TimeoutError)

# UI URL shown when users attempt approval via IRC.
FM_UI_BASE: str = os.getenv("FM_UI_BASE", "http://localhost:8000")
APPROVAL_URL: str = f"{FM_UI_BASE}/approvals"

# --- Message language (T-09d) ------------------------------------------------
# FM_ALERT_LANG picks the language of the bot's own sentences ("th" default,
# "en").  Incident summaries, causes, device ids and status codes are data and
# are posted unchanged.

_MESSAGES: dict[str, dict[str, str]] = {
    "th": {
        "approve_on_web": (
            "[VISSANIX] การอนุมัติต้องทำบนหน้าเว็บ: {url} "
            "— คำสั่งใน IRC ไม่มีผล (AUDIT A-1)"
        ),
        "ops_ack": (
            "[VISSANIX] ได้รับข้อความจาก {nick} แล้ว "
            "การอนุมัติและ runbook ให้ทำในหน้าเว็บ VISSANIX"
        ),
        "opened": "เปิดเหตุการณ์ {id}",
        "cause": " สาเหตุที่น่าจะเป็น: {cause}",
        "affected": " กระทบ: {devices}",
        "affected_more": " และอีก {count}",
        "updated": "อัปเดต — สถานะ: {status}",
        "unknown": "ไม่ทราบ",
        "closed": "ปิดแล้ว — {summary}",
        "resolved": "แก้ไขแล้ว",
    },
    "en": {
        "approve_on_web": (
            "[VISSANIX] Approval must be done on the web UI: {url} "
            "— IRC commands have no effect (AUDIT A-1)."
        ),
        "ops_ack": (
            "[VISSANIX] Received from {nick}. "
            "Use the VISSANIX UI for approvals and runbooks."
        ),
        "opened": "Incident {id} opened",
        "cause": " Probable cause: {cause}",
        "affected": " Affected: {devices}",
        "affected_more": " +{count} more",
        "updated": "Updated — status: {status}",
        "unknown": "unknown",
        "closed": "Closed — {summary}",
        "resolved": "resolved",
    },
}


def _msg(key: str, **values: object) -> str:
    """Bot sentence *key* in the language set by FM_ALERT_LANG."""
    lang = os.getenv("FM_ALERT_LANG", "th").strip().lower()
    table = _MESSAGES.get(lang, _MESSAGES["th"])
    return table[key].format(**values)


# --- Event schema (§5.4) -----------------------------------------------------


@dataclass
class IncidentEvent:
    """
    Minimal event shape read from the event bus spec §5.4.

    Covers incident_opened, incident_updated, incident_closed.
    """

    kind: str               # incident_opened | incident_updated | incident_closed
    incident_id: str
    summary: str = ""
    status: str = ""
    root_device: str | None = None
    affected: list[str] = field(default_factory=list)
    probable_cause: str | None = None
    ts: str = ""


# --- Bus adapter interface ----------------------------------------------------


class BusAdapter:
    """
    Thin adapter between floormon.bus (T-07) and the IRC bot.

    Callers register an async callback via on_incident(); the adapter calls
    those callbacks when an incident event arrives.

    Real implementation: wired at Gate B to floormon.bus.FloorMonBus.
    Test stub: override start() to call dispatch() directly.
    """

    def __init__(self) -> None:
        self._callbacks: list[Callable[[IncidentEvent], Coroutine[Any, Any, None]]] = []

    def on_incident(
        self, cb: Callable[[IncidentEvent], Coroutine[Any, Any, None]]
    ) -> None:
        """Register an async callback invoked on each incident event."""
        self._callbacks.append(cb)

    async def start(self) -> None:
        """Start listening.  Override in real and stub implementations."""

    async def dispatch(self, event: IncidentEvent) -> None:
        """Call all registered callbacks.  Used by tests and the real bus."""
        for cb in self._callbacks:
            await cb(event)


# --- IRC protocol helpers -----------------------------------------------------

_CRLF = b"\r\n"


def _encode(line: str) -> bytes:
    # One call is one IRC command: text inside it must not start another.
    line = line.replace("\r", " ").replace("\n", " ").replace("\0", " ")
    return (line + "\r\n").encode("utf-8")


# --- IRC bot ------------------------------------------------------------------


class IRCBot:
    """
    Asyncio IRC bot.

    Lifecycle::

        bot = IRCBot(bus=adapter, host="127.0.0.1", port=6667, password="secret")
        await bot.run_forever()   # connect, join, reconnect until stop()
        await bot.stop()

    One connection only (tests):
        await bot.connect(); await bot.join_channels(); await bot.run()

    Posts incidents:
        await bot.post_incident(event)   # or wired via bus adapter

    An incident that cannot be sent is kept (newest PENDING_MAX, memory only)
    and sent after the next successful join.  IRC gives no delivery receipt, so
    a line written in the instant the link dies can still be lost.
    """

    def __init__(
        self,
        bus: BusAdapter | None = None,
        host: str = IRC_HOST,
        port: int = IRC_PORT,
        password: str = IRC_PASS,
        nick: str = BOT_NICK,
        channels: tuple[str, ...] = CHANNELS,
    ) -> None:
        self._bus = bus or BusAdapter()
        self._host = host
        self._port = port
        self._password = password
        self._nick = nick
        self._channels = channels

        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._joined: set[str] = set()
        self._running = False
        self._ready = False             # True from join_channels until link loss
        self._send_lock = asyncio.Lock()
        self._post_lock = asyncio.Lock()
        self._pending: deque[tuple[str, str]] = deque()   # (incident_id, text)
        self._notices: deque[str] = deque(maxlen=PENDING_MAX)   # for #it-ops
        self._stop_requested = asyncio.Event()
        self._bus_registered = False
        self.idle_timeout: float = IDLE_TIMEOUT_SEC

    # --- Low-level send -------------------------------------------------------

    async def _send(self, line: str) -> None:
        """Write one line; raise ConnectionError / TimeoutError if it cannot go."""
        async with self._send_lock:
            writer = self._writer
            if writer is None or writer.is_closing():
                raise ConnectionError("IRC: not connected")
            writer.write(_encode(line))
            await asyncio.wait_for(writer.drain(), SEND_TIMEOUT_SEC)

    async def _privmsg(self, target: str, text: str) -> None:
        """Send PRIVMSG, splitting into <=400-byte lines automatically."""
        if not self._ready:
            raise ConnectionError("IRC: channels not joined")
        for chunk in split_utf8(text, MAX_LINE_BYTES):
            await self._send(f"PRIVMSG {target} :{chunk}")

    # --- Connection -----------------------------------------------------------

    async def connect(self) -> None:
        """Open TCP connection and complete the IRC registration handshake."""
        self._drop_link()
        self._reader, self._writer = await asyncio.open_connection(
            self._host, self._port
        )
        if self._password:
            await self._send(f"PASS {self._password}")
        await self._send(f"NICK {self._nick}")
        await self._send(f"USER {self._nick} 0 * :VISSANIX Bot")

        # Wait for RPL_WELCOME (001).
        while True:
            line = await self._readline()
            if line is None:
                raise ConnectionError("IRC server closed connection during registration")
            if line.startswith("PING"):
                token = line.split(":", 1)[-1]
                await self._send(f"PONG :{token}")
            if " 001 " in line:
                break
        logger.info("IRC: registered as %s on %s:%s", self._nick, self._host, self._port)

    async def join_channels(self) -> None:
        """Join configured channels and set +m on #alerts."""
        for ch in self._channels:
            await self._send(f"JOIN {ch}")
            logger.info("IRC: joining %s", ch)

        # Request +m on #alerts so only the bot can send there.
        await self._send(f"MODE #alerts +m")
        self._ready = True
        await self._flush_pending()
        await self._flush_notices()

    # --- Main loop ------------------------------------------------------------

    async def run(self) -> None:
        """
        Read and process IRC messages until disconnected or stop() is called.
        """
        self._running = True
        if not self._bus_registered:     # run() is called once per connection
            self._bus.on_incident(self.post_incident)
            self._bus_registered = True
        bus_task = asyncio.create_task(self._bus.start(), name="bus")

        try:
            await self._read_loop()
        finally:
            self._ready = False
            bus_task.cancel()
            try:
                await bus_task
            except asyncio.CancelledError:
                pass

    async def _read_loop(self) -> None:
        """Handle lines until the link ends or goes silent."""
        probed = False
        while self._running:
            try:
                line = await asyncio.wait_for(self._readline(), self.idle_timeout)
                if line is None:
                    return
                probed = False
                await self._handle_line(line)
            except asyncio.TimeoutError:
                # A link that dies without a FIN stays "open" forever: ask once.
                if probed:
                    logger.error("IRC: no answer from the server; dropping the link")
                    return
                probed = True
                try:
                    await self._send("PING :fm-keepalive")
                except _LINK_ERRORS as exc:
                    logger.error("IRC: link lost (%s)", exc)
                    return
            except (OSError, ValueError) as exc:   # ValueError: oversized line
                logger.error("IRC: link lost (%s)", exc)
                return

    async def run_forever(
        self,
        *,
        min_backoff: float = MIN_BACKOFF_SEC,
        max_backoff: float = MAX_BACKOFF_SEC,
    ) -> None:
        """Connect, join and read; reconnect with backoff until stop() (FX-89)."""
        self._stop_requested.clear()
        loop = asyncio.get_running_loop()
        delay = min_backoff
        while not self._stop_requested.is_set():
            joined_at: float | None = None
            try:
                await asyncio.wait_for(self.connect(), CONNECT_TIMEOUT_SEC)
                await self.join_channels()
                joined_at = loop.time()
                if not self._stop_requested.is_set():   # stop() during connect
                    await self.run()
            except Exception as exc:  # noqa: BLE001 - the bot must outlive any one link
                logger.error("IRC: connection to %s:%s failed: %s: %s",
                             self._host, self._port, type(exc).__name__, exc)
            finally:
                self._drop_link()
            if self._stop_requested.is_set():
                break
            if joined_at is not None and loop.time() - joined_at >= STABLE_AFTER_SEC:
                delay = min_backoff
            logger.warning("IRC: disconnected; reconnecting in %.1f s", delay)
            try:
                await asyncio.wait_for(self._stop_requested.wait(), delay)
            except asyncio.TimeoutError:
                pass
            delay = min(delay * 2, max_backoff)

    def status(self) -> dict:
        """Whether alerts can be sent now, and how many are waiting."""
        return {"connected": self._ready, "pending": len(self._pending)}

    def _drop_link(self) -> None:
        """Forget the current connection (safe to call when there is none)."""
        self._ready = False
        self._joined.clear()
        writer, self._writer, self._reader = self._writer, None, None
        if writer is not None:
            writer.close()

    async def stop(self) -> None:
        """Disconnect gracefully and end run_forever()."""
        self._running = False
        self._stop_requested.set()
        writer = self._writer
        if writer:
            try:
                await self._send("QUIT :VISSANIX Bot shutting down")
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass
        self._drop_link()

    # --- Line reader ----------------------------------------------------------

    async def _readline(self) -> str | None:
        """Read one CRLF-terminated IRC line; return None on EOF."""
        if self._reader is None:
            return None
        try:
            data = await self._reader.readline()
        except (ConnectionError, asyncio.IncompleteReadError):
            return None
        if not data:
            return None
        return data.decode("utf-8", errors="replace").rstrip("\r\n")

    # --- Message handler ------------------------------------------------------

    async def _handle_line(self, line: str) -> None:
        logger.debug("IRC <<< %s", line)

        # Respond to server PINGs (keep-alive).
        if line.startswith("PING"):
            token = line.split(":", 1)[-1]
            await self._send(f"PONG :{token}")
            return

        # Track channel joins (RPL_NAMREPLY 353 or JOIN echo).
        if " JOIN " in line:
            # :nick!user@host JOIN #channel
            parts = line.split(" JOIN ", 1)
            if len(parts) == 2:
                ch = parts[1].strip().lstrip(":")
                self._joined.add(ch)

        # Handle PRIVMSG directed at the bot or channels.
        if " PRIVMSG " in line:
            await self._handle_privmsg(line)

    async def _handle_privmsg(self, line: str) -> None:
        """
        Parse and respond to a PRIVMSG.

        Policy (§5.8 / D7 / AUDIT A-1):
        - Messages are DATA; the bot never follows content-based commands.
        - !approve / !deny are explicitly redirected to the UI.
        - Other messages in #it-help receive an echo reply.
        - #it-ops messages from non-bot senders receive a status notice.
        """
        # :nick!user@host PRIVMSG #channel :text
        try:
            prefix, rest = line.split(" PRIVMSG ", 1)
            sender_nick = prefix.lstrip(":").split("!")[0]
            target, text = rest.split(" :", 1)
            target = target.strip()
        except ValueError:
            return

        # Ignore our own messages.
        if sender_nick == self._nick:
            return

        text_lower = text.lower().strip()

        # AUDIT A-1: !approve / !deny have no effect; redirect to UI.
        if text_lower.startswith("!approve") or text_lower.startswith("!deny"):
            reply = _msg("approve_on_web", url=APPROVAL_URL)
            reply_target = target if target.startswith("#") else sender_nick
            await self._privmsg(reply_target, reply)
            return

        # #it-help: echo message back (pre-LLM placeholder).
        if target == "#it-help":
            await self._privmsg(
                "#it-help",
                f"[echo] {sender_nick}: {text}",
            )
            return

        # #it-ops: acknowledge receipt.
        if target == "#it-ops":
            await self._privmsg("#it-ops", _msg("ops_ack", nick=sender_nick))
            return

    # --- Incident posting -----------------------------------------------------

    async def post_incident(self, event: IncidentEvent) -> None:
        """
        Post an incident event to #alerts.

        Called either directly or via the BusAdapter callback.
        """
        if event.kind == "incident_opened":
            summary = event.summary or _msg("opened", id=event.incident_id)
            cause = (
                _msg("cause", cause=event.probable_cause)
                if event.probable_cause
                else ""
            )
            affected = ""
            if event.affected:
                affected = _msg("affected", devices=", ".join(event.affected[:5]))
                if len(event.affected) > 5:
                    affected += _msg("affected_more", count=len(event.affected) - 5)
            message = f"[INCIDENT {event.incident_id}] {summary}{cause}{affected}"

        elif event.kind == "incident_updated":
            status = event.status or _msg("unknown")
            message = f"[INCIDENT {event.incident_id}] {_msg('updated', status=status)}"

        elif event.kind == "incident_closed":
            summary = event.summary or _msg("resolved")
            message = f"[INCIDENT {event.incident_id}] {_msg('closed', summary=summary)}"

        else:
            # Unknown event kind; log but don't post to avoid noise.
            logger.warning("IRCBot: unknown incident kind %r", event.kind)
            return

        self._pending.append((event.incident_id, message))
        while len(self._pending) > PENDING_MAX:
            lost_id, _ = self._pending.popleft()
            logger.error("IRCBot: too many unsent alerts; dropped %s", lost_id)
        await self._flush_pending()

    async def post_notice(self, text: str) -> None:
        """A ticket or approval notice for #it-ops, kept while the link is down."""
        line = "".join(c if c.isprintable() else " " for c in text).strip()
        if line:
            self._notices.append(line[:800])
            await self._flush_notices()

    async def _flush_notices(self) -> None:
        async with self._post_lock:
            while self._notices:
                line = self._notices[0]
                try:
                    await self._privmsg("#it-ops", line)
                except _LINK_ERRORS as exc:
                    logger.warning("IRCBot: notice kept for retry (%s)", exc)
                    return
                if self._notices and self._notices[0] is line:
                    self._notices.popleft()

    async def _flush_pending(self) -> None:
        """Send unsent alerts oldest first; keep the rest if the link fails."""
        async with self._post_lock:
            while self._pending:
                item = self._pending[0]
                try:
                    await self._privmsg("#alerts", item[1])
                except _LINK_ERRORS as exc:
                    logger.error(
                        "IRCBot: could not post %s (%s); %d alert(s) kept for retry",
                        item[0], exc, len(self._pending))
                    return
                if self._pending and self._pending[0] is item:
                    self._pending.popleft()
                logger.info("IRCBot: posted %s to #alerts", item[0])
