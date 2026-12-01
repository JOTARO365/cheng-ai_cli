"""
tests/floormon/test_irc_lang.py
-------------------------------
IRC bot sentences follow FM_ALERT_LANG (T-09d).

Run:
    .venv/Scripts/python.exe -m pytest tests/floormon/test_irc_lang.py -q
"""

from __future__ import annotations

import asyncio
import re
import string

import pytest

from floormon.irc import bot as bot_mod
from floormon.irc.bot import IncidentEvent, IRCBot

THAI_RE = re.compile(r"[฀-๿]")


def _fields(template: str) -> set[str]:
    return {name for _, name, _, _ in string.Formatter().parse(template) if name}


def test_both_languages_have_same_keys_and_placeholders():
    th, en = bot_mod._MESSAGES["th"], bot_mod._MESSAGES["en"]
    assert set(th) == set(en)
    for key in th:
        assert _fields(th[key]) == _fields(en[key]), key


@pytest.mark.parametrize("value", [None, "th", "xx", ""])
def test_thai_is_default_and_fallback(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("FM_ALERT_LANG", raising=False)
    else:
        monkeypatch.setenv("FM_ALERT_LANG", value)
    assert THAI_RE.search(bot_mod._msg("resolved"))


def test_english(monkeypatch):
    monkeypatch.setenv("FM_ALERT_LANG", " EN ")
    assert bot_mod._msg("resolved") == "resolved"


def _posted(event: IncidentEvent) -> str:
    """Return the text post_incident() would send to #alerts."""
    sent: list[tuple[str, str]] = []

    async def _capture(target: str, text: str) -> None:
        sent.append((target, text))

    bot = IRCBot()
    bot._privmsg = _capture  # type: ignore[method-assign]
    asyncio.run(bot.post_incident(event))
    assert [target for target, _ in sent] == ["#alerts"]
    return sent[0][1]


def test_incident_text_keeps_data_unchanged(monkeypatch):
    monkeypatch.setenv("FM_ALERT_LANG", "th")
    text = _posted(IncidentEvent(
        kind="incident_opened",
        incident_id="INC-7",
        probable_cause="{braces} in data",
        affected=[f"dev-{n}" for n in range(7)],
    ))
    assert text.startswith("[INCIDENT INC-7] ")
    assert "{braces} in data" in text
    assert "dev-4" in text and "dev-5" not in text
    assert THAI_RE.search(text)


def test_incident_text_english(monkeypatch):
    monkeypatch.setenv("FM_ALERT_LANG", "en")
    text = _posted(IncidentEvent(kind="incident_updated", incident_id="INC-7"))
    assert text == "[INCIDENT INC-7] Updated — status: unknown"
