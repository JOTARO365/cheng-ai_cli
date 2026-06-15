"""CHENG AI — full-screen terminal UI (Textual). The single app: monitor, --workspace
(file/code/shell with a confirm modal), and --team specialist routing, all over the
same backend + the shared `handle_command`. The model runs in a worker THREAD so the UI
never freezes; tool calls (⏺) + results (⎿) stream into the log, the answer streams
into a live preview, then settles as Markdown.

Run:  python cheng_tui.py        (or `cheng` once the CLI launches this)
Keys: Enter send · Ctrl+L clear · Ctrl+C quit · / for commands
"""
from __future__ import annotations

import os
import sys
import threading

from rich.markdown import Markdown
from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Footer, Input, RichLog, Static

from ai.brain import OllamaUnavailable, _CJK
from config import load_config
from cheng import (BANNER, TAGLINE, _autosave, _summarize, build_brain,
                   dispatch_command, handle_command, session_key, session_user)
from storage.db import Database

CORAL = "#d97757"


class ConfirmScreen(ModalScreen[bool]):
    """Modal y/N gate for a write tool (run_command / run_python / edit / write). Shows
    the exact thing that will run. Returns True (approved) / False (declined)."""

    def __init__(self, name: str, args: dict) -> None:
        super().__init__()
        self.tool_name = name
        self.tool_args = args or {}

    def _describe(self) -> str:
        a = self.tool_args
        if self.tool_name == "run_command":
            return a.get("command", "")
        if self.tool_name == "run_python":
            return a.get("code", "")
        if self.tool_name in ("edit_file", "write_file"):
            return f"path: {a.get('path', '')}"
        return ", ".join(f"{k}={v}" for k, v in a.items())[:600]

    def compose(self) -> ComposeResult:
        yield Vertical(
            Static(f"⏺ {self.tool_name}", id="confirm-title"),
            Static(self._describe() or "(no details)", id="confirm-body"),
            Static("proceed?   [bold]y[/] yes    [bold]n[/] no", id="confirm-hint"),
            id="confirm-box",
        )

    def on_key(self, event) -> None:
        if event.key in ("y", "Y", "enter"):
            self.dismiss(True)
        elif event.key in ("n", "N", "escape"):
            self.dismiss(False)


