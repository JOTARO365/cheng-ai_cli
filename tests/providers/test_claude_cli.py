"""Tests for ClaudeCliProvider (T-05 claude_cli unblock + T-80).

All tests use a fake LaneRunner to avoid WSL/Claude CLI dependency.
"""
from __future__ import annotations

import asyncio
import sys
import textwrap
import tempfile
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from ai.providers.base import ChatResult, ProviderError
from ai.providers.claude_cli import ClaudeCliProvider
from floormon.lanes.runner import LaneResult, LaneError, LaneRunner


# ---------------------------------------------------------------------------
# Fake LaneRunner helpers
# ---------------------------------------------------------------------------

def _make_fake_runner(
    *,
    health_ok: bool = True,
    health_logged_in: bool = True,
    health_plan_line: str = "Sign-in ends: 2026-12-31",
    health_error_code: str = "",
    chat_ok: bool = True,
    chat_text: str = "Analysis complete",
    chat_error_code: str = "",
    chat_error_detail: str = "",
    raise_lane_error: LaneError | None = None,
) -> MagicMock:
    """Build a mock LaneRunner that returns fixed responses."""
    runner = MagicMock(spec=LaneRunner)

    async def fake_submit(template_id: str, **kwargs: Any) -> Any:
        if raise_lane_error is not None:
            raise raise_lane_error
        return uuid4()

    async def fake_result(job_id: Any) -> LaneResult:
        # Determine kind from last submitted template
        if template_id_holder[0] == "claude.health":
            return LaneResult(
                job_id=job_id, ok=health_ok, kind="health",
                logged_in=health_logged_in, plan_line=health_plan_line,
                error_code=health_error_code,
            )
        return LaneResult(
            job_id=job_id, ok=chat_ok, kind="claude",
            result_text=chat_text,
            usage={"in": 10, "out": 5},
            error_code=chat_error_code,
            error_detail=chat_error_detail,
        )

    template_id_holder: list[str] = [""]

    async def tracking_submit(template_id: str, **kwargs: Any) -> Any:
        template_id_holder[0] = template_id
        return await fake_submit(template_id, **kwargs)

    runner.submit = tracking_submit
    runner.result = fake_result
    return runner


def _make_provider(**kwargs: Any) -> ClaudeCliProvider:
    runner = _make_fake_runner(**kwargs)
    return ClaudeCliProvider(runner=runner)


# ---------------------------------------------------------------------------
# 1. Normal chat returns ChatResult
# ---------------------------------------------------------------------------

class TestNormalChat:
    def test_chat_returns_chat_result(self):
        p = _make_provider(chat_ok=True, chat_text="Root cause: overload")
        result = p.chat([{"role": "user", "content": "Analyse this"}])
        assert isinstance(result, ChatResult)
        assert "overload" in result.text
        assert result.tool_calls == []
        assert isinstance(result.usage, dict)

    def test_chat_extracts_last_user_message(self):
        p = _make_provider(chat_ok=True, chat_text="ok")
        # Multiple messages — last user message should be used
        result = p.chat([
            {"role": "system", "content": "You are IT support"},
            {"role": "user", "content": "first message"},
            {"role": "assistant", "content": "reply"},
            {"role": "user", "content": "second message"},
        ])
        assert result.text == "ok"

    def test_chat_uses_system_message(self):
        p = _make_provider(chat_ok=True, chat_text="ok")
        result = p.chat([
            {"role": "system", "content": "Be concise"},
            {"role": "user", "content": "hello"},
        ])
        assert result.text == "ok"


# ---------------------------------------------------------------------------
# 2. not_logged_in raises ProviderError
# ---------------------------------------------------------------------------

