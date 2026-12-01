"""Contract tests for all LLMProvider adapters.

One test suite, same scenarios, every adapter.  Uses HTTP mocks (pytest-mock +
unittest.mock or httpx respx) so no real API keys or network are needed.

Scenarios tested per adapter:
  1. short_message  — user sends a one-line question; model replies with text
  2. tool_call      — model decides to call a tool; we check the tool_calls list
  3. network_error  — the HTTP layer raises an error; ProviderError is raised
  4. long_message   — message list exceeds a typical token budget; still returns ok

Security checks:
  5. confidential_dept_block — api:* model raises ModelBlockedError when dept='confidential'
  6. audit_hook — record_audit() is called for external providers (anthropic, openai)
  7. key_not_logged — ANTHROPIC_API_KEY is never written to log output
"""
from __future__ import annotations

import json
import logging
from typing import Any
from unittest.mock import MagicMock, patch, PropertyMock

import httpx
import pytest

from ai.providers.base import ChatResult, LLMProvider, ModelBlockedError, ProviderError
from ai.providers.anthropic import AnthropicProvider
from ai.providers.ollama import OllamaProvider
from ai.providers.openai import OpenAIProvider


# ---------------------------------------------------------------------------
# Fixtures: mock Brain
# ---------------------------------------------------------------------------

def _make_brain(
    *,
    model: str = "qwen2.5:3b",
    last_usage: dict | None = None,
    chat_return: dict | None = None,
    raise_exc: Exception | None = None,
) -> MagicMock:
    """Build a minimal Brain mock that returns a fixed _chat() result."""
    brain = MagicMock()
    brain.model = model
    brain.temperature = 0.2
    brain.last_usage = last_usage or {"prompt_tokens": 10, "completion_tokens": 5}
    brain.api_key = None
    brain.api_base = "https://openrouter.ai/api/v1"

    if raise_exc is not None:
        brain._chat.side_effect = raise_exc
    else:
        brain._chat.return_value = chat_return or {
            "role": "assistant",
            "content": "Hello!",
        }
    return brain


# ---------------------------------------------------------------------------
# Helpers: build Anthropic HTTP responses
# ---------------------------------------------------------------------------

def _anthropic_text_response(text: str = "Hello from Anthropic!") -> dict:
    return {
        "id": "msg_01",
        "type": "message",
        "role": "assistant",
        "content": [{"type": "text", "text": text}],
        "usage": {"input_tokens": 15, "output_tokens": 8},
        "stop_reason": "end_turn",
    }


def _anthropic_tool_response(tool_name: str = "get_node_status",
                              arguments: dict | None = None) -> dict:
    return {
        "id": "msg_02",
        "type": "message",
        "role": "assistant",
        "content": [
            {"type": "tool_use", "id": "call_1", "name": tool_name,
             "input": arguments or {"node_id": "ap-1"}},
        ],
        "usage": {"input_tokens": 20, "output_tokens": 10},
        "stop_reason": "tool_use",
    }


# ---------------------------------------------------------------------------
# 1. Short message — all three adapters return text
# ---------------------------------------------------------------------------

class TestShortMessage:
    def test_ollama_short(self):
        brain = _make_brain(chat_return={"role": "assistant", "content": "สวัสดี"})
        provider = OllamaProvider(brain)
        result = provider.chat([{"role": "user", "content": "สวัสดี"}])
        assert isinstance(result, ChatResult)
        assert result.text == "สวัสดี"
        assert result.tool_calls == []
        assert isinstance(result.usage, dict)

    def test_anthropic_short(self):
        with patch("httpx.post") as mock_post:
            mock_post.return_value = _mock_response(200, _anthropic_text_response())
            provider = AnthropicProvider(api_key="sk-test")
            result = provider.chat([{"role": "user", "content": "Hi"}])
        assert result.text == "Hello from Anthropic!"
        assert result.tool_calls == []
        assert result.usage == {"in": 15, "out": 8}

    def test_openai_short(self):
        brain = _make_brain(
            model="api:openai/gpt-4o-mini",
            chat_return={"role": "assistant", "content": "GPT answer"},
        )
        brain.api_key = "sk-openrouter-test"
        provider = OpenAIProvider(brain, api_key="sk-openrouter-test")
        result = provider.chat([{"role": "user", "content": "Hello?"}])
        assert result.text == "GPT answer"


# ---------------------------------------------------------------------------
# 2. Tool call — adapter returns non-empty tool_calls
# ---------------------------------------------------------------------------

