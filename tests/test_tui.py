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


def test_tui_slash_menu_filters_and_completes_command():
    """Typing / opens the arrow-selectable command menu; it filters as you type and
    Tab completes the highlighted command into the line."""
    from cheng_tui import JotaroTUI

    async def go():
        app = JotaroTUI()
        async with app.run_test() as pilot:
            await pilot.pause()
            p = app.query_one("#prompt")
            p.value = "/"
            await pilot.pause()
            assert app.menu.display and "/help" in [v for v, _ in app._menu_opts]
            p.value = "/m"                         # narrows to /model + /memory
            await pilot.pause()
            assert set(v for v, _ in app._menu_opts) == {"/model", "/memory"}
            p.value = "/mem"                       # narrows to /memory only
            await pilot.pause()
            p.focus()
            await pilot.press("tab")               # Tab completes (no-arg cmd) -> fills + closes
            await pilot.pause()
            assert p.value == "/memory" and not app.menu.display

    asyncio.run(go())


def test_tui_enter_runs_command_and_keeps_focus():
    """Enter RUNS the command in one press (not two) and the prompt is cleared + refocused
    so the user can keep typing — the field never goes dead."""
    from cheng_tui import JotaroTUI

    async def go():
        app = JotaroTUI()
        async with app.run_test() as pilot:
            await pilot.pause()
            p = app.query_one("#prompt")
            p.value = "/status"                    # a no-arg command, menu open
            await pilot.pause()
            p.focus()
            await pilot.press("enter")             # one Enter runs it
            await pilot.pause()
            assert p.value == "" and not app.menu.display and app.focused is p
            for ch in "hi":                        # and typing works right after
                await pilot.press(ch)
            await pilot.pause()
            assert p.value == "hi"

    asyncio.run(go())


def test_tui_tab_keeps_focus_on_prompt():
    """Regression: Tab must never move focus off the prompt (it used to strand focus on
    the log/menu after /model + Tab, making the app feel frozen)."""
    from cheng_tui import JotaroTUI

    async def go():
        app = JotaroTUI()
        async with app.run_test() as pilot:
            await pilot.pause()
            app._models_cache = ["qwen2.5:3b", "qwen2.5-coder:3b"]
            p = app.query_one("#prompt")
            p.value = "/model"; await pilot.pause(); p.focus()
            await pilot.press("tab")          # accept /model -> "/model " (opens model list)
            await pilot.pause()
            assert p.value == "/model " and app.focused is p, (p.value, app.focused)
            # close the menu, then a stray Tab must still leave focus on the prompt
            p.value = "hello"; await pilot.pause()
            assert not app.menu.display
            await pilot.press("tab"); await pilot.pause()
            assert app.focused is p

    asyncio.run(go())


def test_tui_shift_tab_cycles_permission_mode():
    from cheng_tui import JotaroTUI

    async def go():
        app = JotaroTUI()
        async with app.run_test() as pilot:
            await pilot.pause()
            assert app.perm_mode == "normal"
            for expected in ["accept-edits", "auto", "plan", "normal"]:
                await pilot.press("shift+tab")
                await pilot.pause()
                assert app.perm_mode == expected

    asyncio.run(go())


def test_tui_confirm_respects_mode():
    """plan blocks writes, auto allows all, accept-edits auto-approves file edits."""
    from cheng_tui import JotaroTUI
    app = JotaroTUI()
    app.perm_mode = "auto"
    assert app._confirm("run_command", {"command": "ls"}) is True
    app.perm_mode = "plan"
    assert app._confirm("edit_file", {"path": "x"}) is False
    app.perm_mode = "accept-edits"
    assert app._confirm("edit_file", {"path": "x"}) is True


def test_tui_model_menu_inserts_choice():
    """/model opens the pulled-model list; ↓ then Enter inserts /model <name>."""
    from cheng_tui import JotaroTUI

    async def go():
        app = JotaroTUI()
        async with app.run_test() as pilot:
            await pilot.pause()
            app._models_cache = ["qwen2.5:3b", "qwen2.5-coder:3b"]  # avoid a live ollama call
            p = app.query_one("#prompt")
            p.value = "/model "
            await pilot.pause()
            assert app._menu_kind == "model" and app.menu.display
            p.focus()
            await pilot.press("down")              # menu navigation, not history recall
            await pilot.pause()
            assert app.menu.highlighted == 1
            await pilot.press("tab")               # Tab completes the pick into the line
            await pilot.pause()
            assert p.value == "/model qwen2.5-coder:3b" and not app.menu.display

    asyncio.run(go())
