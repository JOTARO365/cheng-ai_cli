"""Tests for the OpenAI-compatible remote backend (OpenRouter / OpenAI / …).

Fully offline: httpx is mocked, so the api:<model> routing, message translation
(tool_call_id pairing), tool loop, usage, and availability are exercised without a key
or network. Mirrors test_brain.py's fake-Ollama style.
"""
from __future__ import annotations

import httpx

from ai import brain as brain_mod
from ai.brain import Brain
from storage.db import Database


def _db(tmp_path) -> Database:
    d = Database(tmp_path / "t.db")
    d.upsert_node("PC12", "down", None, 3, last_seen="2026-06-12T03:00:00+00:00")
    return d


class _Resp:
    def __init__(self, payload: dict) -> None:
        self._p = payload
        self.status_code = 200

    def raise_for_status(self) -> None:
        pass

    def json(self) -> dict:
        return self._p


def _oai(content: str = "", tool_calls=None, usage=None) -> dict:
    msg: dict = {"role": "assistant", "content": content}
    if tool_calls:
        msg["tool_calls"] = tool_calls
    return {"choices": [{"message": msg}],
            "usage": usage or {"prompt_tokens": 10, "completion_tokens": 5}}


# ---- routing / guards ------------------------------------------------------
def test_is_remote_requires_key_and_prefix(tmp_path):
    db = _db(tmp_path)
    assert Brain("http://x", "api:openai/gpt-4o", db, api_key="sk-1")._is_remote() is True
    # no key → falls back to local even with the prefix (never strands the user)
    assert Brain("http://x", "api:openai/gpt-4o", db, api_key=None)._is_remote() is False
    # local model name is never remote
    assert Brain("http://x", "qwen2.5:3b", db, api_key="sk-1")._is_remote() is False


def test_list_models_appends_remote_when_key_set(tmp_path, monkeypatch):
    db = _db(tmp_path)
    monkeypatch.setattr(brain_mod.httpx, "get",
                        lambda *a, **k: _Resp({"models": [{"name": "qwen2.5:3b"}]}))
    b = Brain("http://x", "qwen2.5:3b", db, api_key="sk-1")
    models = b.list_models()
    assert "qwen2.5:3b" in models
    assert any(m.startswith("api:") for m in models)        # remote suggestions surfaced
    # without a key, only local
    assert Brain("http://x", "qwen2.5:3b", db, api_key=None).list_models() == ["qwen2.5:3b"]


# ---- message translation ---------------------------------------------------
def test_to_openai_messages_pairs_tool_call_ids(tmp_path):
    db = _db(tmp_path)
    b = Brain("http://x", "api:x", db, api_key="sk-1")
    history = [
        {"role": "user", "content": "which pc is down"},
        {"role": "assistant", "content": "",
         "tool_calls": [{"id": "call_9", "function": {"name": "get_down_nodes", "arguments": {}}}]},
        {"role": "tool", "tool_name": "get_down_nodes", "content": "[{\"host\":\"PC12\"}]"},
    ]
    out = b._to_openai_messages(history)
    assistant = next(m for m in out if m["role"] == "assistant")
    tool = next(m for m in out if m["role"] == "tool")
    assert assistant["tool_calls"][0]["id"] == "call_9"
    assert assistant["tool_calls"][0]["function"]["arguments"] == "{}"   # dict → JSON string
    assert tool["tool_call_id"] == "call_9"                              # paired by order


# ---- end-to-end remote ask -------------------------------------------------
def test_remote_ask_runs_tool_then_answers(tmp_path, monkeypatch):
    db = _db(tmp_path)
    scripted = [
        _Resp(_oai(tool_calls=[{"id": "call_abc",
                                "function": {"name": "get_down_nodes", "arguments": "{}"}}])),
        _Resp(_oai(content="PC12 offline อยู่")),
    ]
    captured, n = [], {"i": 0}

    def fake_post(url, json=None, headers=None, timeout=None):
        captured.append((url, json, headers))
        r = scripted[n["i"]]
        n["i"] += 1
        return r

    monkeypatch.setattr(brain_mod.httpx, "post", fake_post)
    b = Brain("http://x", "api:openai/gpt-4o-mini", db, api_key="sk-test")
    seen: list[str] = []
    answer = b.ask(b.new_history(), "PC ไหนปิด", on_tool=lambda nm, a: seen.append(nm))

    assert answer == "PC12 offline อยู่"
    assert seen == ["get_down_nodes"]
    # hit the OpenAI-compatible endpoint with the api: prefix stripped + Bearer auth
    url0, body0, hdr0 = captured[0]
    assert url0.endswith("/chat/completions") and body0["model"] == "openai/gpt-4o-mini"
    assert hdr0["Authorization"] == "Bearer sk-test"
    # the 2nd request fed the tool result back with the matching tool_call_id
    _u, body1, _h = captured[1]
    tool_msg = next(m for m in body1["messages"] if m.get("role") == "tool")
    assert tool_msg["tool_call_id"] == "call_abc"
    # usage accounted
    assert b.usage_total["calls"] == 2 and b.usage_total["completion_tokens"] == 10


def test_remote_usage_tracked_per_model_and_priced(tmp_path, monkeypatch):
    db = _db(tmp_path)
    monkeypatch.setattr(brain_mod.httpx, "post", lambda *a, **k: _Resp(
        _oai(content="ok", usage={"prompt_tokens": 1000, "completion_tokens": 500})))
    b = Brain("http://x", "api:anthropic/claude-3.5-sonnet", db, api_key="sk")
    b.ask(b.new_history(), "hi")
    bucket = b.usage_by_model["api:anthropic/claude-3.5-sonnet"]
    assert bucket["prompt_tokens"] == 1000 and bucket["completion_tokens"] == 500
    cost = brain_mod.estimate_cost(b.usage_by_model)
    assert cost["billed_tokens"] == 1500 and cost["cost_usd"] > 0 and not cost["unpriced"]


def test_team_specialists_inherit_remote_config(tmp_path):
    from types import SimpleNamespace
    from ai.specialists import Supervisor
    db = _db(tmp_path)
    cfg = SimpleNamespace(ollama_host="http://x", ollama_model="api:openai/gpt-4o-mini",
                          ollama_model_hard="api:openai/gpt-4o-mini",
                          api_base="https://openrouter.ai/api/v1", api_key="sk-test")
    sup = Supervisor(cfg, db)
    assert sup.brains() and all(b._is_remote() for b in sup.brains())   # every specialist is remote


def test_remote_http_error_is_clean_and_keyless(tmp_path, monkeypatch):
    db = _db(tmp_path)

    def boom(url, json=None, headers=None, timeout=None):
        raise httpx.HTTPStatusError(
            "x", request=httpx.Request("POST", url),
            response=httpx.Response(401, request=httpx.Request("POST", url)))

    monkeypatch.setattr(brain_mod.httpx, "post", boom)
    b = Brain("http://x", "api:openai/gpt-4o", db, api_key="sk-secret", retries=0)
    try:
        b.ask(b.new_history(), "hi")
        assert False, "expected failure"
    except brain_mod.OllamaUnavailable as exc:
        assert "401" in str(exc) and "sk-secret" not in str(exc)   # key never leaked
