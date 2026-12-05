"""Keep the system running: start it, start it again when it stops, stop it when asked.

The system (``python -m floormon.launch``) stops by itself when one of its parts dies, or cannot start
when the database is not up yet.  The supervisor starts it again after a wait that grows (5 s, 10 s, 30 s,
1 min, 2 min, then 5 min) and goes back to the short wait once a run has lasted two minutes.  It never
gives up: a computer that starts before its database should come right as soon as the database does.

Nothing here knows about Windows; ``spawn`` makes the child and ``stop`` is an event, so it is tested
with a clock and children that are only pretend.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable, Protocol

BACKOFF = (5.0, 10.0, 30.0, 60.0, 120.0, 300.0)
HEALTHY_SEC = 120.0
STOP_GRACE_SEC = 20.0
TICK_SEC = 1.0

log = logging.getLogger(__name__)


class Child(Protocol):
    def poll(self) -> int | None: ...
    def stop(self, grace: float) -> None: ...


class Supervisor:
    def __init__(self, spawn: Callable[[], Child], *, clock: Callable[[], float] = time.monotonic,
                 backoff: tuple[float, ...] = BACKOFF, healthy: float = HEALTHY_SEC, tick: float = TICK_SEC,
                 grace: float = STOP_GRACE_SEC, say: Callable[[str], Any] = lambda text: log.info("%s", text),
                 guard: Any = None) -> None:
        self._spawn = spawn
        self._clock = clock
        self._backoff = backoff
        self._healthy = healthy
        self._tick = tick
        self._grace = grace
        self._say = say
        self._guard = guard          # floormon.update.apply.UpdateGuard, or nothing
        self.starts = 0

    def _delay(self, failures: int) -> float:
        return self._backoff[min(max(failures, 1) - 1, len(self._backoff) - 1)]

    def run(self, stop: threading.Event) -> None:
        """Returns when *stop* is set, after the child has been stopped."""
        failures = 0
        if self._guard:
            self._guard.start()                                  # an update that did not finish is undone first
        while not stop.is_set():
            try:
                child = self._spawn()
            except Exception as exc:  # noqa: BLE001 - the kind of failure, never what it held
                failures += 1
                delay = self._delay(failures)
                self._say(f"cannot start ({type(exc).__name__}); trying again in {delay:g} s")
                stop.wait(delay)
                continue
            self.starts += 1
            started = self._clock()
            self._say(f"started (start number {self.starts})")
            confirmed = False
            restart = False
            while not stop.is_set() and child.poll() is None:
                stop.wait(self._tick)
                if self._guard and not stop.is_set():
                    if not confirmed and self._clock() - started >= self._healthy:
                        confirmed = True
                        self._guard.healthy()                    # ran well long enough: a pending update is kept
                    if self._guard.restart_wanted():
                        restart = True
                        break
            if restart and not stop.is_set():
                child.stop(self._grace)
                self._say("restarting after an update")
                failures = 0
                continue
            if stop.is_set():
                child.stop(self._grace)
                self._say("stopped on request")
                return
            ran = self._clock() - started
            failures = 1 if ran >= self._healthy else failures + 1       # a long run starts the waits over
            if self._guard and self._guard.crashed():
                self._say("the system kept stopping after an update; the update was undone")
                failures = 1
            delay = self._delay(failures)
            self._say(f"stopped by itself (exit {child.poll()}) after {ran:.0f} s; starting again in {delay:g} s")
            stop.wait(delay)
        self._say("stopped on request")
