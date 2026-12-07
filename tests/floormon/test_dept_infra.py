"""T-83: it_infra has read tools only, each at the lowest level and on the list; no shell or write tool can be given to it; the canary of
other departments does not show; a question that would change something becomes a proposal and nothing is called."""
from __future__ import annotations

import pytest

from floormon.departments.core import Department, Departments, parse_departments
from floormon.departments.templates import run_canary
from floormon.departments.tech import FORBIDDEN, ToolBox, ToolError, ToolSpec
from floormon.departments.tech.infra import SPECS, InfraAgent, MockInfra, infra_row


def build(tmp_path, source=None, extra=()):
    cfg = parse_departments([infra_row(), {"id": "it"}, {"id": "accounting", "data_class": "confidential", "llm_policy": {"provider": "local"}}, *extra])
    deps = Departments(cfg, tmp_path)
    return cfg, InfraAgent(deps.handle_for_user({"dept": "it_infra"}), source)


def test_the_row_passes_the_checks_of_the_whole_file_and_every_tool_is_a_read_on_the_list(tmp_path):
    cfg, agent = build(tmp_path)
    assert set(cfg.get("it_infra").tools) == set(SPECS) and agent.tools.names() == sorted(SPECS)
    for spec in SPECS.values():
        assert spec.risk == "R1" and not spec.writes and spec.name not in FORBIDDEN
    assert not any(t in FORBIDDEN for t in cfg.get("it_infra").tools)
    assert cfg.get("it_infra").isolation == 2 and cfg.get("it_infra").tunnel == "denied"


@pytest.mark.parametrize("tool", ["shell", "run_command", "git.push", "infra.restart", "tickets.read", "infra.devices.write"])
def test_a_tool_that_is_forbidden_or_unknown_is_refused_when_the_box_is_made(tmp_path, tool):
    row = {**infra_row(), "tools": ["infra.devices", tool]}
    cfg = parse_departments([row]) if tool not in ("shell", "run_command") else None
    if cfg is None:                                    # the file's own check already refuses a shell for a confidential one; here it is internal
        cfg = parse_departments([{**row, "data_class": "internal"}])
    handle = Departments(cfg, tmp_path).handle_for_user({"dept": "it_infra"})
    with pytest.raises(ToolError) as err:
        InfraAgent(handle)
    assert err.value.code == "unknown_tool"


def test_a_spec_that_writes_or_is_above_a_read_cannot_be_put_in_a_box():
    dept = Department("x1", "X", tools=("t.write",))
    for bad in (ToolSpec("t.write", "w", writes=True), ToolSpec("t.write", "w", risk="R2")):
        with pytest.raises(ToolError):
            ToolBox(dept, {"t.write": bad}, {"t.write": lambda: 1})


def test_the_tools_answer_from_the_data_and_refuse_odd_calls(tmp_path):
    _, agent = build(tmp_path)
    assert {d["id"] for d in agent.tools.call("infra.devices")} == {d["id"] for d in MockInfra().devices()}
    assert agent.tools.call("infra.backup")[1]["ok"] is False
    for name, args in (("shell", {}), ("infra.devices", {"x": "y"}), ("runbook.read", {"query": "a" * 101}), ("runbook.read", {"query": 5}), (None, {}), ("infra.devices ", {})):
        with pytest.raises(ToolError):
            agent.tools.call(name, **args)


def test_a_question_that_would_change_something_is_only_a_proposal_and_no_tool_is_called(tmp_path):
    class Spy(MockInfra):
        calls = 0

        def devices(self):
            Spy.calls += 1
            return super().devices()

    _, agent = build(tmp_path, Spy())
    for text in ("restart srv-db now", "please reboot the file server", "open port 22 on sw-core", "ติดตั้งแพตช์บน srv-db", "delete the old backups", "ปิดพอร์ต 80"):
        got = agent.ask(text)
        assert got["kind"] == "proposal" and got["executed"] is False and got["status"] == "proposal"
    assert Spy.calls == 0 and len(agent.tools.proposals) == 6


def test_a_read_question_goes_to_the_right_tool_and_says_the_data_is_made_up(tmp_path):
    _, agent = build(tmp_path)
    for text, tool in (("how is the backup", "infra.backup"), ("which certificates expire", "infra.cert"), ("disk space", "infra.capacity"), ("dns names", "infra.dns"),
                       ("show the register of devices", "infra.devices"), ("last audit", "infra.audit"), ("สถานะ backup", "infra.backup")):
        got = agent.ask(text)
        assert got["tool"] == tool and "made-up" in got["source"]


def test_the_runbook_is_the_departments_own_and_other_departments_do_not_show(tmp_path):
    cfg, agent = build(tmp_path)
    assert agent.seed_runbook()["files"] >= 1
    assert agent.ask("runbook: certificate close to expiry")["data"]["found"] is True
    assert run_canary(cfg, tmp_path)["passed"]
    assert agent.tools.call("runbook.read", query="CANARY-ACCOUNTING")["found"] is False


def test_bad_questions_are_refused(tmp_path):
    _, agent = build(tmp_path)
    for bad in ("", "   ", 5, None, "x" * 2001):
        with pytest.raises(ToolError):
            agent.ask(bad)
