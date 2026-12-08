"""Backup heartbeat (T-45): each backup job reports when it ran, how big the result was and whether it worked; this module says what is wrong.
It judges only what it was told: a job that never reports is "silent", not "fine".  Findings: silent / late / failed / size_odd, and restore_test_overdue
when nobody has proved a restore recently.  In memory here; the PostgreSQL tables `fm_backup_heartbeat` and `fm_restore_test` are not built."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from statistics import median

HISTORY = 10                     # sizes of the last runs that make the "usual" size
SIZE_LOW, SIZE_HIGH = 0.5, 2.0   # outside half..double of the usual size is odd
MIN_RUNS_FOR_SIZE = 3


class HeartbeatError(ValueError):
    pass


@dataclass(frozen=True)
class Job:
    name: str
    every: timedelta             # how often it should run
    grace: timedelta = timedelta(hours=2)


class Heartbeats:
    def __init__(self, jobs: list[Job], *, restore_test_every: timedelta = timedelta(days=90)) -> None:
        if not jobs or len({j.name for j in jobs}) != len(jobs) or any(j.every <= timedelta(0) for j in jobs):
            raise HeartbeatError("jobs_bad")
        self._jobs = {j.name: j for j in jobs}
        self._runs: dict[str, list[tuple[datetime, int, bool]]] = {j.name: [] for j in jobs}
        self._restore_tests: list[tuple[datetime, bool]] = []
        self.restore_test_every = restore_test_every

    def report(self, name: object, at: datetime, size: object, ok: object) -> None:
        if name not in self._jobs:
            raise HeartbeatError("unknown_job")                     # a report from a job nobody listed is refused, not added
        if not isinstance(at, datetime) or at.tzinfo is None or isinstance(size, bool) or not isinstance(size, int) or size < 0 or not isinstance(ok, bool):
            raise HeartbeatError("report_bad")
        self._runs[name].append((at, size, ok))
        self._runs[name] = self._runs[name][-50:]

    def restore_test(self, at: datetime, passed: bool) -> None:
        if not isinstance(at, datetime) or at.tzinfo is None or not isinstance(passed, bool):
            raise HeartbeatError("report_bad")
        self._restore_tests.append((at, passed))

    def findings(self, now: datetime) -> list[dict]:
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        out: list[dict] = []
        for name, job in self._jobs.items():
            runs = self._runs[name]
            if not runs:
                out.append({"job": name, "kind": "silent", "why": "never reported"})
                continue
            last_at, last_size, last_ok = max(runs, key=lambda r: r[0])
            if now - last_at > job.every + job.grace:
                out.append({"job": name, "kind": "late", "since": last_at.isoformat(), "hours": round((now - last_at).total_seconds() / 3600, 1)})
            if not last_ok:
                out.append({"job": name, "kind": "failed", "at": last_at.isoformat()})
            earlier = [s for _, s, ok in sorted(runs, key=lambda r: r[0])[:-1] if ok][-HISTORY:]
            if last_ok and len(earlier) >= MIN_RUNS_FOR_SIZE:
                usual = median(earlier)
                if usual > 0 and not SIZE_LOW * usual <= last_size <= SIZE_HIGH * usual:
                    out.append({"job": name, "kind": "size_odd", "usual": int(usual), "last": last_size})
                elif usual == 0 and last_size > 0:
                    out.append({"job": name, "kind": "size_odd", "usual": 0, "last": last_size})
        good = [t for t, passed in self._restore_tests if passed]
        if not good or now - max(good) > self.restore_test_every:
            out.append({"job": "(all)", "kind": "restore_test_overdue", "last_good": max(good).isoformat() if good else None})
        return out
