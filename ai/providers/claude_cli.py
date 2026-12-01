"""claude_cli adapter — calls the Claude CLI via LaneRunner (T-80 / T-05 unblock).

The CLI runs in WSL as fm-claude (see docs/CLAUDE_LANE.md).
Control-plane code must NEVER call `claude` directly.

Error codes raised as ProviderError (passed as the second arg for callers that
inspect it, though ProviderError inherits RuntimeError and doesn't define a
code slot — callers should catch ProviderError and inspect str(exc)):
  "not_logged_in"  — CLI not logged in or session expired
  "limit"          — session/weekly limit hit
  "budget"         — FM_CLAUDE_MAX_CALLS_PER_HOUR exceeded
  "error"          — any other failure

Budget guard: FM_CLAUDE_MAX_CALLS_PER_HOUR (default 20) prevents runaway usage.

FX-86 fix: sync methods (chat/health/health_detail) run their async coroutines in a
background thread so they work correctly even when called from an asyncio event loop
(e.g. a FastAPI route).  asyncio.new_event_loop().run_until_complete() fails with
"This event loop is already running" if called from within any running loop.
"""
from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from ai.providers.base import ChatResult, LLMProvider, ProviderError
from floormon.lanes.runner import LaneRunner, LaneError

log = logging.getLogger(__name__)

_MAX_CALLS_PER_HOUR = int(os.getenv("FM_CLAUDE_MAX_CALLS_PER_HOUR", "20"))
_DEFAULT_MODEL = os.getenv("FM_CLAUDE_MODEL", "claude-opus-4-5")
# Default auth mode: "subscription" (no --bare) or "api_key" (--bare + ANTHROPIC_API_KEY)
_DEFAULT_AUTH_MODE = os.getenv("FM_CLAUDE_AUTH_MODE", "subscription")

# Single shared thread-pool for running async lane ops from sync callers.
# WHY: each call that needs async work gets its own event loop in a fresh thread.
# Using a pool avoids the overhead of creating/destroying threads per call.
_THREAD_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="claude_cli_lane")


