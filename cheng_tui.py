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
from rich.rule import Rule
from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Footer, Input, OptionList, RichLog, Static
from textual.widgets.option_list import Option

from ai.brain import OllamaUnavailable, _CJK
from config import load_config
from cheng import (BANNER, SLASH_CMDS, TAGLINE, _autosave, _summarize, build_brain,
                   dispatch_command, handle_command, session_key, session_user)
from storage.db import Database

# Minimal monochrome theme: near-white accent on greys, one functional color (status dot).
ACCENT = "#e6e6e6"     # emphasis: ❯ prompt, ⏺ tool, headings, focused border
BORDER = "#3d3d3d"     # subtle panel borders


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
        # Shift+Tab cycles the permission mode anywhere (the Input would otherwise eat Tab).
        if event.key == "shift+tab":
            self.app.action_cycle_mode(); event.prevent_default(); event.stop()
            return
        # When the completion menu is open, ↑/↓ move its highlight, Enter/Tab pick,
        # Esc closes — they do NOT recall history or submit. Other keys fall through so
        # typing keeps filtering the menu.
        try:
            menu = self.app.menu
        except Exception:
            menu = None
        if menu is not None and menu.display:
            if event.key == "down":
                menu.action_cursor_down(); event.prevent_default(); event.stop()
            elif event.key == "up":
                menu.action_cursor_up(); event.prevent_default(); event.stop()
            elif event.key == "enter":
                self.app.accept_menu(run=True); event.prevent_default(); event.stop()
            elif event.key == "tab":
                self.app.accept_menu(run=False); event.prevent_default(); event.stop()
            elif event.key == "escape":
                menu.display = False; event.prevent_default(); event.stop()
            return
        # menu closed → swallow Tab so focus never leaves the input (there is nowhere
        # useful to Tab to, and landing on the log/menu makes the app feel frozen).
        if event.key == "tab":
            event.prevent_default(); event.stop()
            return
        # ↑/↓ recall prompt history
        if event.key == "up" and self._hpos > 0:
            self._recall(self._hpos - 1)
            event.prevent_default(); event.stop()
        elif event.key == "down" and self._hpos < len(self._history):
            self._recall(self._hpos + 1)
            event.prevent_default(); event.stop()


