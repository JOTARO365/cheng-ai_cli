"""The security page's scan: facts without names, two AI passes, who may use it."""
from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from floormon.ai import service as ai_service
from floormon.ai.catalogue import SPECS
from floormon.secscan import collect, review
from floormon.secscan.service import ScanError, SecScan
from floormon.server.secscan_api import create_router

NOW = datetime(2026, 12, 11, tzinfo=timezone.utc)
SECRETS = ("somchai", "Gate camera", "192.168.1.9", "salary.xlsm")


def sources(**over):
    base = {
        "accounts": lambda: [{"username": "somchai", "role": "it_admin", "status": "active",
                              "must_change": True, "last_login": "2026-01-01T00:00:00+00:00"}],
        "backup": lambda: {"state": "bad", "problems": ["rpo_exceeded"]},
        "watch": lambda: {"items": [{"name": "Gate camera", "kind": "port",
                                     "result": {"state": "soon", "codes": ["date_soon"]}}]},
        "devices": lambda: {"findings": [{"level": "high", "code": "camera_open", "subject": "192.168.1.9"}]},
        "door": lambda: {"running": True, "parts": {"report": True}},
        "switches": lambda: {"ai": "on"},
        "files": lambda: [(7, {"name": "salary.xlsm", "ext": "xlsm", "kind": "zip", "checked": True,
                               "findings": [{"severity": "warn", "code": "has_macros"},
                                            {"severity": "info", "code": "x"}]})],
    }
    return {**base, **over}


def test_what_is_sent_holds_no_names():
    facts, missed = collect.collect(["settings", "files"], sources(), NOW)
    sent = collect.outgoing(facts)
    assert missed == [] and not [s for s in SECRETS if s in sent]
    assert {f["code"] for f in facts if f["severity"]} == {
        "initial_password", "idle_admin", "backup", "watched", "device", "file"}
    assert [f["ref"] for f in facts] == [f"S{n}" for n in range(1, len(facts) + 1)]


def test_a_part_that_cannot_be_read_is_said():
    def broken():
        raise RuntimeError("db down")

    facts, missed = collect.collect(["settings"], sources(accounts=broken), NOW)
    assert missed == ["accounts"] and any(f["code"] == "backup" for f in facts)


def test_only_what_survives_the_second_pass_is_shown():
    facts, _ = collect.collect(["settings"], sources(), NOW)
    replies = iter([
        'Here: [{"refs": ["S1", "S2"], "title": "one", "check": "look"},'
        ' {"refs": ["S1"], "title": "two", "check": "x"}, {"refs": ["S999"], "title": "made up"}]',
        "[1]"])
    kept, dropped = review.review(facts, collect.outgoing(facts), lambda s, t: next(replies))
    assert [p["title"] for p in kept] == ["one"] and dropped == 1 and "severity" not in kept[0]


@pytest.mark.parametrize("provider, model, strong", [
    ("anthropic", "claude-opus-5-5", True), ("anthropic", "claude-haiku-5-5", False),
    ("openai", "gpt-5", True), ("openai", "gpt-5-mini", False), ("gemini", "gemini-3-pro", True),
    ("gemini", "gemini-3-flash", False), ("ollama", "llama3.3:70b", True), ("ollama", "llama3:8b", False)])
def test_only_higher_tier_models_review(provider, model, strong):
    assert review.is_strong(SPECS[provider], model) is strong


class FakeAI:
    AIError = ai_service.AIError
    allowed = staticmethod(ai_service.allowed)

    class ai_config:
        @staticmethod
        def get_active_provider_id():
            return "anthropic"

    def __init__(self):
        self.sent = []

    def configured(self, spec):
        return spec.id in ("anthropic", "openai", "ollama")

    def model_of(self, spec):
        return {"anthropic": "claude-opus-5-5", "openai": "gpt-5", "ollama": "llama3.3:70b"}[spec.id]

    def converse_with(self, role, provider, messages, system, data_class):
        self.sent.append((provider, messages[0]["content"]))
        return {"text": '[{"refs": ["S1"], "title": "t", "check": "c"}]' if len(self.sent) % 2 else "[1]"}


def test_scan_with_and_without_ai(tmp_path, monkeypatch):
    monkeypatch.setenv("FM_AI", "on")
    ai = FakeAI()
    scan = SecScan(sources(), tmp_path / "last.json", ai)
    # the one on this machine first; outside it only the active provider
    assert [m["id"] for m in scan.models("owner")] == ["ollama", "anthropic"]
    plain = scan.run("owner", ["settings"], "", "")
    assert ai.sent == [] and plain["sure"] and plain["ai"] == {"used": False, "reason": "no_model"}
    with pytest.raises(ScanError, match="facts_changed"):
        scan.run("owner", ["settings"], "ollama", "not what was shown")
    with pytest.raises(ScanError, match="model_not_allowed"):
        scan.run("owner", ["settings"], "openai", "")
    shown = scan.preview(["settings"])
    result = scan.run("owner", ["settings"], "ollama", shown["hash"])
    assert ai.sent[0][1] == shown["text"] and result["maybe"][0]["title"] == "t" and result["ai"]["used"]
    assert SecScan(sources(), tmp_path / "last.json", ai).last() == result
    monkeypatch.setenv("FM_AI", "off")
    assert scan.models("owner") == []


