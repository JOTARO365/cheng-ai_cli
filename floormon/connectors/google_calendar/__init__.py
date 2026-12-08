"""Google Calendar connector (T-57).  Scope: calendar.readonly for `read_oncall`; `create_event` needs `calendar.events` and stays an approved write.
A Meet link is NOT made here: whether it can be done with the least scope has not been checked (it needs conferenceData), so it is left out rather than guessed.
Event titles and descriptions are data: they are cut to a length and returned as text, and they mark the run as having read untrusted text."""
from __future__ import annotations

import re
from typing import Any, Protocol

from floormon.connectors.core.spec import ActionSpec, Connector, ConnectorError

SCOPE_READ = "https://www.googleapis.com/auth/calendar.readonly"
SCOPE_WRITE = "https://www.googleapis.com/auth/calendar.events"
_WHEN = re.compile(r"20\d\d-\d\d-\d\dT\d\d:\d\d(:\d\d)?(Z|[+-]\d\d:\d\d)")
TITLE_MAX = 120


class Backend(Protocol):
    def events(self, calendar_id: str, start: str, end: str, credential: str) -> list[dict]: ...
    def insert(self, calendar_id: str, title: str, start: str, end: str, attendees: list[str], credential: str) -> str: ...


class CalendarConnector(Connector):
    def __init__(self, backend: Backend, calendars: frozenset[str], attendee_domains: frozenset[str]) -> None:
        super().__init__("google_calendar", {
            "read_oncall": ActionSpec("read_oncall", "read", reads_private=True, args=frozenset({"calendar", "start", "end"})),
            "create_event": ActionSpec("create_event", "write", args=frozenset({"calendar", "title", "start", "end", "attendees"})),
        })
        self._b, self._cals, self._domains = backend, calendars, attendee_domains

    def run(self, action: str, args: dict[str, Any], credential: str) -> Any:
        cal = args.get("calendar")
        if cal not in self._cals:
            raise ConnectorError("calendar_not_listed")
        start, end = args.get("start"), args.get("end")
        if not (isinstance(start, str) and isinstance(end, str) and _WHEN.fullmatch(start) and _WHEN.fullmatch(end)) or start >= end:
            raise ConnectorError("bad_time")
        if action == "read_oncall":
            return {"events": [{"title": str(e.get("title", ""))[:TITLE_MAX], "start": str(e.get("start", "")), "end": str(e.get("end", "")),
                                "who": [str(a)[:80] for a in e.get("attendees", [])[:10]]} for e in self._b.events(cal, start, end, credential)[:100]], "as": "data"}
        title, attendees = args.get("title"), args.get("attendees", [])
        if not isinstance(title, str) or not title.strip() or len(title) > TITLE_MAX or not isinstance(attendees, list) or len(attendees) > 20:
            raise ConnectorError("bad_event")
        for a in attendees:                                                     # attendees are invited by mail from Google: only our own domains
            if not isinstance(a, str) or "@" not in a or a.rsplit("@", 1)[1].lower() not in self._domains:
                raise ConnectorError("attendee_outside_domain")
        return {"event_id": self._b.insert(cal, title.strip(), start, end, list(attendees), credential)}
