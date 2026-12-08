class CalendarSim:
    def __init__(self, events: list[dict] | None = None) -> None:
        self._events = events or []
        self.inserted: list[tuple] = []

    def events(self, calendar_id, start, end, credential):
        return list(self._events)

    def insert(self, calendar_id, title, start, end, attendees, credential):
        self.inserted.append((calendar_id, title, start, end, attendees))
        return f"evt-{len(self.inserted)}"