class ClaudeCliProvider(LLMProvider):
    """LLM provider that calls Claude via the fm-lane-claude wrapper (T-80).

    Uses LaneRunner.submit/result for every call.  The LaneRunner is
    constructed lazily on first use; pass runner= in tests to inject a fake.

    FX-86: sync public methods run async coroutines in a background thread
    (via _run_in_thread) to avoid "This event loop is already running" when
    called from FastAPI routes.
    """

    is_external = True  # data leaves the local process via WSL subprocess

    def __init__(
        self,
        *,
        model: str = _DEFAULT_MODEL,
        runner: LaneRunner | None = None,
        auth_mode: str = _DEFAULT_AUTH_MODE,
        audit_callback: Any | None = None,
    ) -> None:
        self._model = model
        self._auth_mode = auth_mode
        self._audit_callback = audit_callback or _log_audit
        # Lazy runner; replaced in tests via constructor injection
        self._runner: LaneRunner | None = runner
        # Budget guard: sliding window of call timestamps (last hour)
        self._call_times: deque[float] = deque()
        self._lock = threading.Lock()

    # ------------------------------------------------------------------
    # LLMProvider contract
    # ------------------------------------------------------------------

    def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int = 2048,
        temperature: float = 0.2,
    ) -> ChatResult:
        """Call Claude via the CLI lane and return a ChatResult.

        Raises:
            ProviderError: on not_logged_in / limit / budget / error.
        """
        self._check_budget()

        runner = self._get_runner()
        prompt = _extract_last_user(messages)
        system = _extract_system(messages)

        try:
            lr = _run_in_thread(self._call_lane(runner, prompt, system))
        except LaneError as exc:
            raise ProviderError(f"lane error: {exc}") from exc

        if not lr.ok:
            code = lr.error_code or "error"
            detail = lr.error_detail or ""
            raise ProviderError(f"{code}: {detail}")

        self._record_call()
        return ChatResult(
            text=lr.result_text,
            tool_calls=[],  # CLI lane does not support tool calls
            usage={"in": lr.usage.get("in", 0), "out": lr.usage.get("out", 0)},
        )

    def health(self) -> bool:
        """Return True if the CLI session is logged in.

        Does NOT raise; returns False on any error so callers can degrade
        gracefully.  Use health_detail() for the full state.
        """
        runner = self._get_runner()
        try:
            lr = _run_in_thread(self._health_check(runner))
        except Exception as exc:
            log.warning("claude_cli health check error: %s", exc)
            return False

        return bool(lr.ok and lr.logged_in)

    def health_detail(self) -> dict[str, Any]:
        """Return a richer health result for the /api/v1/ai/status endpoint.

        Returns dict with:
            state: "connected" | "not_connected" | "limit" | "not_installed" | "unavailable"
            plan_line: str (expiry info, never includes email/token)
        """
        runner = self._get_runner()
        try:
            lr = _run_in_thread(self._health_check(runner))
        except LaneError as exc:
            log.warning("claude_cli health_detail lane error: %s", exc)
            return {"state": "not_installed", "plan_line": ""}
        except Exception as exc:
            log.warning("claude_cli health_detail error: %s", exc)
            return {"state": "unavailable", "plan_line": ""}

        if not lr.ok:
            code = lr.error_code
            if code == "not_logged_in":
                return {"state": "not_connected", "plan_line": ""}
            if code == "limit":
                return {"state": "limit", "plan_line": ""}
            if code == "not_installed":
                return {"state": "not_installed", "plan_line": ""}
            return {"state": "unavailable", "plan_line": lr.error_detail[:100]}

        if lr.logged_in:
            return {"state": "connected", "plan_line": lr.plan_line}
        return {"state": "not_connected", "plan_line": ""}

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _get_runner(self) -> LaneRunner:
        """Return the LaneRunner, constructing it lazily on first call.

        FX-86: the runner is created with the audit_callback so every run
        is logged even when ClaudeCliProvider constructs its own runner.
        """
        if self._runner is None:
            self._runner = LaneRunner(audit_callback=self._audit_callback)
        return self._runner

    async def _call_lane(self, runner: LaneRunner, prompt: str, system: str) -> Any:
        jid = await runner.submit(
            "claude.analyze",
            prompt=prompt,
            system_prompt=system,
            model=self._model,
            kind="claude",
            auth_mode=self._auth_mode,
        )
        return await runner.result(jid)

    async def _health_check(self, runner: LaneRunner) -> Any:
        jid = await runner.submit("claude.health", kind="health")
        return await runner.result(jid)

    def _check_budget(self) -> None:
        """Raise ProviderError if hourly call budget is exceeded."""
        now = time.monotonic()
        cutoff = now - 3600.0
        with self._lock:
            while self._call_times and self._call_times[0] < cutoff:
                self._call_times.popleft()
            if len(self._call_times) >= _MAX_CALLS_PER_HOUR:
                raise ProviderError(
                    f"budget: claude_cli hourly call limit of {_MAX_CALLS_PER_HOUR} exceeded"
                )

    def _record_call(self) -> None:
        with self._lock:
            self._call_times.append(time.monotonic())


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _log_audit(job_id: Any, template_id: str, ok: bool, code: str) -> None:
    """Default audit record for a lane run (never includes prompt or reply)."""
    log.info(
        "AUDIT claude_cli lane job_id=%s template=%s ok=%s code=%s",
        job_id, template_id, ok, code,
    )

def _run_in_thread(coro: Any) -> Any:
    """Run an asyncio coroutine in a fresh background thread's event loop.

    WHY: sync provider methods (chat/health/health_detail) are called from
    FastAPI async routes.  Calling asyncio.new_event_loop().run_until_complete()
    from within any running loop raises "This event loop is already running"
    because Python's asyncio tracks the running loop per-thread and blocks
    re-entrant calls even on a *different* loop object.

    Solution: submit the coroutine to a background thread (which has no loop),
    run it there, and return the result synchronously to the caller.
    """
    result: list[Any] = []
    exc_holder: list[BaseException] = []

    def _run() -> None:
        loop = asyncio.new_event_loop()
        try:
            result.append(loop.run_until_complete(coro))
        except BaseException as e:  # noqa: BLE001
            exc_holder.append(e)
        finally:
            loop.close()

    future = _THREAD_POOL.submit(_run)
    # Wait up to 2× the default lane timeout (lane has its own inner timeout)
    future.result(timeout=120)
    if exc_holder:
        raise exc_holder[0]
    return result[0]


def _extract_last_user(messages: list[dict[str, Any]]) -> str:
    """Return the content of the last user message, or empty string."""
    for msg in reversed(messages):
        if msg.get("role") == "user":
            content = msg.get("content", "")
            if isinstance(content, str):
                return content
            if isinstance(content, list):
                return "\n".join(
                    p.get("text", "") for p in content if isinstance(p, dict)
                )
    return ""


def _extract_system(messages: list[dict[str, Any]]) -> str:
    """Return the content of the first system message, or empty string."""
    for msg in messages:
        if msg.get("role") == "system":
            content = msg.get("content", "")
            return content if isinstance(content, str) else ""
    return ""