class TestToolCall:
    def test_ollama_tool_call(self):
        brain = _make_brain(chat_return={
            "role": "assistant",
            "content": "",
            "tool_calls": [{"function": {"name": "ping", "arguments": {"host": "10.0.0.1"}}}],
        })
        provider = OllamaProvider(brain)
        result = provider.chat(
            [{"role": "user", "content": "ping ap-1"}],
            tools=[{"function": {"name": "ping", "description": "ping a host",
                                 "parameters": {"type": "object",
                                                "properties": {"host": {"type": "string"}}}}}],
        )
        assert len(result.tool_calls) == 1
        assert result.tool_calls[0]["name"] == "ping"
        assert result.tool_calls[0]["arguments"] == {"host": "10.0.0.1"}

    def test_anthropic_tool_call(self):
        with patch("httpx.post") as mock_post:
            mock_post.return_value = _mock_response(
                200, _anthropic_tool_response("get_node_status", {"node_id": "ap-1"}))
            provider = AnthropicProvider(api_key="sk-test")
            result = provider.chat(
                [{"role": "user", "content": "status of ap-1?"}],
                tools=[{"function": {"name": "get_node_status",
                                     "parameters": {"type": "object",
                                                    "properties": {"node_id": {"type": "string"}}}}}],
            )
        assert len(result.tool_calls) == 1
        assert result.tool_calls[0]["name"] == "get_node_status"
        assert result.tool_calls[0]["arguments"]["node_id"] == "ap-1"

    def test_openai_tool_call(self):
        brain = _make_brain(
            model="api:openai/gpt-4o-mini",
            chat_return={
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"function": {"name": "list_nodes", "arguments": '{"dept": "it"}'}}
                ],
            },
        )
        brain.api_key = "sk-test"
        provider = OpenAIProvider(brain, api_key="sk-test")
        result = provider.chat([{"role": "user", "content": "list it nodes"}])
        assert result.tool_calls[0]["name"] == "list_nodes"
        assert result.tool_calls[0]["arguments"]["dept"] == "it"


# ---------------------------------------------------------------------------
# 3. Network error — ProviderError is raised
# ---------------------------------------------------------------------------

class TestNetworkError:
    def test_ollama_network_error(self):
        from ai.brain import OllamaUnavailable
        brain = _make_brain(raise_exc=OllamaUnavailable("connection refused"))
        provider = OllamaProvider(brain)
        with pytest.raises(ProviderError, match="connection refused"):
            provider.chat([{"role": "user", "content": "hi"}])

    def test_anthropic_network_error(self):
        with patch("httpx.post", side_effect=httpx.ConnectError("refused")):
            provider = AnthropicProvider(api_key="sk-test")
            with pytest.raises(ProviderError, match="anthropic unreachable"):
                provider.chat([{"role": "user", "content": "hi"}])

    def test_anthropic_401_error(self):
        resp = _mock_response(401, {"error": {"message": "Invalid auth"}})
        with patch("httpx.post", side_effect=httpx.HTTPStatusError(
                "401", request=MagicMock(), response=resp)):
            provider = AnthropicProvider(api_key="bad-key")
            with pytest.raises(ProviderError, match="401"):
                provider.chat([{"role": "user", "content": "hi"}])

    def test_openai_network_error(self):
        from ai.brain import OllamaUnavailable
        brain = _make_brain(
            model="api:openai/gpt-4o-mini",
            raise_exc=OllamaUnavailable("timeout"),
        )
        brain.api_key = "sk-test"
        provider = OpenAIProvider(brain, api_key="sk-test")
        with pytest.raises(ProviderError, match="timeout"):
            provider.chat([{"role": "user", "content": "hi"}])


# ---------------------------------------------------------------------------
# 4. Long message — provider handles message list without crashing
# ---------------------------------------------------------------------------

class TestLongMessage:
    def _long_messages(self, turns: int = 20) -> list[dict]:
        msgs = [{"role": "system", "content": "You are CHENG."}]
        for i in range(turns):
            msgs.append({"role": "user", "content": f"turn {i}: " + "x" * 300})
            msgs.append({"role": "assistant", "content": f"reply {i}"})
        msgs.append({"role": "user", "content": "final question"})
        return msgs

    def test_ollama_long(self):
        brain = _make_brain(chat_return={"role": "assistant", "content": "done"})
        provider = OllamaProvider(brain)
        result = provider.chat(self._long_messages())
        assert result.text == "done"

    def test_anthropic_long(self):
        with patch("httpx.post") as mock_post:
            mock_post.return_value = _mock_response(200, _anthropic_text_response("ok"))
            provider = AnthropicProvider(api_key="sk-test")
            result = provider.chat(self._long_messages())
        assert result.text == "ok"

    def test_openai_long(self):
        brain = _make_brain(
            model="api:openai/gpt-4o-mini",
            chat_return={"role": "assistant", "content": "openai done"},
        )
        brain.api_key = "sk-test"
        provider = OpenAIProvider(brain, api_key="sk-test")
        result = provider.chat(self._long_messages())
        assert result.text == "openai done"