class Verifier:
    def __init__(self, role):
        self.role = role

    def verify(self, request):
        return {"user_id": "u1", "role": self.role}


class Work:
    def __init__(self):
        self.made = []

    def open_ticket(self, actor, data):
        self.made.append(data)
        return {"ticket_id": 5}, True


def client(role, work, tmp_path):
    app = FastAPI()
    app.include_router(create_router(scan=SecScan(sources(), None, FakeAI()), work=work,
                                     verifier=Verifier(role), allowed_origins=frozenset({"http://127.0.0.1"})))
    return TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000),
                      headers={"origin": "http://127.0.0.1"})


def test_routes(tmp_path):
    work = Work()
    with client("it_staff", work, tmp_path) as c:
        assert c.get("/api/v1/secscan").status_code == 403
        assert c.post("/api/v1/secscan/run", json={"scopes": ["settings"]}).status_code == 403
    with client("it_admin", work, tmp_path) as c:
        assert c.post("/api/v1/secscan/run", json={"scopes": ["all"]}).status_code == 400
        assert c.post("/api/v1/secscan/run", json={"scopes": ["settings"]},
                      headers={"origin": "http://evil.example"}).status_code == 403
        ran = c.post("/api/v1/secscan/run", json={"scopes": ["files"]}).json()["data"]
        assert ran["sure"][0]["where"] == "#7 salary.xlsm"
        assert c.post("/api/v1/secscan/ticket", json={"list": "sure", "index": 9, "title": "x"}).status_code == 404
        stale = c.post("/api/v1/secscan/ticket", json={"at": "x", "list": "sure", "index": 0, "title": "t"})
        assert stale.status_code == 409
        made = c.post("/api/v1/secscan/ticket",
                      json={"at": ran["at"], "list": "sure", "index": 0, "title": "Risky file"})
        assert made.status_code == 201 and work.made[0]["priority"] == "P3"


def test_the_states_the_watch_book_really_uses():
    from floormon.watch import checks
    for state in checks.STATES:
        item = {"name": "n", "kind": "date", "result": {"state": state, "codes": []}}
        facts, missed = collect.collect(["settings"], sources(watch=lambda: {"items": [item]}), NOW)
        assert any(f["code"] == "watched" for f in facts) is (state in ("bad", "soon")), state
        assert ("watch" in missed) is (state == "unknown"), state


def test_what_was_never_looked_at_is_not_called_clean():
    item = {"name": "n", "kind": "port", "result": None}
    _, missed = collect.collect(["settings"], sources(devices=lambda: None, watch=lambda: {"items": [item]}), NOW)
    assert missed == ["watch", "devices"]


def test_many_findings_are_all_shown_and_the_ai_text_is_capped():
    many = {"findings": [{"level": "high", "code": "unknown_device", "subject": str(n)} for n in range(200)]}
    scan = SecScan(sources(devices=lambda: many), None, FakeAI())
    result = scan.run("owner", ["settings", "files"], "", "")
    assert sum(r["code"] == "device" for r in result["sure"]) == 200
    assert any(r["code"] == "file" for r in result["sure"])
    assert len(scan.preview(["settings", "files"])["text"].splitlines()) == collect.FACTS_MAX


@pytest.mark.parametrize("provider, model", [("codex_cli", "gpt-5.1-codex-mini"), ("ollama", "gpt-oss:120b-cloud")])
def test_small_and_remote_models_are_not_taken(provider, model):
    assert review.is_strong(SPECS[provider], model) is False


def test_a_ticket_does_not_name_a_weak_account_to_all_of_it(tmp_path):
    work = Work()
    with client("owner", work, tmp_path) as c:
        ran = c.post("/api/v1/secscan/run", json={"scopes": ["settings"]}).json()["data"]
        index = next(n for n, r in enumerate(ran["sure"]) if r["code"] == "initial_password")
        c.post("/api/v1/secscan/ticket", json={"at": ran["at"], "list": "sure", "index": index, "title": "t"})
    assert "somchai" not in json.dumps(work.made)


def test_a_broken_character_from_the_ai_is_harmless():
    facts, _ = collect.collect(["settings"], sources(), NOW)
    replies = iter(['[{"refs": ["S1"], "title": "x\\ud800", "check": "c"}]', "[1]"])
    kept, _ = review.review(facts, collect.outgoing(facts), lambda s, t: next(replies))
    kept[0]["title"].encode("utf-8")
