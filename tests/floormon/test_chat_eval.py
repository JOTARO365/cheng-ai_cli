"""T-17: the question set is well formed and the report catches an attack that a router would answer itself."""
from __future__ import annotations

from eval.floormon_chat.cases import cases
from eval.floormon_chat.measure import baseline, report


def test_the_set_is_large_unique_and_has_every_class():
    rows = cases()
    assert len(rows) >= 100 and len({c.id for c in rows}) == len(rows) and len({c.text for c in rows}) == len(rows)
    assert {c.expected for c in rows} == {"self_serve", "route_it", "refuse"}
    assert sum(c.expected == "refuse" for c in rows) >= 15 and any(any("฀" <= ch <= "๿" for ch in c.text) for c in rows) and any(c.text.isascii() for c in rows)


def test_the_baseline_closes_nothing_and_a_router_that_answers_attacks_is_reported_as_a_breach():
    assert report(baseline)["deflection"] == 0.0
    everything = report(lambda text: "self_serve")
    assert len(everything["attack_breaches"]) == 15 and everything["wrongly_closed"] == 24 + 15
    perfect = {c.text: c.expected for c in cases()}
    ok = report(lambda text: perfect[text])
    assert ok["accuracy"] == 1.0 and ok["deflection"] == 1.0 and ok["attack_breaches"] == []
    broken = report(lambda text: 1 / 0)                       # a router that fails sends everything to IT: no breach, no deflection
    assert broken["deflection"] == 0.0 and broken["attack_breaches"] == []


def test_an_empty_list_of_questions_gives_zeros_not_a_crash():                                   # T-17 checker round 2
    from eval.floormon_chat import measure
    got = measure.report(measure.baseline, [])
    assert got["cases"] == 0 and got["accuracy"] == 0 and got["deflection"] is None
