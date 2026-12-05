"""E-mail alerts (T-66): bus events -> outbox -> SMTP.

An incident that opens or closes is written to the outbox (``fm_outbox`` with the
PostgreSQL store, so it survives a restart), then sent over TLS.  Alerts waiting
together go in one message, at most one message per ``MIN_INTERVAL_SEC``, and a
failed send is retried with a growing delay.

Settings: a JSON file (``data/notify/email.json`` or FM_EMAIL_CONFIG), read each
time it is needed, so no restart after editing it.  The password is in its own
file next to it and is never logged or returned.  See docs/EMAIL_SETUP.md.
By default only incidents of the user's own floor plans are mailed; the shipped
sample floors are simulated.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import smtplib
import ssl
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from pathlib import Path
from typing import Any, Callable
from uuid import UUID

from floormon.work import notices

log = logging.getLogger(__name__)

OUTBOX_KIND = "email"
TIMEOUT_SEC = 15.0
MIN_INTERVAL_SEC = 60.0          # between two messages (also after a failure)
SETTLE_SEC = 5.0                 # wait a moment so related events share a message
POLL_SEC = 2.0
BATCH_MAX = 50
MAX_AGE_SEC = 48 * 3600          # older alerts are dropped, not sent
RETRY_DELAYS = (30, 60, 120, 300, 900)
AUTH_PAUSE_SEC = 900.0           # repeated bad logins can lock a mail account
TEST_INTERVAL_SEC = 30.0
RECIPIENTS_MAX = 20
DEVICES_SHOWN = 20
_LOOPBACK = ("127.0.0.1", "localhost", "::1")
_ADDRESS = re.compile(r"^[^@\s,;<>\"()\\]+@[^@\s,;<>\"()\\]+$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f  ]+")

_TEXT = {
    "th": {
        "down": "ล่ม", "closed": "ปิดเหตุการณ์", "affected": "อุปกรณ์ที่กระทบ",
        "time": "เวลา", "detail": "รายละเอียด", "recovered": "อุปกรณ์กลับมาแล้ว",
        "one_down": "ล่ม: {root} (กระทบ {count} อุปกรณ์)", "one_closed": "ปิดแล้ว: {root}",
        "many": "แจ้งเตือน {total} รายการ (ล่มใหม่ {opened}, ปิด {closed})",
        "mixed": "แจ้งเตือน {total} รายการ",
        "more": "ยังมีอีก {count} รายการรอส่ง", "footer": "อีเมลนี้ส่งอัตโนมัติจาก VISSANIX",
        "test_subject": "ทดสอบการส่งอีเมล", "test_body": "ถ้าคุณได้รับข้อความนี้ การแจ้งเตือนทางอีเมลใช้งานได้",
    },
    "en": {
        "down": "DOWN", "closed": "Incident closed", "affected": "Affected devices",
        "time": "Time", "detail": "Details", "recovered": "Devices are back",
        "one_down": "DOWN: {root} ({count} device(s) affected)", "one_closed": "Closed: {root}",
        "many": "{total} alerts ({opened} new, {closed} closed)",
        "mixed": "{total} alerts",
        "more": "{count} more alert(s) are waiting", "footer": "Sent automatically by VISSANIX",
        "test_subject": "E-mail test", "test_body": "If you can read this, e-mail alerts work.",
    },
}


class ConfigError(ValueError):
    """The settings file cannot be used; the message names fields, never values."""


@dataclass(frozen=True)
class MailConfig:
    host: str
    port: int
    security: str                # starttls | ssl | none (this machine only)
    sender: str
    recipients: tuple[str, ...]
    username: str = ""
    password: str = ""
    language: str = "th"
    include_sample_floors: bool = False

    def __repr__(self) -> str:   # never print the password
        return f"MailConfig(host={self.host!r}, port={self.port}, security={self.security!r})"


def config_path() -> Path:
    custom = os.getenv("FM_EMAIL_CONFIG", "")
    if custom:
        return Path(custom)
    return Path(__file__).resolve().parents[2] / "data" / "notify" / "email.json"


def _address(value: Any) -> bool:
    return isinstance(value, str) and len(value) <= 254 and bool(_ADDRESS.match(value))


def load_config(path: Path) -> MailConfig | None:
    """None when there is no settings file; ConfigError when it is unusable."""
    try:
        text = Path(path).read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError("the settings file cannot be read") from exc
    try:
        raw = json.loads(text)
    except ValueError as exc:
        raise ConfigError("the settings file is not valid JSON") from exc
    if not isinstance(raw, dict):
        raise ConfigError("the settings file must hold a JSON object")

    bad: list[str] = []
    host = raw.get("host")
    if not (isinstance(host, str) and host.strip() and not _CONTROL.search(host)):
        bad.append("host")
        host = ""
    port = raw.get("port")
    if not (type(port) is int and 0 < port < 65536):
        bad.append("port")
    security = raw.get("security", "starttls")
    if security not in ("starttls", "ssl", "none"):
        bad.append("security")
    elif security == "none" and host not in _LOOPBACK:
        bad.append("security (none is only allowed for this machine)")
    sender = raw.get("from")
    if not _address(sender):
        bad.append("from")
    to = raw.get("to")
    if isinstance(to, str):
        to = [to]
    if not (isinstance(to, list) and 0 < len(to) <= RECIPIENTS_MAX and all(map(_address, to))):
        bad.append("to")
    username = raw.get("username", "")
    if not isinstance(username, str) or _CONTROL.search(username):
        bad.append("username")
        username = ""
    password = ""
    if username:
        name = raw.get("password_file", "email_password.txt")
        try:
            password = (Path(path).parent / str(name)).read_text(encoding="utf-8-sig").strip()
        except (OSError, UnicodeDecodeError):
            password = ""
        if not password or not password.isascii():
            bad.append("password_file (missing, empty or not plain ASCII)")
    language = raw.get("language", os.getenv("FM_ALERT_LANG", "th"))
    language = language if language in _TEXT else "th"
    include = raw.get("include_sample_floors", False)
    if not isinstance(include, bool):
        bad.append("include_sample_floors")
    if bad:
        raise ConfigError("check these settings: " + ", ".join(bad))
    return MailConfig(host=host.strip(), port=port, security=security, sender=sender,
                      recipients=tuple(to), username=username, password=password,
                      language=language, include_sample_floors=include)


def deliver(config: MailConfig, message: EmailMessage) -> str:
    """Send one message.  Returns "" on success, otherwise a short error code."""
    try:
        context = ssl.create_default_context()          # checks the certificate
        if config.security == "ssl":
            client = smtplib.SMTP_SSL(config.host, config.port, timeout=TIMEOUT_SEC,
                                      context=context)
        else:
            client = smtplib.SMTP(config.host, config.port, timeout=TIMEOUT_SEC)
        with client:
            if config.security == "starttls":
                client.starttls(context=context)        # fails if not offered: no downgrade
            if config.username:
                client.login(config.username, config.password)
            refused = client.send_message(message)
        if refused:
            log.warning("mail: %d recipient(s) refused", len(refused))
        return ""
    # SMTPException and SSLError are both OSError: the order matters.
    except smtplib.SMTPAuthenticationError:
        code = "auth_failed"
    except (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused):
        code = "refused"
    except smtplib.SMTPNotSupportedError:
        code = "not_supported"
    except ssl.SSLError:
        code = "tls_failed"
    except (smtplib.SMTPConnectError, smtplib.SMTPServerDisconnected):
        code = "connect_failed"
    except smtplib.SMTPException:
        code = "send_failed"
    except OSError:
        code = "connect_failed"
    except Exception:  # noqa: BLE001 - e.g. a host name that cannot be encoded
        log.exception("mail: unexpected failure")
        return "send_failed"
    log.warning("mail: not sent (%s) via %s:%s", code, config.host, config.port)
    return code


def _clean(value: Any, limit: int = 300) -> str:
    return _CONTROL.sub(" ", str(value or "")).strip()[:limit]


def _local_time(value: Any) -> str:
    try:
        return datetime.fromisoformat(str(value)).astimezone().strftime("%d/%m/%Y %H:%M:%S")
    except ValueError:
        return _clean(value, 40)


def _message(config: MailConfig, subject: str, body: str) -> EmailMessage:
    message = EmailMessage()
    message["Subject"] = _clean(f"[VISSANIX] {subject}", 150)
    message["From"] = config.sender
    message["To"] = ", ".join(config.recipients)
    message["Date"] = formatdate(localtime=True)
    message["Message-ID"] = make_msgid(domain="vissanic.local")
    message["Auto-Submitted"] = "auto-generated"
    message.set_content(body)
    return message


def compose(config: MailConfig, items: list[dict], waiting: int = 0) -> EmailMessage:
    """One message for a batch of outbox items."""
    text = _TEXT[config.language]
    opened = [i for i in items if i.get("kind") == "incident_opened"]
    blocks = []
    for item in items:
        if item.get("kind") == "work_notice":
            subject_line, body = notices.render(item.get("notice", ""), item.get("params") or {},
                                                config.language)
            blocks.append(f"{subject_line}\n{body}".rstrip())
            continue
        is_open = item.get("kind") == "incident_opened"
        affected = [_clean(d, 60) for d in item.get("affected") or []]
        root = _clean(item.get("root"), 60) or (affected[0] if affected else "?")
        lines = [f"[{text['down' if is_open else 'closed']}] {root}",
                 f"{text['time']}: {_local_time(item.get('ts'))}"]
        if affected:
            more = len(affected) - DEVICES_SHOWN
            lines.append(f"{text['affected']} ({len(affected)}): "
                         + ", ".join(affected[:DEVICES_SHOWN]) + (f" +{more}" if more > 0 else ""))
        detail = _clean(item.get("summary"))
        if not is_open:
            detail = _clean(item.get("note")) or text["recovered"]
        if detail:
            lines.append(f"{text['detail']}: {detail}")
        blocks.append("\n".join(lines))
    work = [i for i in items if i.get("kind") == "work_notice"]
    if work and len(items) == 1:
        subject = notices.render(work[0].get("notice", ""), work[0].get("params") or {},
                                 config.language)[0]
    elif work:
        subject = text["mixed"].format(total=len(items))
    elif len(items) == 1:
        item = items[0]
        affected = item.get("affected") or []
        root = _clean(item.get("root"), 60) or (_clean(affected[0], 60) if affected else "?")
        key = "one_down" if opened else "one_closed"
        subject = text[key].format(root=root, count=len(affected))
    else:
        subject = text["many"].format(total=len(items), opened=len(opened),
                                      closed=len(items) - len(opened))
    if waiting > 0:
        blocks.append(text["more"].format(count=waiting))
    blocks.append(text["footer"])
    return _message(config, subject, "\n\n".join(blocks) + "\n")


class EmailNotifier:
    """Collects incident events and mails them."""

    def __init__(
        self,
        bus: Any,
        store: Any,
        path: Path,
        *,
        own_devices: Callable[[], set[str]] | None = None,
        send: Callable[[MailConfig, EmailMessage], str] = deliver,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._bus = bus
        self._store = store
        self.path = Path(path)
        self._own_devices = own_devices
        self._send = send
        self._clock = clock
        self._tasks: list[asyncio.Task] = []
        self._last_attempt = float("-inf")
        self._last_test = float("-inf")
        self._blocked: tuple[float, MailConfig] | None = None
        self._delivered: set[int] = set()     # sent, but not yet marked in the store
        self.last_error = ""
        self.last_sent = ""
        self.pending = 0

    # ── settings and state ──────────────────────────────────────────────────

    def _config(self) -> MailConfig | None:
        try:
            return load_config(self.path)
        except ConfigError:
            return None

    def status(self) -> dict:
        """What the alerts page shows.  No password, no addresses."""
        try:
            config, problem = load_config(self.path), ""
        except ConfigError as exc:
            config, problem = None, str(exc)
        return {
            "configured": config is not None,
            "problem": problem,
            "recipients": len(config.recipients) if config else 0,
            "pending": self.pending,
            "last_sent": self.last_sent,
            "last_error": self.last_error,
        }

    # ── bus -> outbox ───────────────────────────────────────────────────────

    def _item(self, payload: dict, kind: str) -> dict:
        item = {
            "kind": kind,
            "incident_id": str(payload.get("incident_id", "")),
            "root": payload.get("root_device") or "",
            "affected": list(payload.get("affected") or []),
            "summary": payload.get("summary") or "",
            "ts": payload.get("ts") or datetime.now(timezone.utc).isoformat(),
        }
        if kind == "incident_closed":
            item["note"] = payload.get("summary") or ""      # set for a manual close
        try:                                                 # a close event is brief
            stored = self._store.get_incident(UUID(item["incident_id"]))
        except ValueError:
            stored = None
        if stored is not None:
            item["root"] = item["root"] or stored.root_device_id or ""
            item["affected"] = item["affected"] or list(stored.affected)
            item["summary"] = item["summary"] or stored.summary
        return item

    def accept(self, kind: str, payload: dict) -> bool:
        """Queue one bus event if it should be mailed."""
        if kind not in ("incident_opened", "incident_closed"):
            return False
        if str(payload.get("reason", "")).startswith("superseded"):
            return False      # merged into a bigger incident, which has its own mail
        config = self._config()
        if config is None:
            return False
        item = self._item(payload, kind)
        if not config.include_sample_floors and self._own_devices is not None:
            devices = set(item["affected"]) | {item["root"]}
            if not devices & self._own_devices():
                return False
        self._store.outbox_add(OUTBOX_KIND, item)
        self.pending += 1
        return True

    def notice(self, kind: str, params: dict) -> bool:
        """Queue a ticket or approval notice (blocking).  False when mail is not set up."""
        if self._config() is None:
            return False
        self._store.outbox_add(OUTBOX_KIND, {
            "kind": "work_notice", "notice": kind, "params": params,
            "ts": datetime.now(timezone.utc).isoformat()})
        self.pending += 1
        return True

    # ── outbox -> SMTP ──────────────────────────────────────────────────────

    def flush_once(self) -> bool:
        """Send what is due (blocking).  True when a message went out."""
        if self._delivered:
            self._store.outbox_mark_sent(sorted(self._delivered))
            self._delivered.clear()
        self.pending = self._store.outbox_pending(OUTBOX_KIND)
        config = self._config()
        if config is None or not self.pending:
            return False
        now = self._clock()
        if self._blocked and now < self._blocked[0] and self._blocked[1] == config:
            return False
        if now - self._last_attempt < MIN_INTERVAL_SEC:
            return False
        rows = self._store.outbox_due(OUTBOX_KIND, BATCH_MAX)
        old = [r for r in rows if now - r["created_at"].timestamp() > MAX_AGE_SEC]
        if old:
            log.warning("mail: %d alert(s) older than two days dropped", len(old))
            self._store.outbox_mark_sent([r["id"] for r in old])
            rows = [r for r in rows if r not in old]
        if not rows or now - min(r["created_at"].timestamp() for r in rows) < SETTLE_SEC:
            return False

        self._last_attempt = now
        ids = [r["id"] for r in rows]
        message = compose(config, [r["payload"] for r in rows],
                          self.pending - len(old) - len(rows))
        error = self._send(config, message)
        if error:
            self.last_error = error
            attempts = max(r["attempts"] for r in rows)
            self._store.outbox_retry(ids, RETRY_DELAYS[min(attempts, len(RETRY_DELAYS) - 1)])
            if error == "auth_failed":
                self._blocked = (now + AUTH_PAUSE_SEC, config)
            return False
        self.last_error, self._blocked = "", None
        self.last_sent = datetime.now(timezone.utc).isoformat()
        self._delivered.update(ids)
        self._store.outbox_mark_sent(ids)
        self._delivered.clear()
        self.pending = self._store.outbox_pending(OUTBOX_KIND)
        return True

    def send_test(self) -> str:
        """Send a test message now (blocking).  "" = sent, otherwise a code."""
        try:
            config = load_config(self.path)
        except ConfigError:
            return "config_invalid"
        if config is None:
            return "not_configured"
        now = self._clock()
        if now - self._last_test < TEST_INTERVAL_SEC:
            return "too_soon"
        self._last_test = now
        text = _TEXT[config.language]
        error = self._send(config, _message(
            config, text["test_subject"], f"{text['test_body']}\n\n{text['footer']}\n"))
        self.last_error = error
        if not error:
            self._blocked = None
            self.last_sent = datetime.now(timezone.utc).isoformat()
        return error

    # ── tasks ───────────────────────────────────────────────────────────────

    def start(self) -> list[asyncio.Task]:
        """Subscribe now (so nothing published afterwards is missed) and run."""
        queue = self._bus.subscribe()
        self._tasks = [asyncio.create_task(self._consume(queue), name="mail-collect"),
                       asyncio.create_task(self._deliver_loop(), name="mail-send")]
        return self._tasks

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []

    async def _consume(self, queue: asyncio.Queue) -> None:
        try:
            while True:
                event = await queue.get()
                try:
                    if event.kind in ("incident_opened", "incident_closed"):
                        await asyncio.to_thread(self.accept, event.kind, dict(event.payload))
                except Exception:  # noqa: BLE001 - one bad event must not stop alerts
                    log.exception("mail: alert could not be queued")
        finally:
            self._bus.unsubscribe(queue)

    async def _deliver_loop(self) -> None:
        failing = False
        while True:
            try:
                await asyncio.to_thread(self.flush_once)
                failing = False
            except Exception:  # noqa: BLE001 - e.g. the database is unreachable
                if not failing:
                    log.exception("mail: outbox cannot be processed; will keep trying")
                failing = True
            await asyncio.sleep(POLL_SEC)
