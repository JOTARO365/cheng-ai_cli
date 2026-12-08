"""Alert dispatcher — sends an alert out via the configured channels.

This is the `on_alert` callback for the Rule Engine.  Alerts are the ONLY outbound traffic allowed, and each channel is OPT-IN: it fires only if its
settings are present in .env.  With the default empty config NOTHING is sent (it just logs).  A channel that fails never stops the others or the loop.

Channels (T-66):
  teams   a Teams *Workflows* webhook, posted an Adaptive Card.  The old Office 365 connector (MessageCard) is being retired and Workflows does not take
          that format in full, so it is not used.
  line    the LINE Messaging API push message (needs a LINE Official Account: channel access token + the id to push to).  LINE Notify ended on
          2025-03-31; ALERT_LINE_TOKEN is ignored and a warning says so.  The free message allowance depends on the plan and was not checked here.
  email   SMTP with STARTTLS (or SSL), login, sender and recipients from settings — nothing hard-coded.  `none` security is refused unless the host is this computer.
  gchat   a Google Chat incoming webhook (Workspace).
Every message is cleaned of the configured secrets and of anything that looks like a password or token before it leaves.  Webhook addresses must be https.
NOT tested against any real service: only against a pretend HTTP and a pretend SMTP.  Whether it works for real is for the owner to check with their own accounts.
"""
from __future__ import annotations

import logging
import re
import smtplib
import ssl
from email.message import EmailMessage
from typing import Any, Callable
from urllib.parse import urlsplit

import requests

from engine.rules import Decision

log = logging.getLogger(__name__)
TIMEOUT = 8
LINE_PUSH = "https://api.line.me/v2/bot/message/push"
LINE_MAX = 4900                                   # a LINE text message holds up to 5000 characters
_SECRETISH = re.compile(r"(?i)(?<![A-Za-z0-9])(password|passwd|pwd|pw|passcode|token|secret|api[_-]?key|authorization|รหัสผ่าน|รหัส)(?![A-Za-z0-9])([\"']?\s*[:=]\s*|\s+is\s+|คือ\s*)(\"[^\"]{1,200}\"|'[^']{1,200}'|(?:bearer\s+)?\S+)")
_BEARER = re.compile(r"(?i)\bbearer(?:\s+|\s*[:=]\s*)[A-Za-z0-9._~+/=-]{6,}")
_AUTHZ = re.compile(r"(?i)(?<![A-Za-z0-9])(authorization\s*[:=]\s*)(?:basic|bearer|token|digest|negotiate|apikey)\s+[^\r\n]{4,300}")   # a scheme word counts only after "Authorization"
_USERINFO = re.compile(r"(?i)\b([a-z][a-z0-9+.-]{1,12}://)[^\s/@:]+:[^\s/@]+@")
_LONGKEY = re.compile(r"\b(?:AKIA[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9]{30,}|sk-[A-Za-z0-9_-]{20,}|xox[abprs]-[A-Za-z0-9-]{10,}|eyJ[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,})\b")
_LOCAL = {"localhost", "127.0.0.1", "::1"}


