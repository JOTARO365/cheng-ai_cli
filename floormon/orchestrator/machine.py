from __future__ import annotations

import secrets
import time
from typing import Any, Callable

from ai.providers.base import ProviderError
from floormon.orchestrator.budget import Budget, BudgetExceeded
from floormon.orchestrator.states import State, TERMINAL, TRANSITIONS
from floormon.orchestrator.store import RunStore, _EVENT
from floormon.work import triage
from floormon.work.rules import WorkError

TICKET_KEYS = ("title", "priority", "device_id", "detail")


class OrchestratorError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class Orchestrator:
    """One run = one event.  Every change of state is saved before anything else happens; a step that is already saved is never done again.
    The model is reached only through *provider* (an LLMProvider); the approval and the doer are passed in and are not decided here."""

    def __init__(self, provider: Any, store: RunStore, *, ask_approval: Callable[[str, dict], str], approval_status: Callable[[str], str],
                 execute: Callable[[str, dict], None], device_ids: Callable[[], set[str]] = lambda: set(), budget: Budget = Budget(),
                 now: Callable[[], float] = time.time, notify: Callable[..., None] = lambda event, **f: None) -> None:
        self._provider, self._store, self._budget, self._now, self._notify = provider, store, budget, now, notify
        self._ask, self._status, self._execute, self._devices = ask_approval, approval_status, execute, device_ids

    # ── runs ────────────────────────────────────────────────────────────────

    def start(self, event: dict) -> str:
        """A run for this event.  The same event id gives the same run, so an event that is delivered twice is one run."""
        event_id = event.get("event_id") if isinstance(event, dict) else None
        if not isinstance(event_id, str) or not _EVENT.fullmatch(event_id):
            raise OrchestratorError("bad_event")
        found = self._store.find_by_event(event_id)
        if found:
            return found
        ticket = {k: event.get(k, "") for k in TICKET_KEYS}
        if not isinstance(ticket["title"], str) or not ticket["title"].strip():
            raise OrchestratorError("bad_event")
        ticket["priority"] = ticket["priority"] if ticket["priority"] in ("low", "normal", "high", "urgent") else "normal"
        run = {"run_id": secrets.token_hex(8), "event_id": event_id, "ticket": ticket, "state": State.NEW.value, "steps": [], "model_calls": 0, "tokens": 0,
               "started": self._now(), "reason": "", "triage": None, "proposal": None, "approval_id": ""}
        self._store.save(run)
        return run["run_id"]

    def state(self, run_id: str) -> dict:
        run = self._load(run_id)
        return {k: run[k] for k in ("run_id", "event_id", "state", "reason", "model_calls", "tokens", "triage", "proposal", "approval_id")} | {"steps": [s["name"] for s in run["steps"]]}

    def _load(self, run_id: str) -> dict:
        run = self._store.load(run_id)
        if run is None:
            raise OrchestratorError("no_such_run")
        return run

    def _to(self, run: dict, state: State, reason: str = "", step: str = "") -> None:
        current = State(run["state"])
        if state not in TRANSITIONS[current]:
            raise OrchestratorError(f"bad_transition:{current.value}->{state.value}")
        run["state"], run["reason"] = state.value, reason
        if step:
            run["steps"].append({"name": step, "at": self._now()})
        self._store.save(run)                                               # saved before anything else happens

    # ── one step ────────────────────────────────────────────────────────────

    def advance(self, run_id: str) -> State:
        run = self._load(run_id)
        state = State(run["state"])
        if state in TERMINAL:
            return state                                                    # an approval seen twice does nothing twice
        if state is State.EXECUTING:                                        # a crash after "executing" was saved: nobody knows if it ran
            self._to(run, State.NEEDS_A_PERSON, "crashed_while_executing")
            self._notify("orchestrator_needs_a_person", run=run_id, why="crashed_while_executing")
            return State.NEEDS_A_PERSON
        if state in (State.NEW, State.TRIAGED, State.PROPOSED):
            try:
                self._budget.check(steps=len(run["steps"]), calls=run["model_calls"], tokens=run["tokens"], seconds=self._now() - run["started"])
            except BudgetExceeded as over:
                self._stop(run, f"budget:{over.which}")
                return State.STOPPED
        if state is State.NEW:
            self._triage(run)
        elif state is State.TRIAGED:
            self._propose(run)
        elif state is State.PROPOSED:
            self._request_approval(run)
        elif state is State.AWAITING_APPROVAL:
            self._after_approval(run)
        elif state is State.DEGRADED:
            return State.DEGRADED
        return State(self._load(run_id)["state"])

    def run_until_wait(self, run_id: str, limit: int = 20) -> State:
        """Steps until the run waits for a person, is stopped or is done.  *limit* is a second fence behind the budget."""
        state = State(self._load(run_id)["state"])
        for _ in range(limit):
            before = state
            state = self.advance(run_id)
            if state in TERMINAL or state is State.DEGRADED or (state is State.AWAITING_APPROVAL and before is State.AWAITING_APPROVAL):
                break
        return state

    def retry_degraded(self, run_id: str) -> State:
        run = self._load(run_id)
        if State(run["state"]) is State.DEGRADED:
            self._to(run, State.NEW)
        return State(self._load(run_id)["state"])

    # ── the steps ───────────────────────────────────────────────────────────

    def _stop(self, run: dict, why: str) -> None:
        current = State(run["state"])
        if State.STOPPED in TRANSITIONS[current]:
            self._to(run, State.STOPPED, why)
        self._notify("orchestrator_stopped", run=run["run_id"], why=why)

    def _triage(self, run: dict) -> None:
        sent = triage.ticket_text(run["ticket"])
        ids = {d for d in self._devices() if isinstance(d, str)}
        messages = [{"role": "system", "content": triage.system_prompt(None, sent)}, {"role": "user", "content": sent}]
        run["model_calls"] += 1
        try:
            result = self._provider.chat(messages, max_tokens=800, temperature=0.2)
        except ProviderError:
            self._store.save(run)                                           # the call is counted
            self._to(run, State.DEGRADED, "provider_unreachable")
            self._notify("orchestrator_degraded", run=run["run_id"])
            return
        run["tokens"] += int(result.usage.get("in", 0)) + int(result.usage.get("out", 0))
        try:
            checked = triage.parse(result.text, ids)
        except WorkError:
            self._store.save(run)
            if run["model_calls"] >= self._budget.max_model_calls:
                self._to(run, State.NEEDS_A_PERSON, "bad_answer")
            return                                                           # one more try on the next step, inside the budget
        run["triage"] = checked
        self._to(run, State.TRIAGED, step="triage")

    def _propose(self, run: dict) -> None:
        t = run["triage"]
        if t["verdict"] != "ai" or not t["action"]:
            self._to(run, State.NEEDS_A_PERSON, "verdict_human", step="propose")
            return
        run["proposal"] = {"action": t["action"], "device": t["device"], "summary": t["summary"]}
        self._to(run, State.PROPOSED, step="propose")

    def _request_approval(self, run: dict) -> None:
        run["approval_id"] = self._ask(run["run_id"], run["proposal"])      # keyed by the run, so an asker can answer a repeat with the same approval
        self._to(run, State.AWAITING_APPROVAL, step="ask_approval")

    def _after_approval(self, run: dict) -> None:
        status = self._status(run["approval_id"])
        if status == "open":
            return
        if status == "approved":
            self._to(run, State.EXECUTING, step="execute_intent")           # written BEFORE the doer is called
            try:
                self._execute(run["run_id"], run["proposal"])
            except Exception:  # noqa: BLE001 - whatever the doer did, a person looks
                self._to(run, State.NEEDS_A_PERSON, "execute_failed")
                self._notify("orchestrator_needs_a_person", run=run["run_id"], why="execute_failed")
                return
            self._to(run, State.DONE, step="execute_done")
            return
        if status in ("rejected", "expired"):
            self._to(run, State.STOPPED, status)
            return
        self._to(run, State.NEEDS_A_PERSON, f"approval_{status}")
