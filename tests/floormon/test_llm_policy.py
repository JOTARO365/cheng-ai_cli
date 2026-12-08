"""T-54: which model a department may use.  Pure logic; no provider is called and no database is needed."""
from __future__ import annotations

import pytest

from floormon.llmpolicy import Catalog, PolicyBook, PolicyError, ProviderRouter, UsageMeter, parse_policy

CAT = Catalog.parse({"models": [
    {"id": "local-small", "provider": "ollama", "kind": "local", "enabled": True, "tier": "light"},
    {"id": "local-big", "provider": "ollama", "kind": "local", "enabled": True, "tier": "strong"},
    {"id": "cloud-a", "provider": "vendor", "kind": "external", "enabled": True},
    {"id": "cloud-new", "provider": "vendor", "kind": "external"},                      # no `enabled`: off
]})
ALLOW = {"allow": ["local-small", "cloud-a"], "fallback": ["cloud-a"], "purposes": {"answer": ["local-small"]}, "budget_tokens_per_day": 1000, "on_exhausted": "degrade", "tier": "standard"}


def code(call, *a, **k):
    with pytest.raises(PolicyError) as err:
        call(*a, **k)
    return err.value.code


def test_a_new_model_in_the_catalog_is_off_and_cannot_be_allowed():                                         # (ช)
    assert CAT.get("cloud-new").enabled is False
    assert code(parse_policy, "sales", "internal", {"allow": ["cloud-new"]}, CAT) == "model_not_enabled"


def test_an_unknown_model_id_is_refused_and_so_is_one_outside_allow():                                      # (ก)(จ)
    assert code(parse_policy, "sales", "internal", {"allow": ["gpt-unknown"]}, CAT) == "unknown_model"
    assert code(parse_policy, "sales", "internal", {"allow": ["local-small"], "fallback": ["local-big"], "tier": "strong"}, CAT) == "outside_allow"
    assert code(parse_policy, "sales", "internal", {"allow": ["local-small"], "purposes": {"answer": ["local-big"]}, "tier": "strong"}, CAT) == "outside_allow"
    for bad in ({"allow": []}, {"allow": "local-small"}, {"allow": ["local-small"], "budget_tokens_per_day": -1}, {"allow": ["local-small"], "budget_tokens_per_day": True},
                {"allow": ["local-small"], "on_exhausted": "ignore"}, {"allow": ["x y"]}, {"allow": ["local-small"], "purposes": {"shell": ["local-small"]}}, "text", None):
        with pytest.raises(PolicyError):
            parse_policy("sales", "internal", bad, CAT)


def test_a_confidential_department_can_never_reach_an_outside_model_not_even_by_fallback_or_purpose():     # (ข)
    for data in ({"allow": ["cloud-a"]}, {"allow": ["local-small", "cloud-a"]}, {"allow": ["local-small", "cloud-a"], "fallback": ["cloud-a"]},
                 {"allow": ["local-small", "cloud-a"], "purposes": {"draft": ["cloud-a"]}}):
        assert code(parse_policy, "accounting", "confidential", data, CAT) == "confidential_needs_a_local_model"
    ok = parse_policy("accounting", "confidential", {"allow": ["local-small", "local-big"], "fallback": ["local-big"], "tier": "strong"}, CAT)
    router = ProviderRouter(CAT, {"accounting": ok}, UsageMeter(), today=lambda: "d1")
    assert router.pick("accounting", "answer", failed=frozenset({"local-small", "local-big"})).model is None           # all failed: nothing, not a cloud model


def test_the_router_tries_the_purpose_list_then_the_fallback():
    p = parse_policy("sales", "internal", ALLOW, CAT)
    router = ProviderRouter(CAT, {"sales": p}, UsageMeter(), today=lambda: "d1")
    assert router.pick("sales", "answer").model == "local-small"
    assert router.pick("sales", "answer", failed=frozenset({"local-small"})).model == "cloud-a"
    assert router.pick("sales", "answer", failed=frozenset({"local-small", "cloud-a"})).why == "blocked"