class AlertDispatcher:
    def __init__(self, cfg: Any, *, post: Callable[..., Any] | None = None, smtp_factory: Callable[..., Any] | None = None) -> None:
        self.cfg = cfg
        self._post = post or requests.post
        self._smtp = smtp_factory or smtplib.SMTP
        self._smtp_ssl = smtp_factory or smtplib.SMTP_SSL
        if self._g("alert_line_token"):
            log.warning("ALERT_LINE_TOKEN is for LINE Notify, which ended on 2025-03-31: it is ignored. Use ALERT_LINE_CHANNEL_TOKEN + ALERT_LINE_TO (Messaging API).")

    def _g(self, name: str) -> Any:
        return getattr(self.cfg, name, None) or None

    # ---- which channels are on --------------------------------------------
    def channels(self) -> list[str]:
        out = []
        if self._g("alert_teams_webhook"):
            out.append("teams")
        if self._g("alert_line_channel_token") and self._g("alert_line_to"):
            out.append("line")
        if self._g("alert_email_smtp") and self._g("alert_email_to"):
            out.append("email")
        if self._g("alert_gchat_webhook"):
            out.append("gchat")
        return out

    def dispatch(self, decision: Decision, signal: dict[str, Any]) -> list[str]:
        """on_alert callback: format + send to every configured channel. Returns the
        channels actually delivered to (empty = none configured → logged only)."""
        title, body = self._clean(*self._format(decision, signal))
        senders = {"teams": self._teams, "line": self._line, "email": self._email, "gchat": self._gchat}
        sent = [name for name in self.channels() if self._safe(senders[name], title, body)]
        if not sent:
            log.info("ALERT (no channel delivered, logged only): %s — %s", title, body)
        else:
            log.info("ALERT delivered via %s: %s", ", ".join(sent), title)
        return sent

    # ---- formatting -------------------------------------------------------
    @staticmethod
    def _format(decision: Decision, signal: dict[str, Any]) -> tuple[str, str]:
        host = signal.get("host", "?")
        extra = " ".join(f"{k}={v}" for k, v in signal.items()
                         if k not in ("kind", "host", "when"))
        title = f"[{decision.severity.upper()}] {signal.get('kind')} @ {host}"
        body = decision.reason + (f"  ({extra})" if extra else "")
        return title, body

    def _secrets(self) -> list[str]:
        names = ("alert_teams_webhook", "alert_line_token", "alert_line_channel_token", "alert_gchat_webhook", "alert_email_password", "alert_email_user", "api_key", "ldap_bind_pass")
        return [str(v) for v in (self._g(n) for n in names) if v and len(str(v)) >= 4]

    def _clean(self, title: str, body: str) -> tuple[str, str]:
        """Nothing that was configured as a secret, and nothing that looks like one, leaves in a message."""
        def one(text: str) -> str:
            for secret in self._secrets():
                text = text.replace(secret, "[secret]")
            text = _AUTHZ.sub(lambda m: m.group(1) + "[secret]", text)
            text = _BEARER.sub("Bearer [secret]", text)                      # first, so "Authorization: Basic xxx" is hidden whole
            text = _SECRETISH.sub(lambda m: f"{m.group(1)}{m.group(2)}[secret]", text)
            text = _USERINFO.sub(lambda m: f"{m.group(1)}[secret]@", text)
            return _LONGKEY.sub("[secret]", text)
        return one(title), one(body)

    @staticmethod
    def _safe(fn, *a) -> bool:
        try:
            fn(*a)
            return True
        except Exception as exc:  # never let a channel break the loop; log the kind, not what it held (a URL may carry a key)
            log.error("alert channel failed: %s", type(exc).__name__)
            return False

    # ---- channels (only called when configured) --------------------------
    @staticmethod
    def _https(url: str) -> str:
        parts = urlsplit(url)
        if parts.scheme != "https" or not parts.hostname or parts.username is not None:
            raise ValueError("webhook must be an https address")
        return url

    def _teams(self, title: str, body: str) -> None:
        card = {"type": "AdaptiveCard", "$schema": "http://adaptivecards.io/schemas/adaptive-card.json", "version": "1.4",
                "body": [{"type": "TextBlock", "text": title, "weight": "Bolder", "size": "Medium", "wrap": True},
                         {"type": "TextBlock", "text": body, "wrap": True}]}
        payload = {"type": "message", "attachments": [{"contentType": "application/vnd.microsoft.card.adaptive", "contentUrl": None, "content": card}]}
        self._post(self._https(self.cfg.alert_teams_webhook), json=payload, timeout=TIMEOUT).raise_for_status()

    def _line(self, title: str, body: str) -> None:
        text = f"{title}\n{body}"[:LINE_MAX]
        self._post(LINE_PUSH, headers={"Authorization": f"Bearer {self.cfg.alert_line_channel_token}", "Content-Type": "application/json"},
                   json={"to": self.cfg.alert_line_to, "messages": [{"type": "text", "text": text}]}, timeout=TIMEOUT).raise_for_status()

    def _gchat(self, title: str, body: str) -> None:
        self._post(self._https(self.cfg.alert_gchat_webhook), json={"text": f"*{title}*\n{body}"}, timeout=TIMEOUT).raise_for_status()

    def _email(self, title: str, body: str) -> None:
        host, _, port_text = str(self.cfg.alert_email_smtp).partition(":")
        security = (self._g("alert_email_security") or "starttls").lower()
        if security not in ("starttls", "ssl", "none") or (security == "none" and host not in _LOCAL):
            raise ValueError("unsafe or unknown SMTP security")           # no login or message over a plain connection to another computer
        recipients = [r.strip() for r in str(self.cfg.alert_email_to).split(",") if r.strip()]
        if not recipients or any(any(c in r for c in "\r\n<>\"") for r in recipients):
            raise ValueError("bad recipients")
        sender = self._g("alert_email_from") or self._g("alert_email_user")
        if not sender or any(c in sender for c in "\r\n"):
            raise ValueError("no sender")
        msg = EmailMessage()
        msg["Subject"] = title.replace("\r", " ").replace("\n", " ")[:200]
        msg["From"], msg["To"] = sender, ", ".join(recipients)
        msg.set_content(body)
        port = int(port_text) if port_text else (465 if security == "ssl" else 587 if security == "starttls" else 25)
        if security == "ssl":
            server = self._smtp_ssl(host, port, timeout=TIMEOUT, context=ssl.create_default_context())
        else:
            server = self._smtp(host, port, timeout=TIMEOUT)
        with server as s:
            if security == "starttls":
                s.starttls(context=ssl.create_default_context())            # certificate and host name are checked
            if self._g("alert_email_user") and self._g("alert_email_password"):
                s.login(self.cfg.alert_email_user, self.cfg.alert_email_password)
            s.send_message(msg, to_addrs=recipients)
