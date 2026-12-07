"""The supervisor (T-39): on each tick it looks at the events it was given and calls the model only for those that need a decision, within a
budget per day.  When the model cannot be reached it goes on without it (rules and alerts are not its business) and tells IT once.  It is a
loop that a service runs; it holds no state that a restart cannot recover, because every run is in the store."""
from __future__ import annotations

import time
from typing import Any, Callable

from floormon.orchestrator.machine import Orchestrator, OrchestratorError
from floormon.orchestrator.states import State, TERMINAL

DAY = 86400.0


def default_needs_decision(event: dict) -> bool:
    return bool(event.get("needs_ai")) or event.get("priority") in ("high", "urgent")


class Supervisor:
    def __init__(self, orch: Orchestrator, provider: Any, store: Any, *, needs_decision: Callable[[dict], bool] = default_needs_decision,
                 max_runs_per_day: int = 50, max_tokens_per_day: int = 200_000, now: Callable[[], float] = time.time,
                 notify: Callable[..., None] = lambda event, **f: None, heartbeat: Callable[[dict], None] = lambda h: None) -> None:
        self._orch, self._provider, self._store, self._needs = orch, provider, store, needs_decision
        self._max_runs, self._max_tokens, self._now, self._notify, self._heartbeat = max_runs_per_day, max_tokens_per_day, now, notify, heartbeat
        self._day, self._runs_today, self._told_degraded, self._told_budget, self._last_tick = self._today(), 0, False, False, 0.0
        self.errors = 0

    def _today(self) -> int:
        return int(self._now() // DAY)

    def _roll(self) -> None:
        if self._today() != self._day:
            self._day, self._runs_today, self._told_budget = self._today(), 0, False

    def _tokens_today(self) -> int:
        total = 0
        for run_id in self._store.all_ids():
            run = self._store.load(run_id)
            if run and int(run["started"] // DAY) == self._day:
                total += run["tokens"]
        return total

    def _healthy(self) -> bool:
        try:
            return bool(self._provider.health())
        except Exception:  # noqa: BLE001 - a health check that raises means "not healthy"
            return False

    def tick(self, events: list[dict]) -> dict:
        self._roll()
        out = {"started": 0, "skipped_rules_only": 0, "skipped_degraded": 0, "skipped_budget": 0, "polled": 0, "errors": 0}
        healthy = self._healthy()
        was_degraded = {r for r in self._store.all_ids() if (self._store.load(r) or {}).get("state") == State.DEGRADED.value}      # before this tick's own failures
        if not healthy and not self._told_degraded:
            self._told_degraded = True
            self._notify("supervisor_degraded")
        if healthy and self._told_degraded:
            self._told_degraded = False
            self._notify("supervisor_recovered")
        for event in events:
            try:
                if not self._needs(event):
                    out["skipped_rules_only"] += 1
                    continue
                if not healthy:
                    out["skipped_degraded"] += 1
                    continue
                if self._runs_today >= self._max_runs or self._tokens_today() >= self._max_tokens:
                    out["skipped_budget"] += 1
                    if not self._told_budget:
                        self._told_budget = True
                        self._notify("supervisor_day_budget_used")
                    continue
                if self._store.find_by_event(event.get("event_id", "")) is None:
                    self._runs_today += 1
                self._orch.run_until_wait(self._orch.start(event))
                out["started"] += 1
            except OrchestratorError:
                out["errors"] += 1
                self.errors += 1
            except Exception:  # noqa: BLE001 - one bad event must not stop the loop
                out["errors"] += 1
                self.errors += 1
                self._notify("supervisor_event_failed")
        out["polled"] = self._poll(healthy, was_degraded)
        self._last_tick = self._now()
        self._heartbeat(self.health())
        return out

    def _poll(self, healthy: bool, was_degraded: set[str]) -> int:
        """Runs that wait for an approval are looked at again; runs that were degraded are tried again when the model is back."""
        polled = 0
        for run_id in self._store.all_ids():
            try:
                state = State(self._store.load(run_id)["state"])
                if state is State.AWAITING_APPROVAL:
                    self._orch.run_until_wait(run_id)
                    polled += 1
                elif state is State.DEGRADED and run_id in was_degraded and healthy and self._runs_today < self._max_runs:
                    self._orch.retry_degraded(run_id)
                    self._orch.run_until_wait(run_id)
                    polled += 1
            except Exception:  # noqa: BLE001
                self.errors += 1
        return polled

    def health(self) -> dict:
        counts: dict[str, int] = {}
        for run_id in self._store.all_ids():
            run = self._store.load(run_id)
            if run:
                counts[run["state"]] = counts.get(run["state"], 0) + 1
        return {"mode": "degraded" if self._told_degraded else "normal", "last_tick": self._last_tick, "runs": counts, "runs_today": self._runs_today,
                "tokens_today": self._tokens_today(), "errors": self.errors, "open": sum(n for s, n in counts.items() if State(s) not in TERMINAL)}
