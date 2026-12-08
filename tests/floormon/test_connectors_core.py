"""T-56: default-deny, per-department allow, credentials never leave the vault, the three-legs rule, rate limit, health closes one connector only."""
from __future__ import annotations

import json

import pytest

from floormon.connectors.core import CANARY, ConnectorError, Hub, Run, SimConnector, Vault, load, parse

CFG = {"connectors": {"sim": {"enabled": True, "departments": {"it": ["read_rows", "ping", "append_row", "send_mail"], "sales": ["ping"]}, "rate_per_minute": 3, "fail_limit": 2},
                      "other": {"departments": {"it": ["read_rows"]}}}}


class World:
    def __init__(self, **kw):
        self.log: list[tuple[str, dict]] = []
        self.t = [0.0]
        self.sim, self.other = SimConnector("sim"), SimConnector("other")
        self.approved = {"ok-1"}
        self.hub = Hub([self.sim, self.other], parse(kw.get("cfg", CFG)), Vault({"sim": CANARY, "other": "OTHER-CRED-99887766"}),
                       audit=lambda event, **f: self.log.append((event, f)), approved=lambda a, c, act: a in self.approved, clock=lambda: self.t[0])


@pytest.fixture
def w():
    return World()


def code(fn, *a, **k):
    with pytest.raises(ConnectorError) as err:
        fn(*a, **k)
    return err.value.code


def test_a_connector_not_switched_on_is_not_listed_and_cannot_be_called(w):
    assert "other" not in w.hub.visible("it") and w.hub.visible("it") == {"sim": ["append_row", "ping", "read_rows", "send_mail"]}
    assert code(w.hub.call, Run("r"), "it", "other", "read_rows") == "not_available"
    assert code(w.hub.call, Run("r"), "it", "nope", "read_rows") == "not_available"          # unknown looks the same as off
    assert w.other.seen == []


def test_a_department_calls_only_what_its_list_names(w):
    assert w.hub.visible("sales") == {"sim": ["ping"]} and w.hub.visible("hr") == {}
    assert code(w.hub.call, Run("r"), "sales", "sim", "read_rows") == "action_not_allowed"
    assert code(w.hub.call, Run("r"), "hr", "sim", "ping") == "action_not_allowed"
    assert code(w.hub.call, Run("r"), "it", "sim", "delete_all") == "action_not_allowed"
    assert code(w.hub.call, Run("r"), "it", "sim", "read_rows", {"range": "A1", "sql": "x"}) == "bad_args"


def test_the_credential_is_given_to_the_connector_and_to_nobody_else(w):
    out = w.hub.call(Run("r"), "it", "sim", "ping")
    assert w.sim.seen[0][2] == CANARY and CANARY not in json.dumps(out) and "[credential]" in json.dumps(out)       # echoed back, scrubbed
    w.sim.fail = True
    assert code(w.hub.call, Run("r"), "it", "sim", "ping") == "connector_failed"                                  # the error text held the credential
    assert CANARY not in json.dumps(w.log) and CANARY not in json.dumps(w.hub.visible("it"))


def test_the_audit_log_holds_names_and_numbers_not_the_arguments_or_the_answer(w):
    w.sim.answer = {"secret_rows": "salary 1,000,000"}
    w.hub.call(Run("r1"), "it", "sim", "read_rows", {"range": "SECRET!A1:B2"})
    text = json.dumps(w.log)
    assert "SECRET!A1" not in text and "salary" not in text and '"args": ["range"]' in text
    assert code(w.hub.call, Run("r2"), "sales", "sim", "read_rows") == "action_not_allowed" and w.log[-1][0] == "connector_denied"


def test_three_legs_a_run_that_read_private_data_cannot_send_out(w):
    run = Run("r")
    w.hub.call(run, "it", "sim", "read_rows", {"range": "A1"})
    assert run.tainted
    assert code(w.hub.call, run, "it", "sim", "send_mail", {"to": "x@y", "body": "b"}, "ok-1") == "private_data_cannot_leave"
    assert w.hub.call(run, "it", "sim", "append_row", {"row": "r"}, "ok-1")                 # inside the organisation is allowed
    clean = Run("r2")
    assert w.hub.call(clean, "it", "sim", "send_mail", {"to": "x@y", "body": "b"}, "ok-1") and not clean.tainted      # nothing private was read