class JotaroTUI(App):
    CSS = """
    Screen { layout: vertical; background: #0e0e0e; }
    #status { height: 1; padding: 0 2; background: #1a1a1a; color: #9a9a9a; }
    #chat { height: 1fr; padding: 1 3; background: #0e0e0e; scrollbar-size: 1 1; }
    #prompt {
        height: 3;
        margin: 1 3 0 3;
        border: round #3d3d3d;
        background: #141414;
    }
    #prompt:focus { border: round #e6e6e6; }
    #prompt > .input--placeholder { color: #5a5a5a; }
    #menu {
        display: none;
        height: auto; max-height: 9;
        margin: 0 3; padding: 0;
        border: round #3d3d3d; background: #141414;
    }
    #menu > .option-list--option-highlighted { background: #2a2a2a; color: #ffffff; text-style: bold; }
    #live { height: auto; max-height: 8; padding: 0 3; color: #8a8a8a; }
    Footer { background: #1a1a1a; color: #8a8a8a; }
    ConfirmScreen { align: center middle; }
    #confirm-box {
        width: 80%; max-width: 100; height: auto; padding: 1 2;
        border: round #e6e6e6; background: #141414;
    }
    #confirm-title { text-style: bold; color: #e6e6e6; }
    #confirm-body { color: #d0a060; padding: 1 0; }
    #confirm-hint { color: #8a8a8a; }
    """
    BINDINGS = [("ctrl+c", "quit", "quit"), ("ctrl+l", "clear", "clear"),
                ("shift+tab", "cycle_mode", "mode")]
    SPIN = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
    # permission modes (Shift+Tab cycles), Claude-Code style. Only the write tools in
    # --workspace are affected; read-only/monitor has nothing to gate.
    PERM_MODES = ["normal", "accept-edits", "auto", "plan"]
    PERM_LABEL = {
        "normal": "▷ normal · ask first",
        "accept-edits": "⏵ accept-edits · auto file edits",
        "auto": "⏵⏵ auto · accept everything",
        "plan": "⏸ plan · read-only",
    }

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
        # completion-menu state (arrow-selectable / → commands, models, users)
        self._menu_kind = "none"
        self._menu_opts: list[tuple[str, str]] = []   # (insert_value, label)
        self._models_cache: list[str] | None = None
        self._closing = False                         # suppress reopen after a final pick
        self.perm_mode = "normal"                     # Shift+Tab cycles (see PERM_MODES)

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

    # ---- permission modes (Shift+Tab) -----------------------------------------
    def action_cycle_mode(self) -> None:
        i = (self.PERM_MODES.index(self.perm_mode) + 1) % len(self.PERM_MODES)
        self.perm_mode = self.PERM_MODES[i]
        self._sync_mode()
        try:
            self.query_one("#chat", RichLog).write(
                Text.assemble(("mode → ", "grey58"), (self.PERM_LABEL[self.perm_mode], ACCENT)))
        except Exception:
            pass

    def _sync_mode(self) -> None:
        # The mode lives in the bottom status bar now; the prompt just hints the keys.
        try:
            self.query_one("#prompt", PromptInput).border_subtitle = "⇧⭾ mode · ↑↓ history · /"
        except Exception:
            pass
        if not self._busy:
            try:
                self._set_status(self._status_text())
            except Exception:
                pass

    # ---- write-confirm bridge: worker thread → modal → worker thread ----------
    def _confirm(self, name: str, args: dict) -> bool:
        # mode decides without a prompt where it can: plan blocks, auto allows all,
        # accept-edits allows file edits but still asks for shell/code.
        if self.perm_mode == "plan":
            return False
        if self.perm_mode == "auto":
            return True
        if self.perm_mode == "accept-edits" and name in ("edit_file", "write_file"):
            return True
        result = {"ok": False}
        done = threading.Event()

        def push() -> None:
            self.push_screen(ConfirmScreen(name, args),
                             lambda ok: (result.__setitem__("ok", bool(ok)), done.set()))
        self.call_from_thread(push)
        done.wait()
        return result["ok"]

    def compose(self) -> ComposeResult:
        yield RichLog(id="chat", wrap=True, markup=True, highlight=False)
        yield Static("", id="live")
        yield OptionList(id="menu")
        yield PromptInput(placeholder="ask in Thai or English · / for commands · ↑ history",
                          id="prompt")
        yield Static(self._status_text(), id="status")    # model · mode · thinking — bottom
        yield Footer()

    @property
    def menu(self) -> OptionList:
        return self.query_one("#menu", OptionList)

    def on_mount(self) -> None:
        self.title = "CHENG AI"
        self.sub_title = TAGLINE
        log = self.query_one("#chat", RichLog)
        # only the prompt should ever hold focus — the menu is driven programmatically and
        # the log is read-only, so neither must capture Tab/keys away from the input.
        self.menu.can_focus = False
        log.can_focus = False
        log.write(Text(BANNER, style=f"bold {ACCENT}"))
        log.write(Text("  " + TAGLINE + "  ·  " + self.mode, style="#6a6a6a"))
        if self._resumed_turns:
            log.write(Text(f"  ↻ resumed {self._resumed_turns} turn(s) from this folder "
                           f"(shared with the CLI)", style="#6a6a6a"))
        else:
            log.write(Text("  ask anything — or /help for commands", style="#6a6a6a"))
        log.write(Rule(style="#2a2a2a"))
        prompt = self.query_one("#prompt", PromptInput)
        prompt.border_title = "ask"
        prompt.seed([m["content"] for m in self.history if m.get("role") == "user"])
        prompt.focus()
        self._sync_mode()                       # sets border_subtitle to the current mode
        self.set_interval(0.09, self._tick)

    def _tick(self) -> None:
        if not self._busy:
            return
        self._spin = (self._spin + 1) % len(self.SPIN)
        self._set_status(f" [b]{self.SPIN[self._spin]}[/] {self._phase}")

    def _status_text(self) -> str:
        obj = self.team or self.brain
        online = "[#7bbf7b]●[/] online" if obj.is_available() else "[#c97b7b]●[/] offline"
        sk = f"skills:{len(obj.skill_names())}" if obj.skills_enabled else "skills:off"
        perm = self.PERM_LABEL[self.perm_mode].split(" · ")[0]
        return f" [b]{obj.model}[/]  {online}   {self.mode}   {sk}   [b]{perm}[/]"

    def _set_status(self, text: str) -> None:
        self.query_one("#status", Static).update(text)

    def action_clear(self) -> None:
        self.history = [] if self.team else self.brain.new_history()
        if not self.team:
            self.db.delete_session(self.sess_id)
        self.query_one("#chat", RichLog).clear()

    # ---- completion menu: / commands, /model <list>, /users <list> -------------
    def _model_list(self) -> list[str]:
        if self._models_cache is None:
            obj = self.brain or self.team
            self._models_cache = obj.list_models() if obj else []
        return self._models_cache

    def _menu_context(self, value: str) -> tuple[str, list[tuple[str, str]]]:
        """Given the current input, return (kind, [(insert_value, label)]). kind ∈
        {none, cmd, model, user}. Filtering is by the last word being typed."""
        if not value.startswith("/"):
            return "none", []
        if " " not in value:                                   # still typing the command
            tok = value.lower()
            opts = [(cmd, f"{cmd:<11} {desc}") for cmd, desc in SLASH_CMDS
                    if cmd.startswith(tok)]
            return "cmd", opts
        cmd, _, rest = value.partition(" ")
        last = rest.split()[-1].lower() if rest.split() else ""
        if cmd.lower() == "/model":
            return "model", [(m, m) for m in self._model_list() if last in m.lower()]
        if cmd.lower() in ("/users", "/user"):
            return "user", [(u["username"], f'{u["username"]:<14} ({u["role"]})')
                            for u in self.db.list_users() if last in u["username"].lower()]
        return "none", []

    def _refresh_menu(self) -> None:
        kind, opts = self._menu_context(self.query_one("#prompt", PromptInput).value)
        self._menu_kind, self._menu_opts = kind, opts
        menu = self.menu
        menu.clear_options()
        if not opts:
            menu.display = False
            return
        menu.add_options([Option(label) for _val, label in opts])
        menu.display = True
        menu.highlighted = 0

    def accept_menu(self, index: int | None = None, *, run: bool = False) -> None:
        """Apply the highlighted option. A command that needs an argument (/model, /users…)
        gets a trailing space and reopens the value list; anything else is a final pick.
        run=True (Enter / click) runs a final pick immediately; run=False (Tab) only
        completes the line so the user can edit before running."""
        menu = self.menu
        i = menu.highlighted if index is None else index
        if not menu.display or i is None or i >= len(self._menu_opts):
            return
        chosen, _label = self._menu_opts[i]
        if self._menu_kind == "cmd":
            takes_arg = chosen in {"/model", "/users", "/skills", "/summarize", "/remember"}
            new, final = chosen + (" " if takes_arg else ""), not takes_arg
        elif self._menu_kind == "model":
            new, final = f"/model {chosen}", True
        elif self._menu_kind == "user":
            new, final = f"/users {chosen}", True
        else:
            return
        if final and run:
            self._execute_line(new)           # one Enter: complete AND run
            return
        prompt = self.query_one("#prompt", PromptInput)
        if final:
            self._closing = True              # the Changed this triggers must NOT reopen
            menu.display = False
        prompt.value = new
        prompt.cursor_position = len(new)
        prompt.focus()

    @on(Input.Changed, "#prompt")
    def _on_prompt_changed(self, event: Input.Changed) -> None:
        if self._closing:                 # we just made a final pick; skip one refresh
            self._closing = False
            return
        self._refresh_menu()

    @on(OptionList.OptionSelected, "#menu")
    def _on_menu_selected(self, event: OptionList.OptionSelected) -> None:
        self.accept_menu(event.option_index, run=True)        # clicking an item runs it

    @on(Input.Submitted, "#prompt")
    def _submit(self, event: Input.Submitted) -> None:
        self._execute_line(event.value)

    def _execute_line(self, text: str) -> None:
        """Run one input line (a / command or a question). Always clears + refocuses the
        prompt so the field is ready for the next input — the field never goes 'dead'."""
        self.menu.display = False
        prompt = self.query_one("#prompt", PromptInput)
        prompt.value = ""
        text = (text or "").strip()
        if not text:
            prompt.focus()
            return
        prompt.remember(text)
        log = self.query_one("#chat", RichLog)
        log.write(Text.assemble(("❯ ", f"bold {ACCENT}"), (text, "bold")))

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
        prompt.focus()                                        # keep focus on the input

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
                    ("↗ ", ACCENT), (f"hard turn → {tag}", "grey58")))

        def on_tool(name: str, args: dict) -> None:
            self._phase = f"running {name}…"
            arg_s = ", ".join(f"{k}={_summarize(v) if not isinstance(v, (str, int, float)) else v}"
                              for k, v in args.items())
            self.call_from_thread(log.write, Text.assemble(("⏺ ", ACCENT), (name, "bold"),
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
    raise SystemExit("The old CHENG agent is switched off (owner, 2026-12-11) and kept for reference only. VISSANIX is: python -m floormon.launch")
    for _s in (sys.stdout, sys.stderr):
        try:
            _s.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
        except (AttributeError, ValueError):
            pass
    JotaroTUI(args).run()


if __name__ == "__main__":
    main()
