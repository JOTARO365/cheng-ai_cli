"""T-35 / SEC-6: budgets per user, address and department; one breaker per provider; the model being down does not stop what needs no model."""
from __future__ import annotations

import pytest

from floormon.ai import service
from floormon.ai.service import AIError
from floormon.ratelimit import Breaker, Limited, Limiter


class Clock:
    def __init__(self): self.t = 1000.0
    def __call__(self): return self.t


def test_each_scope_has_its_own_budget_and_a_refusal_says_how_long():
    c = Clock()
    lim = Limiter({"user": (3, 60), "ip": (5, 60), "dept": (4, 60)}, c)
    for _ in range(3):
        lim.check(user="a", ip="1.1.1.1", dept="x")
    with pytest.raises(Limited) as e:
        lim.check(user="a", ip="2.2.2.2", dept="y")
    assert e.value.scope == "user" and 1 <= e.value.retry_after <= 60
    lim.check(user="b", ip="1.1.1.1", dept="y")                       # another user is not held back
    c.t += 61
    lim.check(user="a", ip="1.1.1.1", dept="x")                       # the window moved on


def test_a_refused_call_is_not_counted_in_the_other_scopes():
    lim = Limiter({"user": (1, 60), "ip": (2, 60)}, Clock())
    lim.check(user="a", ip="9.9.9.9")
    for _ in range(5):
        with pytest.raises(Limited):
            lim.check(user="a", ip="9.9.9.9")
    lim.check(user="b", ip="9.9.9.9")                                  # the address was used twice, not six times
    with pytest.raises(Limited):
        lim.check(user="c", ip="9.9.9.9")


def test_a_flood_of_new_names_cannot_grow_the_table_without_end(monkeypatch):
    import floormon.ratelimit as r
    monkeypatch.setattr(r, "KEYS_MAX", 50)
    lim = Limiter({"ip": (1, 60)}, Clock())
    with pytest.raises(Limited):
        for i in range(500):
            lim.check(ip=f"10.0.{i // 250}.{i % 250}")
    assert len(lim._hits) <= 52


def test_the_breaker_opens_waits_tries_once_and_closes():
    c = Clock()
    b = Breaker(3, 60, c)
    for _ in range(3):
        b.allow("anthropic"); b.done("anthropic", False)
    assert b.is_open("anthropic")
    with pytest.raises(Limited):
        b.allow("anthropic")
    b.allow("gemini")                                                  # one breaker per provider
    c.t += 61
    b.allow("anthropic")                                               # the single trial
    with pytest.raises(Limited):
        b.allow("anthropic")                                           # nobody else until the trial ends
    b.done("anthropic", False)
    with pytest.raises(Limited):
        b.allow("anthropic")                                           # a failed trial opens it again for a full wait
    c.t += 61
    b.allow("anthropic"); b.done("anthropic", True)
    assert not b.is_open("anthropic"); b.allow("anthropic")


def test_a_provider_that_keeps_failing_stops_being_called_and_the_caller_gets_provider_busy(monkeypatch):
    calls = []
    def boom(*a, **k):
        calls.append(1); raise service.client.ClientError("upstream")
    monkeypatch.setattr(service, "BREAKER", Breaker(3, 60, Clock()))
    monkeypatch.setattr(service.client, "ask", boom)
    monkeypatch.setattr(service.switches, "ai_on", lambda: True)
    monkeypatch.setattr(service, "_ready", lambda spec: ("k", "m"))
    spec = next(iter(service.SPECS.values()))
    for _ in range(3):
        with pytest.raises(AIError) as e:
            service._send(spec, [{"role": "user", "content": "x"}], "", "t")
        assert e.value.code == "upstream"
    with pytest.raises(AIError) as e:
        service._send(spec, [{"role": "user", "content": "x"}], "", "t")
    assert e.value.code == "provider_busy" and e.value.status == 503 and len(calls) == 3      # the fourth call never left