class TestAuthErrors:
    def test_not_logged_in_raises(self):
        p = _make_provider(
            chat_ok=False,
            chat_error_code="not_logged_in",
            chat_error_detail="Not logged in",
        )
        with pytest.raises(ProviderError) as exc_info:
            p.chat([{"role": "user", "content": "hi"}])
        assert "not_logged_in" in str(exc_info.value)

    def test_limit_raises(self):
        p = _make_provider(
            chat_ok=False,
            chat_error_code="limit",
            chat_error_detail="You've hit your session limit",
        )
        with pytest.raises(ProviderError) as exc_info:
            p.chat([{"role": "user", "content": "hi"}])
        assert "limit" in str(exc_info.value)

    def test_lane_error_raises_provider_error(self):
        runner = MagicMock(spec=LaneRunner)

        async def bad_submit(*a: Any, **kw: Any) -> Any:
            raise LaneError("wsl not found", code="error")

        runner.submit = bad_submit
        p = ClaudeCliProvider(runner=runner)

        with pytest.raises(ProviderError):
            p.chat([{"role": "user", "content": "hi"}])


# ---------------------------------------------------------------------------
# 3. health() returns bool
# ---------------------------------------------------------------------------

class TestHealth:
    def test_health_logged_in(self):
        p = _make_provider(health_ok=True, health_logged_in=True)
        assert p.health() is True

    def test_health_not_logged_in(self):
        p = _make_provider(health_ok=True, health_logged_in=False)
        assert p.health() is False

    def test_health_returns_false_on_error(self):
        runner = MagicMock(spec=LaneRunner)

        async def bad_submit(*a: Any, **kw: Any) -> Any:
            raise LaneError("wsl failure", code="error")

        runner.submit = bad_submit
        p = ClaudeCliProvider(runner=runner)
        assert p.health() is False


# ---------------------------------------------------------------------------
# 4. health_detail() returns state dict
# ---------------------------------------------------------------------------

class TestHealthDetail:
    def test_connected_state(self):
        p = _make_provider(
            health_ok=True, health_logged_in=True,
            health_plan_line="Sign-in ends: 2026-12-31",
        )
        d = p.health_detail()
        assert d["state"] == "connected"
        assert "2026-12-31" in d["plan_line"]

    def test_not_connected_state(self):
        p = _make_provider(health_ok=True, health_logged_in=False)
        d = p.health_detail()
        assert d["state"] == "not_connected"

    def test_limit_state(self):
        p = _make_provider(health_ok=False, health_error_code="limit")
        d = p.health_detail()
        assert d["state"] == "limit"

    def test_not_installed_on_lane_error(self):
        runner = MagicMock(spec=LaneRunner)

        async def bad_submit(*a: Any, **kw: Any) -> Any:
            raise LaneError("wsl not found")

        runner.submit = bad_submit
        p = ClaudeCliProvider(runner=runner)
        d = p.health_detail()
        assert d["state"] == "not_installed"

    def test_plan_line_never_includes_email(self):
        # plan_line must only return date/expiry info, never email or token
        p = _make_provider(
            health_ok=True, health_logged_in=True,
            health_plan_line="Sign-in ends: 2026-12-31",
        )
        d = p.health_detail()
        # Simple check: no @ symbol (email) in plan_line
        assert "@" not in d.get("plan_line", "")


# ---------------------------------------------------------------------------
# 5. Budget guard
# ---------------------------------------------------------------------------

class TestBudgetGuard:
    def test_budget_exceeded_raises(self):
        import time

        p = _make_provider(chat_ok=True, chat_text="ok")
        # Fill up the budget (patch _MAX_CALLS_PER_HOUR with a small value)
        with patch("ai.providers.claude_cli._MAX_CALLS_PER_HOUR", 2):
            # First two calls succeed
            p.chat([{"role": "user", "content": "1"}])
            p.chat([{"role": "user", "content": "2"}])
            # Third call exceeds budget
            with pytest.raises(ProviderError) as exc_info:
                p.chat([{"role": "user", "content": "3"}])
            assert "budget" in str(exc_info.value).lower() or "limit" in str(exc_info.value).lower()

    def test_budget_resets_after_hour(self):
        """Calls older than 1 hour should not count toward the limit."""
        import time

        p = _make_provider(chat_ok=True, chat_text="ok")
        with patch("ai.providers.claude_cli._MAX_CALLS_PER_HOUR", 1):
            # Manually fill the bucket with an old timestamp
            p._call_times.append(time.monotonic() - 3700.0)  # 1h+ ago
            # This call should succeed because the old one is expired
            result = p.chat([{"role": "user", "content": "fresh"}])
            assert result.text == "ok"


