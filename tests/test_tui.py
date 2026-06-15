"""Smoke tests for the Textual TUI (cheng_tui). Headless via Textual's run_test."""
from __future__ import annotations

import asyncio


def test_tui_constructs():
    from cheng_tui import JotaroTUI
    app = JotaroTUI()
    assert app.brain is not None and app.history


def test_tui_status_command_runs_headless():
    from cheng_tui import JotaroTUI

    async def go():
        app = JotaroTUI()
        async with app.run_test() as pilot:
            await pilot.pause()
            app.query_one("#prompt").value = "/status"   # no model call
            await pilot.press("enter")
            await pilot.pause()
            # the conversation log received output without crashing
            assert app.query_one("#chat") is not None

    asyncio.run(go())


def test_tui_prompt_history_recall():
    """↑ walks back through past prompts, ↓ walks forward and off the end clears."""
    from cheng_tui import JotaroTUI

    async def go():
        app = JotaroTUI()
        async with app.run_test() as pilot:
            await pilot.pause()
            p = app.query_one("#prompt")
            p.seed([])                       # isolate from any resumed-session history
            p.remember("first")
            p.remember("second")
            p.focus()
            await pilot.pause()
            await pilot.press("up")          # -> most recent
            assert p.value == "second"
            await pilot.press("up")          # -> older
            assert p.value == "first"
            await pilot.press("up")          # already at the oldest, stays put
            assert p.value == "first"
            await pilot.press("down")        # -> newer
            assert p.value == "second"
            await pilot.press("down")        # -> off the end = fresh empty line
            assert p.value == ""

    asyncio.run(go())


def test_tui_router_enabled_when_hard_model_differs(monkeypatch):
    monkeypatch.setenv("OLLAMA_MODEL", "qwen3.5:4b")
    monkeypatch.setenv("OLLAMA_MODEL_HARD", "qwen2.5-coder:3b")
    from cheng_tui import JotaroTUI
    app = JotaroTUI()
    assert app.router is not None and app.router.enabled


def test_tui_router_off_when_models_same(monkeypatch):
    monkeypatch.setenv("OLLAMA_MODEL", "qwen2.5:3b")
    monkeypatch.setenv("OLLAMA_MODEL_HARD", "qwen2.5:3b")
    from cheng_tui import JotaroTUI
    app = JotaroTUI()
    assert app.router is None
