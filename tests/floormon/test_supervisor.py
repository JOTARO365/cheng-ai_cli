"""T-39: the supervisor calls the model only for events that need a decision, within a daily budget, goes on without the model when it is
down and says so once, picks runs up again, and a bad event does not stop the loop."""
from __future__ import annotations

import json

from ai.providers.base import ProviderError
from floormon.orchestrator import MemoryStore, Orchestrator, State
from floormon.orchestrator.supervisor import Supervisor
from tests.floormon.test_orchestrator import GOOD, Fake, World


class Provider(Fake):
    def __init__(self, *a, up=True):
        super().__init__(*a)
        self.up = up

    def health(self):
        return self.up


def build(provider, **kw):
    store, world = MemoryStore(), World()
    clock = {"now": kw["now"]} if "now" in kw else {}
    orch = Orchestrator(provider, store, ask_approval=world.ask, approval_status=world.get_status, execute=world.execute, device_ids=lambda: {"pc-1"}, **clock)
    notes, beats = [], []
    sup = Supervisor(orch, provider, store, notify=lambda e, **f: notes.append(e), heartbeat=beats.append, **kw)
    return sup, store, world, notes, beats


def ev(n, priority="high"):
    return {"event_id": f"e{n}", "title": f"problem {n}", "priority": priority, "device_id": "pc-1", "detail": "x"}


def test_the_model_is_called_only_for_events_that_need_a_decision():
    prov = Provider(GOOD)
    sup, *_ = build(prov)
    out = sup.tick([ev(1, "low"), ev(2, "normal"), ev(3, "high"), {**ev(4, "low"), "needs_ai": True}])
    assert out["skipped_rules_only"] == 2 and out["started"] == 2 and prov.calls == 2


def test_an_event_that_arrives_twice_is_one_run_and_one_model_call():
    prov = Provider(GOOD)
    sup, store, *_ = build(prov)
    sup.tick([ev(1)])
    sup.tick([ev(1)])
    assert prov.calls == 1 and len(store.all_ids()) == 1


def test_when_the_model_is_down_nothing_is_sent_it_is_told_once_and_the_loop_goes_on():
    prov = Provider(GOOD, up=False)
    sup, store, world, notes, beats = build(prov)
    for i in range(3):
        out = sup.tick([ev(i)])
        assert out["skipped_degraded"] == 1
    assert prov.calls == 0 and notes == ["supervisor_degraded"] and sup.health()["mode"] == "degraded" and len(beats) == 3
    prov.up = True
    sup.tick([])
    assert notes == ["supervisor_degraded", "supervisor_recovered"] and sup.health()["mode"] == "normal"


def test_a_run_that_was_degraded_in_the_middle_is_tried_again_when_the_model_is_back():
    prov = Provider(ProviderError("down"), GOOD)
    sup, store, world, notes, _ = build(prov)
    sup.tick([ev(1)])
    assert sup.health()["runs"] == {"degraded": 1} and prov.calls == 1                 # not tried again in the same tick
    sup.tick([])
    assert sup.health()["runs"] == {"awaiting_approval": 1}


def test_runs_that_wait_for_an_approval_are_looked_at_every_tick_and_run_once_when_it_comes():
    prov = Provider(GOOD)
    sup, store, world, _, _ = build(prov)
    sup.tick([ev(1)])
    assert world.done == []
    world.status = "approved"
    sup.tick([])
    sup.tick([])
    assert len(world.done) == 1 and sup.health()["runs"] == {"done": 1} and sup.health()["open"] == 0


def test_the_daily_budget_stops_new_runs_and_says_so_once_and_the_next_day_it_starts_again():
    clock = [1_000_000.0]
    prov = Provider(GOOD)
    sup, _, _, notes, _ = build(prov, max_runs_per_day=2, now=lambda: clock[0])
    out = sup.tick([ev(1), ev(2), ev(3), ev(4)])
    assert out["started"] == 2 and out["skipped_budget"] == 2 and notes == ["supervisor_day_budget_used"]
    sup.tick([ev(5)])
    assert notes.count("supervisor_day_budget_used") == 1 and prov.calls == 2
    clock[0] += 86400
    assert sup.tick([ev(6)])["started"] == 1


def test_the_token_budget_per_day_stops_new_runs_too():
    prov = Provider(GOOD)
    sup, *_ = build(prov, max_tokens_per_day=100)
    assert sup.tick([ev(1)])["started"] == 1                 # 150 tokens used
    assert sup.tick([ev(2)])["skipped_budget"] == 1 and prov.calls == 1


def test_a_bad_event_does_not_stop_the_loop_and_a_health_check_that_raises_means_down():
    prov = Provider(GOOD)
    sup, *_ = build(prov)
    out = sup.tick([{"event_id": "bad id", "title": "t", "priority": "high"}, {"junk": 1, "priority": "high"}, ev(9)])
    assert out["errors"] == 2 and out["started"] == 1

    class Boom(Provider):
        def health(self):
            raise RuntimeError("x")

    sup2, *_ = build(Boom(GOOD))
    assert sup2.tick([ev(1)])["skipped_degraded"] == 1


def test_health_reports_counts_and_the_last_tick():
    clock = [5.0]
    sup, *_ = build(Provider(GOOD), now=lambda: clock[0])
    sup.tick([ev(1)])
    h = sup.health()
    assert h["last_tick"] == 5.0 and h["runs"] == {"awaiting_approval": 1} and h["open"] == 1 and h["runs_today"] == 1 and h["tokens_today"] == 150
