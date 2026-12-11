"""What the scan looks at, as facts the system reads itself.

Each fact has a label (S1, F1...), a code with fixed words, how serious it is (None: only
context), where it is for the people here, and a line for the AI.  The line is built from
fixed words and numbers only: no names, addresses, file names or file contents ever go
into it, so there is nothing to mask afterwards.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Any, Callable, Mapping

log = logging.getLogger(__name__)

SCOPES = ("settings", "files", "code")      # code is read by floormon.secscan.code
ADMIN_ROLES = ("owner", "it_admin", "admin")
IDLE_DAYS = 90
FACTS_MAX = 80
ACCOUNT_CODES = ("initial_password", "idle_admin")     # about people: owner and IT admin only
_WORD = re.compile(r"[^a-z0-9_,]")


class Partial(Exception):
    """Part of this could not be looked at; *facts* is what was."""

    def __init__(self, facts: list[dict]) -> None:
        super().__init__("partial")
        self.facts = facts


def _word(value: object) -> str:
    """Only our own short codes get through to the AI."""
    return _WORD.sub("", str(value).lower())[:60]


def _fact(scope: str, code: str, severity: str | None, where: str, line: str,
          detail: str = "") -> dict:
    return {"scope": scope, "code": code, "severity": severity, "where": where[:160],
            "detail": detail, "line": line}


def _accounts(users: list[dict], now: datetime) -> list[dict]:
    out = []
    for user in users:
        if user.get("status") != "active" or user.get("role") not in ADMIN_ROLES:
            continue
        who, role = str(user.get("username", "")), _word(user.get("role"))
        if user.get("must_change"):
            out.append(_fact("settings", "initial_password", "high", who,
                             f"an account with role {role} still has its first password"))
        last = user.get("last_login") or ""
        try:
            idle = (now - datetime.fromisoformat(last)).days if last else None
        except (TypeError, ValueError):
            idle = None
        if idle is not None and idle > IDLE_DAYS:
            out.append(_fact("settings", "idle_admin", "medium", who,
                             f"an account with role {role} has not signed in for {idle} days"))
    return out


def _backup(judged: dict) -> list[dict]:
    state = judged.get("state")
    if state not in ("bad", "warn"):
        return []
    problems = ",".join(_word(p) for p in judged.get("problems", []))
    return [_fact("settings", "backup", "high" if state == "bad" else "medium", "",
                  f"database backup check says {state}: {problems}", problems)]


def _watch(listed: dict) -> list[dict]:
    out, unseen = [], False
    for item in listed.get("items", []):
        result = item.get("result") or {}
        if result.get("state") not in ("bad", "soon"):          # checks.STATES
            unseen = unseen or result.get("state") != "ok"      # not checked yet, or the check failed
            continue
        codes = ",".join(_word(c) for c in result.get("codes", []))
        kind, state = _word(item.get("kind")), result["state"]
        out.append(_fact("settings", "watched", "high" if state == "bad" else "medium",
                         str(item.get("name", "")),
                         f"a watched item of kind {kind} is {state}: {codes}", codes))
    if unseen:
        raise Partial(out)
    return out


def _devices(report: dict | None) -> list[dict]:
    if report is None:                       # the device check was never run
        raise Partial([])
    out = []
    for found in report.get("findings", []):
        level, code = found.get("level"), _word(found.get("code"))
        severity = {"high": "high", "medium": "medium", "low": "medium"}.get(level)
        out.append(_fact("settings", "device", severity, str(found.get("subject", "")),
                         f"device check: {code} (level {_word(level)})", code))
    return out


def _door(state: dict) -> list[dict]:
    if not state.get("running"):
        return [_fact("settings", "door", None, "", "the door for staff on the local network is closed")]
    parts = state.get("parts") or {}
    open_parts = ",".join(sorted(_word(k) for k, v in parts.items() if v)) if isinstance(parts, dict) else ""
    return [_fact("settings", "door", None, "",
                  f"the door for staff on the local network is open; parts: {open_parts or 'sign-in only'}")]


def _switches(state: Mapping[str, str]) -> list[dict]:
    words = ", ".join(f"{_word(k)}={_word(v)}" for k, v in sorted(state.items()))
    return [_fact("settings", "switches", None, "", f"safety switches: {words}")]


def _files(files: list[tuple[int, dict]]) -> list[dict]:
    out = []
    for ticket, meta in files:
        where = f"#{ticket} {meta.get('name', '')}"
        kind = _word(meta.get("kind") or meta.get("ext"))
        if not meta.get("checked"):
            out.append(_fact("files", "file_unchecked", "medium", where,
                             f"an attached {kind} file was never checked"))
            continue
        for found in meta.get("findings", []):
            if found.get("severity") not in ("bad", "warn"):
                continue
            code = _word(found.get("code"))
            out.append(_fact("files", "file", "high" if found["severity"] == "bad" else "medium",
                             where, f"an attached {kind} file: {code}", code))
    return out


READERS: dict[str, tuple[str, Callable[[Any, datetime], list[dict]]]] = {
    "accounts": ("settings", _accounts),
    "backup": ("settings", lambda value, now: _backup(value)),
    "watch": ("settings", lambda value, now: _watch(value)),
    "devices": ("settings", lambda value, now: _devices(value)),
    "door": ("settings", lambda value, now: _door(value)),
    "switches": ("settings", lambda value, now: _switches(value)),
    "files": ("files", lambda value, now: _files(value)),
}


def collect(scopes: list[str], sources: Mapping[str, Callable[[], Any]],
            now: datetime | None = None) -> tuple[list[dict], list[str]]:
    """(facts, the names of what could not be read).  A source that is missing or fails is
    named, so that "nothing found" is never said about something never looked at."""
    now = now or datetime.now(timezone.utc)
    facts: list[dict] = []
    missed: list[str] = []
    for name, (scope, reader) in READERS.items():
        if scope not in scopes:
            continue
        try:
            facts += reader(sources[name](), now)
        except Partial as some:
            facts += some.facts
            missed.append(name)
        except Exception as exc:  # noqa: BLE001 - one broken part must not hide the rest
            log.warning("secscan: cannot read %s: %s", name, type(exc).__name__)
            missed.append(name)
    # the serious ones first, so that what is left out of the AI's text is context first
    facts.sort(key=lambda f: {"high": 0, "medium": 1, None: 2}[f["severity"]])
    for number, fact in enumerate(facts, 1):
        fact["ref"] = f"S{number}"
    return facts, missed


def outgoing(facts: list[dict]) -> str:
    """Exactly what is sent to the AI: at most FACTS_MAX lines.  Every finding is still
    shown to the people, however many there are."""
    return "\n".join(f"{f['ref']} [{f['severity'] or 'context'}] {f['line']}" for f in facts[:FACTS_MAX])