class PromptInput(Input):
    """Single-line prompt with shell-style ↑/↓ history recall. ↑ walks back through
    past prompts, ↓ walks forward (and off the end clears to a fresh line). Seeded from
    the resumed session so recall survives across rounds."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._history: list[str] = []
        self._hpos = 0                      # cursor into _history; == len means "new line"

    def seed(self, prompts: list[str]) -> None:
        self._history = [p for p in prompts if p]
        self._hpos = len(self._history)

    def remember(self, text: str) -> None:
        if text and (not self._history or self._history[-1] != text):
            self._history.append(text)
        self._hpos = len(self._history)     # reset to the fresh line after each send

    def _recall(self, pos: int) -> None:
        self._hpos = pos
        self.value = self._history[pos] if pos < len(self._history) else ""
        self.cursor_position = len(self.value)

    def on_key(self, event) -> None:
        if event.key == "up" and self._hpos > 0:
            self._recall(self._hpos - 1)
            event.prevent_default(); event.stop()
        elif event.key == "down" and self._hpos < len(self._history):
            self._recall(self._hpos + 1)
            event.prevent_default(); event.stop()


class JotaroTUI(App):
    CSS = """
    Screen { layout: vertical; }
    #status { height: 1; padding: 0 2; background: $panel; color: $text-muted; }
    #chat { height: 1fr; padding: 1 2; background: $surface; }
    #prompt {
        height: 3;
        margin: 1 2 1 2;
        border: round #d97757;
        background: $surface;
    }
    #prompt:focus { border: round #ffb59d; }
    #live { height: auto; max-height: 8; padding: 0 2; color: $text-muted; }
    Footer { background: $panel; }
    ConfirmScreen { align: center middle; }
    #confirm-box {
        width: 80%; max-width: 100; height: auto; padding: 1 2;
        border: round #d97757; background: $panel;
    }
    #confirm-title { text-style: bold; color: #d97757; }
    #confirm-body { color: $warning; padding: 1 0; }
    #confirm-hint { color: $text-muted; }
    """
    BINDINGS = [("ctrl+c", "quit", "quit"), ("ctrl+l", "clear", "clear")]
    SPIN = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"

    def __init__(self, args=None) -> None:
        super().__init__()
        self.cfg = load_config()
        self.db = Database(self.cfg.db_path)
        self.args = args
        self._build_agent()                     # sets self.brain / self.team / self.mode
        # session: bound to (user, cwd) like the CLI; team keeps no single history.
        if self.team:
            self.sess_id, loaded = "", None
            self.history: list = []
        else:
            self.sess_id = session_key(session_user(None), os.getcwd())
            loaded = self.db.load_session(self.sess_id)
            self.history = loaded if loaded else self.brain.new_history()
        self._resumed_turns = sum(1 for m in (loaded or []) if m.get("role") == "user")
        self._busy = False
        self._phase = ""
        self._spin = 0
        self._stream: list[str] = []

    def _build_agent(self) -> None:
        a = self.args
        workspace = getattr(a, "workspace", None) if a else None
        team_flag = getattr(a, "team", False) if a else False
        no_hooks = getattr(a, "no_hooks", False) if a else False
        no_web = getattr(a, "no_web", False) if a else False
        web = bool(workspace) and not no_web
        self.router = None
        if team_flag:
            from ai.specialists import Supervisor
            self.team = Supervisor(self.cfg, self.db,
                                   llm_route=getattr(a, "llm_route", False))
            self.brain = None
            self.mode = "team · security / network / service"
        else:
            self.team = None
            self.brain = build_brain(self.cfg, self.db, workspace, web=web,
                                     mcp_config=getattr(a, "mcp", None))
            if not no_hooks:
                from ai.hooks import default_safe_hooks
                self.brain.hooks = default_safe_hooks()
            if workspace:
                self.brain.confirm = self._confirm     # writes go through the modal
            # auto model-routing: swap easy↔hard per turn when a hard model is configured
            # (OLLAMA_MODEL_HARD differs). Heuristic classify → no extra model call.
            from ai.router import ModelRouter
            r = ModelRouter(self.brain, self.cfg.ollama_model, self.cfg.ollama_model_hard)
            self.router = r if r.enabled else None
            self.mode = (f"workspace · {workspace}" if workspace else "read-only · local")

    # ---- write-confirm bridge: worker thread → modal → worker thread ----------
    def _confirm(self, name: str, args: dict) -> bool:
        result = {"ok": False}
        done = threading.Event()

        def push() -> None:
            self.push_screen(ConfirmScreen(name, args),
                             lambda ok: (result.__setitem__("ok", bool(ok)), done.set()))
        self.call_from_thread(push)
        done.wait()
        return result["ok"]

    def compose(self) -> ComposeResult:
        yield Static(self._status_text(), id="status")
        yield RichLog(id="chat", wrap=True, markup=True, highlight=False)
        yield Static("", id="live")
        yield PromptInput(placeholder="ask in Thai or English · / for commands · ↑ history",
                          id="prompt")
        yield Footer()

    def on_mount(self) -> None:
        self.title = "CHENG AI"
        self.sub_title = TAGLINE
        log = self.query_one("#chat", RichLog)
        log.write(Text(BANNER, style=f"bold {CORAL}"))
        log.write(Text("  " + TAGLINE + "  ·  " + self.mode, style="grey58"))
        if self._resumed_turns:
            log.write(Text(f"↻ resumed {self._resumed_turns} turn(s) from this folder "
                           f"(shared with the CLI)", style="grey58"))
        else:
            log.write(Text("ask anything — or /help for commands", style="grey58"))
        prompt = self.query_one("#prompt", PromptInput)
        prompt.border_title = "ask"
        prompt.border_subtitle = "Enter ⏎ · ↑↓ history · / cmds"
        prompt.seed([m["content"] for m in self.history if m.get("role") == "user"])
        prompt.focus()
        self.set_interval(0.09, self._tick)

    def _tick(self) -> None:
        if not self._busy:
            return
        self._spin = (self._spin + 1) % len(self.SPIN)
        self._set_status(f" [b]{self.SPIN[self._spin]}[/] {self._phase}")

    def _status_text(self) -> str:
        obj = self.team or self.brain
        online = "[green]●[/] online" if obj.is_available() else "[red]●[/] offline"
        sk = f"skills:{len(obj.skill_names())}" if obj.skills_enabled else "skills:off"
        return f" [b]{obj.model}[/]  {online}   {self.mode}   {sk}"

    def _set_status(self, text: str) -> None:
        self.query_one("#status", Static).update(text)

    def action_clear(self) -> None:
        self.history = [] if self.team else self.brain.new_history()
        if not self.team:
            self.db.delete_session(self.sess_id)
        self.query_one("#chat", RichLog).clear()

    @on(Input.Submitted, "#prompt")
    def _submit(self, event: Input.Submitted) -> None:
        text = event.value.strip()
        prompt = self.query_one("#prompt", PromptInput)
        prompt.value = ""
        if not text:
            return
        prompt.remember(text)
        log = self.query_one("#chat", RichLog)
        log.write(Text.assemble(("❯ ", f"bold {CORAL}"), (text, "bold")))

        # ALL command behaviour comes from the shared handle_command.
        action = dispatch_command(text)
        res = handle_command(action, text, cfg=self.cfg, db=self.db,
                             brain=self.brain, team=self.team, current_user=None)
        for item in res.render:
            log.write(item)
        if res.history is not None:
            self.history = res.history
        if res.do == "exit":
            self.exit()
        elif res.do == "clear":
            if not self.team:
                self.db.delete_session(self.sess_id)
            log.clear()
        elif res.do == "ask":
            self._ask(text)
        elif res.do in ("login", "passwd", "users", "summarize"):
            log.write(Text(f"/{res.do} isn't available in the TUI yet — use the CLI",
                           style="grey58"))

    @work(thread=True)
    def _ask(self, text: str) -> None:
        log = self.query_one("#chat", RichLog)
        live = self.query_one("#live", Static)
        self._stream = []
        self._busy = True
        self._phase = "thinking…"

        # per-turn model routing: a coding/hard ask swaps brain.model to the hard model
        # (ollama loads it on demand); anything else stays on the fast model.
        if self.router is not None:
            chosen, diff = self.router.pick(text)
            self.brain.model = chosen
            if diff == "hard":
                tag = chosen if chosen != self.cfg.ollama_model else f"{chosen} (not pulled)"
                self.call_from_thread(log.write, Text.assemble(
                    ("↗ ", CORAL), (f"hard turn → {tag}", "grey58")))

        def on_tool(name: str, args: dict) -> None:
            self._phase = f"running {name}…"
            arg_s = ", ".join(f"{k}={_summarize(v) if not isinstance(v, (str, int, float)) else v}"
                              for k, v in args.items())
            self.call_from_thread(log.write, Text.assemble(("⏺ ", CORAL), (name, "bold"),
                                                           (f"({arg_s})", "grey58")))

        def on_result(name: str, result: object) -> None:
            self._phase = "thinking…"
            self.call_from_thread(log.write, Text.assemble(("  ⎿ ", "grey58"),
                                                           (_summarize(result), "grey58")))

        def on_token(delta: str) -> None:
            d = _CJK.sub("", delta)
            if not d:
                return
            self._phase = "writing…"
            self._stream.append(d)
            tail = "".join(self._stream)[-700:]
            self.call_from_thread(live.update, Text("▌ " + tail, style="grey70"))

        ans = None
        try:
            if self.team:
                _label, ans = self.team.ask(text, on_tool=on_tool, on_result=on_result,
                                            on_token=on_token)
            else:
                ans = self.brain.ask(self.history, text, on_tool=on_tool,
                                     on_result=on_result, on_token=on_token)
        except OllamaUnavailable as exc:
            self.call_from_thread(log.write, f"[red]✖ Ollama unreachable:[/] {exc}")
        finally:
            self._busy = False
        self.call_from_thread(live.update, "")
        if ans is not None:
            self.call_from_thread(log.write, Markdown(ans or "_(no answer)_"))
        if not self.team:
            _autosave(self.db, self.sess_id, self.history)
        self.call_from_thread(self._set_status, self._status_text())


def main(args=None) -> None:
    for _s in (sys.stdout, sys.stderr):
        try:
            _s.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
        except (AttributeError, ValueError):
            pass
    JotaroTUI(args).run()


if __name__ == "__main__":
    main()