# ---------------------------------------------------------------------------
# 5. Confidential department block — api:* models must be blocked
# ---------------------------------------------------------------------------

class TestConfidentialDeptBlock:
    def test_ollama_api_model_blocked_for_confidential(self):
        """OllamaProvider with an api: model must refuse confidential dept requests."""
        brain = _make_brain(model="api:openrouter/some-model")
        provider = OllamaProvider(brain)
        with pytest.raises(ModelBlockedError):
            provider.chat(
                [{"role": "user", "content": "secret report"}],
                dept="confidential",
            )

    def test_ollama_local_model_allowed_for_confidential(self):
        """A plain local model (no api: prefix) is always allowed."""
        brain = _make_brain(
            model="qwen2.5:3b",
            chat_return={"role": "assistant", "content": "local answer"},
        )
        provider = OllamaProvider(brain)
        result = provider.chat(
            [{"role": "user", "content": "secret"}],
            dept="confidential",
        )
        assert result.text == "local answer"

    def test_openai_blocked_for_confidential(self):
        """OpenAIProvider always uses api: prefix — must block confidential dept."""
        brain = _make_brain(model="api:openai/gpt-4o-mini")
        brain.api_key = "sk-test"
        provider = OpenAIProvider(brain, api_key="sk-test")
        with pytest.raises(ModelBlockedError):
            provider.chat(
                [{"role": "user", "content": "payroll data"}],
                dept="confidential",
            )

    def test_anthropic_blocked_indirectly_via_base(self):
        """AnthropicProvider.check_dept_policy blocks api: prefix models."""
        provider = AnthropicProvider(api_key="sk-test")
        # Anthropic model names don't start with "api:" so they are NOT blocked.
        # Verify that a model with the prefix would be blocked.
        from ai.providers.base import ModelBlockedError
        with pytest.raises(ModelBlockedError):
            provider.check_dept_policy("api:anthropic/claude-3", "confidential")


# ---------------------------------------------------------------------------
# 6. Audit hook — external providers call record_audit before the request
# ---------------------------------------------------------------------------

class TestAuditHook:
    def test_anthropic_calls_audit(self, caplog):
        with caplog.at_level(logging.INFO, logger="ai.providers.base"):
            with patch("httpx.post") as mock_post:
                mock_post.return_value = _mock_response(200, _anthropic_text_response())
                provider = AnthropicProvider(api_key="sk-test")
                provider.chat([{"role": "user", "content": "test"}])
        assert any("AUDIT external_llm_call" in r.message for r in caplog.records)
        assert any("anthropic" in r.message for r in caplog.records)

    def test_openai_calls_audit(self, caplog):
        brain = _make_brain(
            model="api:openai/gpt-4o-mini",
            chat_return={"role": "assistant", "content": "ok"},
        )
        brain.api_key = "sk-test"
        with caplog.at_level(logging.INFO, logger="ai.providers.base"):
            provider = OpenAIProvider(brain, api_key="sk-test")
            provider.chat([{"role": "user", "content": "test"}])
        assert any("AUDIT external_llm_call" in r.message for r in caplog.records)

    def test_ollama_does_not_audit(self, caplog):
        """Local ollama does NOT produce an audit record (no data leaves the machine)."""
        brain = _make_brain(chat_return={"role": "assistant", "content": "local"})
        with caplog.at_level(logging.INFO, logger="ai.providers.base"):
            provider = OllamaProvider(brain)
            provider.chat([{"role": "user", "content": "hi"}])
        assert not any("AUDIT external_llm_call" in r.message for r in caplog.records)


# ---------------------------------------------------------------------------
# 7. Key not logged — API key must never appear in log output
# ---------------------------------------------------------------------------