# ---------------------------------------------------------------------------
# 6. Contract: is_external = True
# ---------------------------------------------------------------------------

class TestContractFlags:
    def test_is_external_true(self):
        runner = MagicMock(spec=LaneRunner)
        p = ClaudeCliProvider(runner=runner)
        assert p.is_external is True


# ---------------------------------------------------------------------------
# 7. [FX-86] health_detail works from async context (no nested event loop)
# ---------------------------------------------------------------------------

class TestHealthDetailFromAsyncContext:
    """[FX-86] health_detail() must not raise 'This event loop is already running'
    when called from within an asyncio event loop (e.g. a FastAPI route)."""

    def test_health_detail_works_from_async_context(self):
        """Run health_detail() while an event loop is already running."""
        p = _make_provider(health_ok=True, health_logged_in=True)

        result: dict = {}
        exc_holder: list = []

        async def run_inside_loop():
            # health_detail() is sync and must work even though we're inside a loop
            try:
                d = p.health_detail()
                result["state"] = d["state"]
            except RuntimeError as e:
                exc_holder.append(str(e))

        asyncio.run(run_inside_loop())

        assert not exc_holder, (
            f"health_detail() raised RuntimeError from async context: {exc_holder}. "
            "It must use asyncio.to_thread or a background thread instead of "
            "asyncio.new_event_loop().run_until_complete()."
        )
        assert result.get("state") == "connected"

    def test_health_works_from_async_context(self):
        """health() bool must also work inside a running event loop."""
        p = _make_provider(health_ok=True, health_logged_in=True)

        results: list = []
        exc_holder: list = []

        async def run_inside_loop():
            try:
                ok = p.health()
                results.append(ok)
            except RuntimeError as e:
                exc_holder.append(str(e))

        asyncio.run(run_inside_loop())

        assert not exc_holder, (
            f"health() raised RuntimeError from async context: {exc_holder}"
        )
        assert results == [True]


# ---------------------------------------------------------------------------
# 8. [FX-86] auth_mode is passed through to lane job
# ---------------------------------------------------------------------------

class TestAuthModePassthrough:
    """[FX-86] ClaudeCliProvider must pass auth_mode to the lane job.
    Default is 'subscription'; explicit 'api_key' must also work."""

    def test_default_auth_mode_subscription(self):
        """When no auth_mode is configured, job should contain auth_mode=subscription."""
        submitted_kwargs: list[dict] = []

        runner = MagicMock(spec=LaneRunner)

        async def capture_submit(template_id: str, **kwargs: Any) -> Any:
            submitted_kwargs.append({"template_id": template_id, **kwargs})
            return uuid4()

        async def fake_result(job_id: Any) -> LaneResult:
            return LaneResult(
                job_id=job_id, ok=True, kind="claude",
                result_text="ok", usage={"in": 1, "out": 1},
            )

        runner.submit = capture_submit
        runner.result = fake_result

        p = ClaudeCliProvider(runner=runner)
        p.chat([{"role": "user", "content": "hi"}])

        assert submitted_kwargs, "submit was not called"
        kwargs = submitted_kwargs[0]
        auth_mode = kwargs.get("auth_mode", "MISSING")
        assert auth_mode == "subscription", (
            f"Expected auth_mode='subscription' in job, got {auth_mode!r}"
        )