def test_over_budget_calls_no_model_and_tells_it_once_a_day():                                              # (ค)
    told = []
    p = parse_policy("sales", "internal", ALLOW, CAT)
    meter = UsageMeter()
    router = ProviderRouter(CAT, {"sales": p}, meter, today=lambda: "d1", notify=lambda dept, what: told.append((dept, what)))
    meter.add("sales", "d1", 1000)
    for _ in range(3):
        got = router.pick("sales", "answer")
        assert got.model is None and got.why == "degraded"
    assert told == [("sales", "budget_exhausted")]
    blocking = parse_policy("sales", "internal", {**ALLOW, "on_exhausted": "block"}, CAT)
    assert ProviderRouter(CAT, {"sales": blocking}, meter, today=lambda: "d1").pick("sales", "answer").why == "blocked"
    assert ProviderRouter(CAT, {"sales": p}, meter, today=lambda: "d2").pick("sales", "answer").model == "local-small"       # a new day


def test_a_department_or_purpose_from_text_has_no_effect_and_a_model_outside_the_list_is_refused():        # (ง)(ซ)
    sales = parse_policy("sales", "internal", ALLOW, CAT)
    hr = parse_policy("hr", "internal", {"allow": ["local-big"], "tier": "strong"}, CAT)
    router = ProviderRouter(CAT, {"sales": sales, "hr": hr}, UsageMeter(), today=lambda: "d1")
    assert router.models_for("sales") == ["local-small", "cloud-a"] and router.models_for("hr") == ["local-big"]
    assert router.models_for("nobody") == [] and router.models_for(["sales"]) == [] and router.models_for(None) == []
    assert code(router.pick, "sales", "answer", requested="local-big") == "model_not_allowed"                 # exists, but not sales'
    assert code(router.pick, "sales", "answer", requested="cloud-new") == "model_not_allowed"
    assert router.pick("sales; hr", "answer").why == "blocked" and router.pick("sales", "shell").why == "blocked"
    assert router.pick("sales", "answer", requested="local-small").model == "local-small"
    assert code(router.pick, "sales", "answer", requested="cloud-a") == "model_not_allowed"          # allowed for the department, but not for this purpose
    assert router.pick("sales", "draft", requested="cloud-a").model == "cloud-a"


def test_a_change_needs_an_approval_for_exactly_that_text_and_makes_a_new_version():                     # (ฉ)
    approved = set()
    book = PolicyBook(CAT, lambda aid, digest: (aid, digest) in approved)
    first, d1 = book.propose("sales", "internal", ALLOW, tier_review_passed=True)
    assert code(book.apply, first, "a1") == "not_approved" and book.current("sales") is None
    approved.add(("a1", d1))
    assert book.apply(first, "a1").version == 1
    assert code(book.apply, first, "a1") == "approval_missing_or_used"
    second, d2 = book.propose("sales", "internal", {**ALLOW, "budget_tokens_per_day": 5000}, tier_review_passed=True)
    approved.add(("a1", d1))
    assert code(book.apply, second, "a2") == "not_approved"                        # an approval for the other text
    approved.add(("a2", d2))
    assert book.apply(second, "a2").version == 2 and book.history("sales") == [1, 2]
    stale, d3 = book.propose("sales", "internal", {**ALLOW, "budget_tokens_per_day": 7000}, tier_review_passed=True)
    other, d4 = book.propose("sales", "internal", {**ALLOW, "budget_tokens_per_day": 8000}, tier_review_passed=True)
    approved |= {("a3", d3), ("a4", d4)}
    book.apply(stale, "a3")
    assert code(book.apply, other, "a4") == "version_moved_on"


def test_a_light_department_is_not_made_strong_without_the_review():                                   # (ฌ)
    book = PolicyBook(CAT, lambda aid, digest: True)
    base, _ = book.propose("sales", "internal", {"allow": ["local-small"], "tier": "light"})
    book.apply(base, "a1")
    assert code(book.propose, "sales", "internal", {"allow": ["local-small"], "tier": "strong"}) == "tier_raise_needs_review"
    assert code(book.propose, "other", "internal", {"allow": ["local-small"], "tier": "strong"}) == "tier_raise_needs_review"            # also for a first policy
    assert code(book.propose, "sales", "internal", {"allow": ["local-small"], "tier": "strong", "tier_review_passed": True}) == "unknown_key"      # a flag in the text counts for nothing
    assert book.propose("sales", "internal", {"allow": ["local-small"], "tier": "strong"}, tier_review_passed=True)[0].tier == "strong"