class TestKeyNotLogged:
    def test_anthropic_key_not_in_logs(self, caplog):
        secret = "sk-ant-super-secret-key-12345"
        with caplog.at_level(logging.DEBUG):
            with patch("httpx.post") as mock_post:
                mock_post.return_value = _mock_response(200, _anthropic_text_response())
                provider = AnthropicProvider(api_key=secret)
                provider.chat([{"role": "user", "content": "hi"}])
        log_text = "\n".join(r.message for r in caplog.records)
        assert secret not in log_text, "API key leaked into log output"

    def test_openai_key_not_in_logs(self, caplog):
        secret = "sk-openrouter-secret-9999"
        brain = _make_brain(
            model="api:openai/gpt-4o-mini",
            chat_return={"role": "assistant", "content": "ok"},
        )
        with caplog.at_level(logging.DEBUG):
            provider = OpenAIProvider(brain, api_key=secret)
            provider.chat([{"role": "user", "content": "hi"}])
        log_text = "\n".join(r.message for r in caplog.records)
        assert secret not in log_text, "API key leaked into log output"


# ---------------------------------------------------------------------------
# 8. claude_cli is now live (T-05 unblocked)
# ---------------------------------------------------------------------------

class TestClaudeCliBlocked:
    def test_claude_cli_instantiates(self):
        # T-05 unblocked: ClaudeCliProvider() must no longer raise.
        from ai.providers.claude_cli import ClaudeCliProvider
        p = ClaudeCliProvider()
        assert p.is_external is True


# ---------------------------------------------------------------------------
# 9. get_provider() selection
# ---------------------------------------------------------------------------

class TestGetProvider:
    def test_default_is_ollama(self, monkeypatch):
        monkeypatch.delenv("FM_LLM_PROVIDER", raising=False)
        brain = _make_brain()
        from ai.providers import get_provider
        from ai.providers.ollama import OllamaProvider
        p = get_provider(brain)
        assert isinstance(p, OllamaProvider)

    def test_explicit_ollama(self, monkeypatch):
        monkeypatch.setenv("FM_LLM_PROVIDER", "ollama")
        brain = _make_brain()
        from ai.providers import get_provider
        from ai.providers.ollama import OllamaProvider
        p = get_provider(brain)
        assert isinstance(p, OllamaProvider)

    def test_explicit_anthropic(self, monkeypatch):
        monkeypatch.setenv("FM_LLM_PROVIDER", "anthropic")
        from ai.providers import get_provider
        from ai.providers.anthropic import AnthropicProvider
        p = get_provider()
        assert isinstance(p, AnthropicProvider)

    def test_explicit_openai(self, monkeypatch):
        monkeypatch.setenv("FM_LLM_PROVIDER", "openai")
        brain = _make_brain(model="api:openai/gpt-4o-mini")
        brain.api_key = "sk-test"
        from ai.providers import get_provider
        from ai.providers.openai import OpenAIProvider
        p = get_provider(brain)
        assert isinstance(p, OpenAIProvider)

    def test_unknown_raises(self, monkeypatch):
        monkeypatch.setenv("FM_LLM_PROVIDER", "magic_llm")
        from ai.providers import get_provider
        with pytest.raises(ValueError, match="Unknown FM_LLM_PROVIDER"):
            get_provider()

    def test_claude_cli_returns_provider(self, monkeypatch):
        # T-05 unblocked: get_provider("claude_cli") must return a ClaudeCliProvider.
        monkeypatch.setenv("FM_LLM_PROVIDER", "claude_cli")
        from ai.providers import get_provider
        from ai.providers.claude_cli import ClaudeCliProvider
        p = get_provider()
        assert isinstance(p, ClaudeCliProvider)


# ---------------------------------------------------------------------------
# 10. LLMProvider ABC — cannot be instantiated directly
# ---------------------------------------------------------------------------

class TestABC:
    def test_cannot_instantiate_base(self):
        with pytest.raises(TypeError):
            LLMProvider()  # type: ignore[abstract]

    def test_chat_result_to_dict(self):
        r = ChatResult(text="hi", tool_calls=[], usage={"in": 1, "out": 2})
        d = r.to_dict()
        assert d["text"] == "hi"
        assert d["usage"] == {"in": 1, "out": 2}


# ---------------------------------------------------------------------------
# Utility
# ---------------------------------------------------------------------------

def _mock_response(status: int, body: dict) -> MagicMock:
    """Build an httpx.Response-like mock."""
    resp = MagicMock(spec=httpx.Response)
    resp.status_code = status
    resp.json.return_value = body
    if status >= 400:
        resp.raise_for_status.side_effect = httpx.HTTPStatusError(
            str(status), request=MagicMock(), response=resp)
    else:
        resp.raise_for_status.return_value = None
    return resp
