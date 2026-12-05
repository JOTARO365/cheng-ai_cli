"""When a person last proved who they are in this session: at sign-in, or by typing the password again.

R2 decisions (an action approval, a change of medium risk) are accepted only from someone who did that within
the last few minutes (floormon.approvals.service.STEP_UP_SEC).  One instance is shared by the approval
requests and the changes, so typing the password once on either page counts for both.
"""
from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone
from typing import Callable

KEEP = timedelta(hours=1)


class StepUp:
    def __init__(self, clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._at: dict[str, datetime] = {}

    def record(self, session: dict) -> None:
        """The password was given again for this session, now."""
        now = self._clock()
        with self._lock:
            self._at = {k: v for k, v in self._at.items() if now - v < KEEP}
            self._at[str(session.get("session_id"))] = now

    def at(self, session: dict) -> datetime | None:
        """The later of signing in and the last time the password was given again."""
        with self._lock:
            found = [self._at.get(str(session.get("session_id")))]
        try:
            since = datetime.fromisoformat(str(session.get("since")))
            found.append(since if since.tzinfo else since.replace(tzinfo=timezone.utc))
        except ValueError:
            pass
        found = [f for f in found if f is not None]
        return max(found) if found else None