def test_write_and_send_need_an_approval_the_hub_can_check(w):
    assert code(w.hub.call, Run("r"), "it", "sim", "append_row", {"row": "r"}) == "approval_needed"
    assert code(w.hub.call, Run("r"), "it", "sim", "append_row", {"row": "r"}, "forged") == "approval_needed"
    assert w.hub.call(Run("r"), "it", "sim", "append_row", {"row": "r"}, "ok-1")
    no_check = Hub([SimConnector("sim")], parse(CFG), Vault({}))
    assert code(no_check.call, Run("r"), "it", "sim", "append_row", {"row": "r"}, "ok-1") == "approval_needed"       # no way to check = no


def test_rate_limit_per_connector_and_it_clears_with_time(w):
    for _ in range(3):
        w.hub.call(Run("r"), "it", "sim", "ping")
    assert code(w.hub.call, Run("r"), "it", "sim", "ping") == "rate_limited"
    w.t[0] += 61
    assert w.hub.call(Run("r"), "it", "sim", "ping")


def test_failures_close_that_connector_only_and_a_person_reopens_it():
    w = World(cfg={"connectors": {**CFG["connectors"], "other": {"enabled": True, "departments": {"it": ["ping"]}}}})
    w.sim.fail = True
    assert code(w.hub.call, Run("r"), "it", "sim", "ping") == "connector_failed"
    assert code(w.hub.call, Run("r"), "it", "sim", "ping") == "connector_failed"
    assert code(w.hub.call, Run("r"), "it", "sim", "ping") == "connector_closed" and "sim" not in w.hub.visible("it")
    assert w.hub.call(Run("r"), "it", "other", "ping")                                              # the other one goes on
    w.sim.fail = False
    assert code(w.hub.call, Run("r"), "it", "sim", "ping") == "connector_closed"                    # it does not reopen by itself
    w.hub.reopen("sim")
    assert w.hub.call(Run("r"), "it", "sim", "ping")


def test_a_bad_health_answer_closes_only_that_connector(w):
    w.sim.well = False
    assert w.hub.check_health("sim") is False and "sim" not in w.hub.visible("it")
    assert w.hub.check_health("other") is False and w.hub.check_health("ghost") is False             # off or unknown: not well, nothing closed that was not asked


@pytest.mark.parametrize("bad", [None, [], {"connectors": []}, {"connectors": {"Bad Id": {}}}, {"connectors": {"x1": {"enabled": "yes"}}}, {"connectors": {"x1": {"colour": 1}}},
                                 {"connectors": {"x1": {"departments": {"it": "all"}}}}, {"connectors": {"x1": {"rate_per_minute": 0}}}, {"connectors": {"x1": {"rate_per_minute": True}}}])
def test_a_config_that_says_anything_unknown_is_refused_whole(bad):
    with pytest.raises(ConnectorError):
        parse(bad)


def test_the_defaults_are_off_and_no_file_means_nothing_is_on(tmp_path):
    assert parse({"connectors": {"x1": {}}})["x1"].enabled is False
    assert load(tmp_path / "nope.yaml") == {}
    (tmp_path / "c.yaml").write_text("connectors:\n  sim:\n    enabled: true\n    departments: {it: [ping]}\n", encoding="utf-8")
    assert load(tmp_path / "c.yaml")["sim"].departments == {"it": frozenset({"ping"})}


def test_an_action_that_sends_out_must_say_it_is_a_send():
    from floormon.connectors.core import ActionSpec
    with pytest.raises(ConnectorError):
        ActionSpec("post_it", "write", egress=True)
    with pytest.raises(ConnectorError):
        ActionSpec("Bad Name", "read")


def test_a_connector_refusing_bad_arguments_is_not_ill_and_cannot_be_closed_that_way():
    class Picky(SimConnector):
        def run(self, action, args, credential):
            raise ConnectorError("bad_range")

    hub = Hub([Picky("sim")], parse({"connectors": {"sim": {"enabled": True, "departments": {"it": ["ping"]}, "rate_per_minute": 100, "fail_limit": 2}}}), Vault({"sim": CANARY}))
    for _ in range(10):                                                    # well past fail_limit
        assert code(hub.call, Run("r"), "it", "sim", "ping") == "bad_range"
    assert "sim" in hub.visible("it")


def test_a_connector_whose_backend_failed_is_counted_ill_and_closed_after_the_limit():                      # T-113 second check
    class Dead(SimConnector):
        def run(self, action, args, credential):
            raise ConnectorError("query_failed")

    hub = Hub([Dead("sim")], parse({"connectors": {"sim": {"enabled": True, "departments": {"it": ["ping"]}, "rate_per_minute": 100, "fail_limit": 2}}}), Vault({"sim": CANARY}))
    for _ in range(2):
        assert code(hub.call, Run("r"), "it", "sim", "ping") == "query_failed"
    assert "sim" not in hub.visible("it")