def test_defects_found_by_the_checker_stay_fixed():                                                   # second check
    p = parse_policy("sales", "internal", {"allow": ["local-small", "local-big"], "purposes": {"propose_action": ["local-big"]}, "tier": "strong"}, CAT)
    router = ProviderRouter(CAT, {"sales": p}, UsageMeter(), today=lambda: "d")
    assert code(router.pick, "sales", "propose_action", requested="local-small") == "model_not_allowed"          # a purpose list cannot be skipped by naming a model
    a = parse_policy("acct", "confidential", {"allow": ["local-small"]}, CAT)
    b = parse_policy("acct", "public", {"allow": ["local-small"]}, CAT)
    assert a.digest() != b.digest()                                                                              # data class is part of what is approved
    book = PolicyBook(CAT, lambda aid, d: True)
    first, _ = book.propose("acct", "confidential", {"allow": ["local-small"]}, tier_review_passed=True)
    book.apply(first, "x1")
    changed, _ = book.propose("acct", "public", {"allow": ["local-small"]}, tier_review_passed=True)
    assert code(book.apply, changed, "x2") == "data_class_cannot_change_here"
    assert code(parse_policy, "s", "internal", {"allow": ["local-small"], "budget_tokens_per_dayy": 5}, CAT) == "unknown_key"
    assert code(parse_policy, "s", "internal", {"allow": ["local-small", "local-small"]}, CAT) == "allow_twice"
    assert code(parse_policy, "s", "internal", {"allow": ["local-big"], "tier": "light"}, CAT) == "model_above_tier"
    with pytest.raises(TypeError):
        p.purposes["propose_action"] = ("local-small",)                                                          # read only after approval
    for bad in (float("nan"), None, [1], "7", True):
        with pytest.raises(PolicyError):
            UsageMeter().add("sales", "d", bad)
    told = []

    def flaky(dept, what):
        told.append(1)
        if len(told) == 1:
            raise RuntimeError("mail down")
    meter = UsageMeter()
    meter.add("sales", "d", 5000)
    q = parse_policy("sales", "internal", ALLOW, CAT)
    r = ProviderRouter(CAT, {"sales": q}, meter, today=lambda: "d", notify=flaky)
    assert r.pick("sales", "answer").why == "degraded" and r.pick("sales", "answer").why == "degraded" and len(told) == 2     # tried again after the failure, then once
    gone = Catalog.parse({"models": [{"id": "local-small", "provider": "o", "kind": "local", "enabled": False, "tier": "light"}]})
    book2 = PolicyBook(CAT, lambda a, d: True)
    stale, _ = book2.propose("d1", "internal", {"allow": ["local-small"]})
    book2.catalog = gone                                                                    # the model was switched off after the proposal
    assert code(book2.apply, stale, "z") == "model_not_enabled"                    # checked again when applied


def test_only_a_proposed_policy_can_be_applied_and_it_can_be_hashed():                                  # third check
    from floormon.llmpolicy import Policy
    book = PolicyBook(CAT, lambda a, d: True)
    hand = Policy("hr", "internal", ("local-big",), {}, (), 0, "degrade", "strong", 1)
    assert code(book.apply, hand, "a1") == "not_proposed"                                              # no tier review was ever passed for it
    assert isinstance(hash(hand), int)


def test_a_cloud_provider_cannot_be_labelled_local_in_the_catalog():                                  # T-54 checker round 1
    from floormon.llmpolicy import Catalog, PolicyError
    for provider in ("anthropic", "OpenAI", " google "):
        with pytest.raises(PolicyError):
            Catalog.parse({"models": [{"id": "m1", "provider": provider, "kind": "local", "enabled": True}]})
    assert Catalog.parse({"models": [{"id": "m1", "provider": "ollama", "kind": "local", "enabled": True}]}).get("m1")
