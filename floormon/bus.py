"""floormon/bus.py — in-process async event bus with bounded queues.

Design (AF §5.25 ญ backpressure):
- Publish is non-blocking: each subscriber gets its own bounded asyncio.Queue.
- If a subscriber's queue is full (slow consumer), it is marked slow and removed
  from the subscriber list.  The WS hub layer is responsible for detecting the
  removal and disconnecting the corresponding WebSocket client.

Usage:
    bus = Bus()
    q   = bus.subscribe()           # returns a new Queue
    ...
    bus.unsubscribe(q)              # clean up when WS closes
    await bus.publish(Event("status_changed", {...}))
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger(__name__)

# Default bounded queue depth per subscriber.
# WHY 500: at 1 event/s per device, 200-device floor = 200 events/s max;
# 500 gives ~2.5 s of burst before a slow client is cut.
_DEFAULT_MAXSIZE = 500


@dataclass
class Event:
    """One message on the bus."""
    kind: str
    payload: dict[str, Any] = field(default_factory=dict)


class Bus:
    """Async pub/sub bus.  Thread-unsafe — use from a single asyncio event loop."""

    def __init__(self, maxsize: int = _DEFAULT_MAXSIZE) -> None:
        self._maxsize = maxsize
        # WHY list not set: order is irrelevant but list avoids import of weakref;
        # subscriber count is small (1 queue per WS connection, typically <50).
        self._subscribers: list[asyncio.Queue[Event]] = []

    # ── subscription lifecycle ───────────────────────────────────────────────

    def subscribe(self) -> asyncio.Queue[Event]:
        """Return a new bounded queue; caller must call unsubscribe when done."""
        q: asyncio.Queue[Event] = asyncio.Queue(maxsize=self._maxsize)
        self._subscribers.append(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[Event]) -> None:
        """Remove a subscriber queue (safe no-op if already removed)."""
        try:
            self._subscribers.remove(q)
        except ValueError:
            pass  # already removed (e.g. evicted by backpressure)

    # ── publishing ───────────────────────────────────────────────────────────

    async def publish(self, event: Event) -> int:
        """Broadcast event to all subscribers.

        Returns the number of subscribers that received the event.
        Slow subscribers (full queue) are removed; the caller (WS hub) must
        detect that its queue was removed and disconnect the client.
        """
        slow: list[asyncio.Queue[Event]] = []
        delivered = 0
        for q in list(self._subscribers):
            try:
                q.put_nowait(event)
                delivered += 1
            except asyncio.QueueFull:
                log.warning(
                    "bus: subscriber queue full (maxsize=%d) — evicting slow consumer",
                    self._maxsize,
                )
                slow.append(q)
        for q in slow:
            self.unsubscribe(q)
        return delivered

    # ── introspection ────────────────────────────────────────────────────────

    @property
    def subscriber_count(self) -> int:
        return len(self._subscribers)
