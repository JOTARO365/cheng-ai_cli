"""Local-model agent loop (the harness around Ollama) for CHENG AI CLI.

The HARNESS owns the loop, not the model (ReAct): send the question + tool specs to
Ollama → if the model asks for a tool, WE run it and feed the result back → repeat
until the model answers. Deterministic control flow, a hard step cap, and the guards
a bare 3B model needs.

Guards this harness enforces:
- **stop condition** — `max_steps` caps the loop.
- **permission gate** — tools named in `confirm_tools` are NOT run until `confirm()`
  approves (used by --workspace file writes). Read-only agents pass neither → no gate.
- **language guard** — qwen2.5 (a Chinese-origin model) sometimes leaks Chinese into
  Thai answers; low temperature + a one-shot regenerate keep output Thai/English.

Decoupled for reuse: `Brain` takes its persona (`system`), tool specs (`tools`), and a
`dispatcher(name,args)` as arguments — so a supervisor can spin up specialist brains,
and the LangChain adapter can wrap the same pieces.
"""
from __future__ import annotations

import json
import logging
import re
import time
from typing import Any, Callable

import httpx

from ai.memory_tools import MEMORY_TOOL_SPECS
from ai.skills import (DEFAULT_SKILLS_DIR, SKILL_TOOL_SPECS, discover_skills,
                       search_skills, select_skill_content, skills_block)
from ai.prompts import SYSTEM_CHAT, SYSTEM_SUMMARIZER
from ai.tools import TOOL_SPECS, dispatch as _db_dispatch
from storage.db import Database

log = logging.getLogger(__name__)

# CJK ranges — used to detect Chinese leaking into a Thai/English answer.
_CJK = re.compile(r"[㐀-䶿一-鿿豈-﫿]")


def _has_cjk(text: str) -> bool:
    return bool(_CJK.search(text))


# A turn touches memory only when the user asks to save/recall something — otherwise the
# remember/recall tools are noise to a small model (recent memories are already injected
# into the system prompt by new_history()). EN + TH intent words.
_MEMORY_INTENT = re.compile(
    r"\b(remember|forget|recall|memor|note this|save this)\b|จำ|จด|บันทึก|ลืม|ความจำ", re.I)


# Shown when the model produces no usable answer (degenerate empty / tools-exhausted) so
# the user never sees a blank reply.
_EMPTY_FALLBACK = ("ยังไม่ได้คำตอบที่ชัดเจน — ลองถามใหม่ หรือถามให้เจาะจงขึ้นอีกนิดนะ "
                   "(I couldn't produce a clear answer — please rephrase or be more specific.)")


# Rough remote pricing (USD per 1M tokens, input/output) for the /usage cost ESTIMATE.
# Local Ollama models are free. Unknown api: models are counted but left unpriced.
REMOTE_PRICES: dict[str, tuple[float, float]] = {
    "api:anthropic/claude-3.5-sonnet": (3.0, 15.0),
    "api:openai/gpt-4o-mini": (0.15, 0.60),
    "api:google/gemini-2.0-flash-001": (0.10, 0.40),
    "api:deepseek/deepseek-chat": (0.27, 1.10),
    "api:meta-llama/llama-3.3-70b-instruct": (0.59, 0.79),
    # FREE OpenRouter tiers ($0 — rate-limited but solid for everyday use)
    "api:deepseek/deepseek-r1:free": (0.0, 0.0),
    "api:deepseek/deepseek-chat-v3-0324:free": (0.0, 0.0),
    "api:meta-llama/llama-3.3-70b-instruct:free": (0.0, 0.0),
    "api:google/gemini-2.0-flash-exp:free": (0.0, 0.0),
    "api:qwen/qwen-2.5-coder-32b-instruct:free": (0.0, 0.0),
}


def estimate_cost(by_model: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Estimate spend from per-model token counts. Local models are free; remote (api:)
    tokens are priced from REMOTE_PRICES. `unpriced` flags remote use we have no price for."""
    cost = 0.0
    billed = 0
    unpriced = False
    for model, u in by_model.items():
        if not model.startswith("api:"):
            continue
        pt, ct = int(u.get("prompt_tokens", 0)), int(u.get("completion_tokens", 0))
        billed += pt + ct
        price = REMOTE_PRICES.get(model)
        if price is None:
            unpriced = True
            continue
        cost += pt / 1e6 * price[0] + ct / 1e6 * price[1]
    return {"cost_usd": round(cost, 4), "billed_tokens": billed, "unpriced": unpriced}


class OllamaUnavailable(RuntimeError):
    """Raised when the local Ollama server can't be reached — the caller should fall
    back (e.g. tell IT the AI is offline) rather than crash."""


class StructuredError(RuntimeError):
    """The model didn't return JSON matching the requested schema (after retries)."""


def _parse_json(text: str) -> "dict[str, Any] | None":
    """Best-effort parse of a model's JSON reply: strip ``` fences, else grab the first
    {...} block. Returns None if nothing parses."""
    text = (text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\n?|\n?```$", "", text).strip()
    try:
        obj = json.loads(text)
        return obj if isinstance(obj, dict) else None
    except (ValueError, TypeError):
        m = re.search(r"\{.*\}", text, re.S)
        if m:
            try:
                obj = json.loads(m.group(0))
                return obj if isinstance(obj, dict) else None
            except (ValueError, TypeError):
                return None
    return None


# A dispatcher runs a tool by name and returns JSON-ready data.
Dispatcher = Callable[[str, dict[str, Any]], Any]
Confirm = Callable[[str, dict[str, Any]], bool]


class Brain:
    def __init__(
        self,
        host: str,
        model: str,
        db: Database,
        *,
        system: str = SYSTEM_CHAT,
        tools: list[dict[str, Any]] | None = None,
        dispatcher: Dispatcher | None = None,
        confirm_tools: frozenset[str] | set[str] = frozenset(),
        confirm: Confirm | None = None,
        timeout: float = 120.0,
        max_steps: int = 6,
        temperature: float = 0.2,
        skills_dir: Any = DEFAULT_SKILLS_DIR,
        skills_enabled: bool = True,
        context_budget: int = 16_000,
        keep_recent_turns: int = 2,
        hooks: Any = None,
        retries: int = 2,
        backoff: float = 0.5,
        api_base: str = "https://openrouter.ai/api/v1",
        api_key: str | None = None,
    ) -> None:
        self.host = host.rstrip("/")
        self.model = model
        self.db = db
        # remote (OpenAI-compatible) endpoint: used when the active model is "api:<name>".
        # The key lives only here (from env), is sent as a Bearer header, and is never logged.
        self.api_base = (api_base or "").rstrip("/")
        self.api_key = api_key
        self.system = system
        # tool groups kept separate so each TURN can be sent only the relevant subset
        # (Anthropic: "more tools waste cognitive capacity" — a small model picks the
        # wrong tool, or returns nothing, when irrelevant tools crowd its context).
        self._domain_tools = list(TOOL_SPECS if tools is None else tools)
        # progressive-loading skills (skill.md runbooks) — toggleable
        self._skills = discover_skills(skills_dir)
        self._disabled: set[str] = set()     # individually turned-off skills
        self.skills_enabled = skills_enabled and bool(self._skills)
        self._rebuild_tools()                # self.tools = full superset (introspection)
        # default dispatcher = the read-only IT-monitor tools over the DB
        self._dispatcher: Dispatcher = dispatcher or (lambda n, a: _db_dispatch(n, a, db))
        self.confirm_tools = set(confirm_tools)
        self.confirm = confirm
        self.timeout = timeout
        self.max_steps = max_steps
        self.temperature = temperature
        # context compaction: fold old turns into a summary when history grows past
        # context_budget (chars ≈ tokens*4), always keeping the last keep_recent_turns
        self.context_budget = context_budget
        self.keep_recent_turns = keep_recent_turns
        # pre/post-tool hooks (guard points): a HookRegistry or None. Every tool call
        # in _execute passes through it — a pre-hook can deny/modify, a post-hook rewrite.
        self.hooks = hooks
        # transient-failure retry: a flaky/just-starting Ollama (connection reset, model
        # still loading → 5xx, timeout) is retried up to `retries` times with exponential
        # backoff. Permanent errors (4xx) and a non-empty partial stream are NOT retried.
        self.retries = retries
        self.backoff = backoff
        # token/usage accounting (Ollama returns eval counts per call). last = most recent
        # call; total = cumulative for the session. Surfaced by jotaro's /usage.
        self.last_usage: dict[str, float] = {}
        self.usage_total = {"calls": 0, "prompt_tokens": 0,
                            "completion_tokens": 0, "eval_ms": 0.0}
        # per-model token tally so /usage can price remote calls (local stays free)
        self.usage_by_model: dict[str, dict[str, int]] = {}

    @classmethod
    def from_config(cls, cfg: Any, db: Database, **kw: Any) -> "Brain":
        kw.setdefault("api_base", getattr(cfg, "api_base", "https://openrouter.ai/api/v1"))
        kw.setdefault("api_key", getattr(cfg, "api_key", None))
        return cls(cfg.ollama_host, cfg.ollama_model, db, **kw)

    # ---- remote (OpenAI-compatible) model routing ------------------------
    REMOTE_PREFIX = "api:"
    # A short curated list surfaced in the /model menu when a key is set (OpenRouter ids).
    # FREE tiers first (good-enough, $0), then paid flagships.
    REMOTE_SUGGESTED = [
        "api:deepseek/deepseek-r1:free",                  # strong reasoning, free
        "api:deepseek/deepseek-chat-v3-0324:free",        # solid general, free
        "api:meta-llama/llama-3.3-70b-instruct:free",     # capable 70B, free
        "api:qwen/qwen-2.5-coder-32b-instruct:free",      # coding, free
        "api:google/gemini-2.0-flash-exp:free",           # fast, free
        "api:anthropic/claude-3.5-sonnet",                # paid flagships ↓
        "api:openai/gpt-4o-mini",
        "api:deepseek/deepseek-chat",
    ]

    def _is_remote(self, model: str | None = None) -> bool:
        m = self.model if model is None else model
        return bool(self.api_key) and (m or "").startswith(self.REMOTE_PREFIX)

    def _remote_name(self) -> str:
        return self.model[len(self.REMOTE_PREFIX):]

    def new_history(self) -> list[dict[str, Any]]:
        """Fresh conversation seeded with the system persona + anything the user has
        told the agent to remember (so it 'knows' those facts without calling recall)."""
        text = self.system
        mems = self.db.recent_memory(20)
        if mems:
            text += "\n\nThings the user told you to remember:\n" + "\n".join(
                f"- {m['text']}" for m in reversed(mems))
        active = self._active()
        if self.skills_enabled and active:
            text += "\n\n" + skills_block(active)
        return [{"role": "system", "content": text}]

    # ---- skills control ---------------------------------------------------
    def _active(self) -> dict[str, Any]:
        return {n: s for n, s in self._skills.items() if n not in self._disabled}

    def set_skills_enabled(self, on: bool) -> bool:
        self.skills_enabled = bool(on) and bool(self._skills)
        return self.skills_enabled

    def set_skill(self, name: str, on: bool) -> bool:
        """Turn ONE skill on/off by name. Returns True if the skill exists."""
        if name not in self._skills:
            return False
        self._disabled.discard(name) if on else self._disabled.add(name)
        return True

    def skill_status(self) -> list[tuple[str, bool]]:
        return [(n, n not in self._disabled) for n in self._skills]

    def _rebuild_tools(self) -> None:
        """self.tools = the FULL superset (domain + memory + skill) — used for
        introspection / tool_count. The per-turn subset is chosen by _gate_tools."""
        self.tools = list(self._domain_tools) + list(MEMORY_TOOL_SPECS)
        if self._skills:
            self.tools = self.tools + list(SKILL_TOOL_SPECS)

    def _gate_tools(self, question: str) -> list[dict[str, Any]]:
        """The tools to actually offer THIS turn (just-in-time). Always the domain tools;
        memory tools only on a save/recall intent; skill tools only when skills are on AND
        a skill actually matches the question. Trims irrelevant tools that derail a 3B."""
        sel = list(self._domain_tools)
        if _MEMORY_INTENT.search(question or ""):
            sel = sel + list(MEMORY_TOOL_SPECS)
        if (self.skills_enabled and self._skills
                and search_skills(self._active(), question or "", min_hits=2)):
            sel = sel + list(SKILL_TOOL_SPECS)        # only on a STRONG topical match
        return sel

    def load_skills_from(self, skills_dir: Any) -> int:
        """Pull skill.md files from a local directory and enable them. Returns count."""
        self._skills = discover_skills(skills_dir)
        self.skills_enabled = bool(self._skills)
        self._rebuild_tools()
        return len(self._skills)

    def skill_names(self) -> list[str]:
        return list(self._skills)

    def is_available(self) -> bool:
        if self._is_remote():
            try:
                r = httpx.get(f"{self.api_base}/models", timeout=8.0,
                              headers={"Authorization": f"Bearer {self.api_key}"})
                return r.status_code == 200
            except httpx.HTTPError:
                return False
        try:
            return httpx.get(f"{self.host}/api/tags", timeout=5.0).status_code == 200
        except httpx.HTTPError:
            return False

    def list_models(self) -> list[str]:
        """Models for the /model menu: the local Ollama-pulled ones plus a curated set of
        remote api:<id> entries. The remote ones are always listed so they're discoverable;
        selecting one without a key is guarded with a clear message by the caller."""
        local: list[str] = []
        try:
            r = httpx.get(f"{self.host}/api/tags", timeout=5.0)
            r.raise_for_status()
            local = sorted(m["name"] for m in r.json().get("models", []))
        except (httpx.HTTPError, KeyError, ValueError, TypeError):
            local = []
        return local + list(self.REMOTE_SUGGESTED)

    def ask(
        self,
        history: list[dict[str, Any]],
        question: str,
        on_tool: Callable[[str, dict[str, Any]], None] | None = None,
        on_result: Callable[[str, Any], None] | None = None,
        on_token: Callable[[str], None] | None = None,
        on_compact: Callable[[int, int], None] | None = None,
    ) -> str:
        """Run one user turn through the ReAct loop. Mutates `history`, returns the
        model's final answer. on_tool(name,args) fires before a tool runs;
        on_result(name,result) after (⎿ display); on_token(delta) streams the answer
        text token-by-token (when set, the answer is NOT language-guard-regenerated —
        the caller is expected to strip CJK per token); on_compact(before,after) fires
        when old turns were folded into a summary to stay within the context budget."""
        self._compact(history, on_compact)
        gated = self._gate_tools(question)               # offer only this turn's tools
        history.append({"role": "user", "content": question})
        last: dict[str, Any] = {}
        for _ in range(self.max_steps):
            last = self._chat(history, on_token=on_token, tools=gated)
            history.append(last)
            tool_calls = last.get("tool_calls") or []
            if not tool_calls:
                final = (last.get("content") or "").strip()
                if not final:
                    # degenerate empty reply — a weak model sometimes returns nothing when
                    # irrelevant tools are in scope. Drop the empty turn, retry once WITHOUT
                    # tools (clean context) so it answers in text, then fall back to a clear
                    # message rather than a blank reply.
                    history.pop()                     # remove the empty assistant message
                    retry = self._chat(history, use_tools=False, on_token=on_token)
                    history.append(retry)
                    final = (retry.get("content") or "").strip()
                if on_token is not None:
                    # already streamed to the user (the caller strips CJK per-token); just
                    # clean the copy we keep, no re-generate (can't un-stream).
                    return (_CJK.sub("", final).strip() if _has_cjk(final) else final) or _EMPTY_FALLBACK
                return self._language_guard(history, final) or _EMPTY_FALLBACK
            for tc in tool_calls:
                fn = tc.get("function", {})
                name = fn.get("name", "")
                args = _as_args(fn.get("arguments"))
                if on_tool:
                    on_tool(name, args)
                # tool-error isolation: a tool that *raises* (buggy MCP/custom tool)
                # must not kill the turn — feed the error back so the model can recover
                # or report it. (OllamaUnavailable comes from _chat, not here; Keyboard-
                # Interrupt/SystemExit are BaseException, so `except Exception` won't eat them.)
                try:
                    result = self._execute(name, args)
                except Exception as exc:  # noqa: BLE001
                    log.warning("tool %r raised, isolating: %s", name, exc)
                    result = {"error": f"tool {name!r} failed: {exc}"}
                if on_result:
                    on_result(name, result)
                history.append(_tool_msg(name, result))
        final = (last.get("content") or "").strip()
        if on_token is not None:
            return _CJK.sub("", final).strip() or _EMPTY_FALLBACK
        return self._language_guard(history, final) or _EMPTY_FALLBACK

    # ---- structured output (constrained JSON) ----------------------------
    def structured(self, prompt: str, schema: dict[str, Any], *,
                   system: str | None = None, retries: int = 1) -> dict[str, Any]:
        """Ask for output matching a JSON `schema` using Ollama's constrained decoding
        (no tools, no streaming). Returns the parsed dict. Far more reliable than parsing
        free text on a small model — use for routing, classification, and extraction.
        Raises StructuredError if it still won't produce valid JSON; OllamaUnavailable
        propagates from the transport."""
        messages: list[dict[str, Any]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        last = ""
        for _ in range(retries + 1):
            msg = self._chat(messages, use_tools=False, fmt=schema)
            last = (msg.get("content") or "").strip()
            obj = _parse_json(last)
            if obj is not None:
                return obj
            messages.append(msg)
            messages.append({"role": "user",
                             "content": "Return ONLY valid JSON matching the schema — no prose."})
        raise StructuredError(f"no valid JSON after {retries + 1} tries: {last[:200]!r}")

    # ---- tools + permission gate -----------------------------------------
    def _execute(self, name: str, args: dict[str, Any]) -> Any:
        """Run a tool through the hook chain: pre-hooks (deny/modify) → the tool →
        post-hooks (rewrite result). With no hooks attached this is a pass-through."""
        if self.hooks is not None:
            dec = self.hooks.run_pre(name, args)
            if dec.action == "deny":
                log.info("hook blocked %s: %s", name, dec.reason)
                return {"status": "blocked by hook", "reason": dec.reason}
            if dec.action == "modify" and dec.args is not None:
                log.info("hook modified args for %s", name)
                args = dec.args
        result = self._execute_inner(name, args)
        if self.hooks is not None:
            result = self.hooks.run_post(name, args, result)
        return result

    def _execute_inner(self, name: str, args: dict[str, Any]) -> Any:
        if name == "remember":
            text = str(args.get("text", "")).strip()
            if not text:
                return {"error": "nothing to remember"}
            return {"status": "remembered", "id": self.db.add_memory(text)}
        if name == "recall":
            return {"matches": self.db.search_memory(str(args.get("query", "")))}
        if name == "find_skill":
            if not self.skills_enabled:
                return {"error": "skills are turned off"}
            return {"matches": search_skills(self._active(), str(args.get("query", "")))}
        if name == "load_skill":
            if not self.skills_enabled:
                return {"error": "skills are turned off"}
            want = str(args.get("name", ""))
            if want in self._disabled:
                return {"error": "that skill is turned off"}
            sk = self._skills.get(want)
            if not sk:
                return {"error": f"unknown skill; available: {list(self._active())}"}
            return select_skill_content(sk, str(args.get("query", "")))
        if name in self.confirm_tools:
            approved = self.confirm(name, args) if self.confirm else False
            if not approved:
                log.info("permission gate: %s DECLINED", name)
                return {"status": "declined by user — not executed"}
        return self._dispatcher(name, args)

    # ---- language guard (kill Chinese leakage) ---------------------------
    def _language_guard(self, history: list[dict[str, Any]], answer: str,
                        retries: int = 2) -> str:
        """qwen2.5 (Chinese-origin) sometimes leaks Chinese into Thai. Regenerate up
        to `retries` times; if it STILL leaks (weak 3B model), strip the CJK chars as
        a deterministic last resort so the user never sees Chinese."""
        for _ in range(retries):
            if not answer or not _has_cjk(answer):
                return answer
            log.info("language guard: CJK detected, regenerating")
            history.append({"role": "user", "content":
                            "ตอบใหม่อีกครั้งด้วยข้อมูลเดิม เป็นภาษาไทยหรืออังกฤษล้วนเท่านั้น "
                            "ห้ามมีอักษรจีนหรือภาษาอื่นเด็ดขาด"})
            try:
                msg = self._chat(history, use_tools=False)
            except OllamaUnavailable:
                break
            history.append(msg)
            answer = (msg.get("content") or "").strip() or answer
        if answer and _has_cjk(answer):
            log.warning("language guard: still leaking after retries — stripping CJK")
            answer = _CJK.sub("", answer).strip()
        return answer

    # ---- context compaction (keep history under budget) ------------------
    @staticmethod
    def _msg_chars(m: dict[str, Any]) -> int:
        n = len(m.get("content") or "")
        if m.get("tool_calls"):
            n += len(json.dumps(m["tool_calls"], default=str))
        return n

    def _history_chars(self, history: list[dict[str, Any]]) -> int:
        return sum(self._msg_chars(m) for m in history)

    def _recent_tail(self, body: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """The last `keep_recent_turns` user turns to the end, starting at a clean
        boundary (a user message) so no tool result is split from its assistant call."""
        user_idx = [i for i, m in enumerate(body) if m.get("role") == "user"]
        if len(user_idx) <= self.keep_recent_turns:
            return body
        return body[user_idx[-self.keep_recent_turns]:]

    def _compact(self, history: list[dict[str, Any]],
                 on_compact: Callable[[int, int], None] | None = None) -> None:
        """Fold the oldest turns into a one-message summary when history exceeds the
        budget. Mutates `history` in place (so the caller's reference stays valid),
        always preserving the system message + the recent tail verbatim."""
        before = self._history_chars(history)
        if before <= self.context_budget or len(history) < 2:
            return
        system, body = history[0], history[1:]
        keep = self._recent_tail(body)
        older = body[:len(body) - len(keep)]
        if not older:
            return                                   # the tail alone is already too big
        summary = self._summarize_history(older)
        note = {"role": "user",
                "content": "[earlier conversation — summary]\n" + summary}
        history[:] = [system, note, *keep]
        after = self._history_chars(history)
        log.info("context compaction: %d → %d chars (folded %d msgs)",
                 before, after, len(older))
        if on_compact:
            on_compact(before, after)

    def _summarize_history(self, msgs: list[dict[str, Any]]) -> str:
        """Summarize old turns, preserving facts/decisions/paths/open tasks. Uses the
        model; falls back to deterministic truncation if Ollama is unavailable."""
        transcript = "\n".join(
            f"{m.get('role', '?')}: {(m.get('content') or '').strip()}"
            for m in msgs if (m.get("content") or "").strip())
        try:
            msg = self._chat([
                {"role": "system", "content": SYSTEM_SUMMARIZER},
                {"role": "user", "content":
                    "Summarize this earlier conversation. Preserve facts, decisions, "
                    "file paths, names, and open tasks. Be concise:\n\n" + transcript},
            ], use_tools=False)
            text = (msg.get("content") or "").strip()
            if text:
                return _CJK.sub("", text) if _has_cjk(text) else text
        except OllamaUnavailable:
            log.warning("compaction summarizer offline — using truncated transcript")
        return transcript[-self.context_budget // 2:]   # deterministic fallback

    # ---- transport dispatch (Ollama local | OpenAI-compatible remote) -----
    def _chat(self, messages: list[dict[str, Any]], use_tools: bool = True,
              on_token: Callable[[str], None] | None = None,
              tools: "list[dict[str, Any]] | None" = None,
              fmt: Any = None) -> dict[str, Any]:
        if self._is_remote():
            return self._chat_openai(messages, use_tools=use_tools, on_token=on_token,
                                     tools=tools, fmt=fmt)
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "stream": on_token is not None,
            "options": {"temperature": self.temperature},
        }
        if use_tools:
            payload["tools"] = tools if tools is not None else self.tools
        if fmt is not None:
            payload["format"] = fmt          # Ollama: "json" or a JSON-schema dict → constrained output

        if on_token is None:
            attempt = 0
            while True:
                try:
                    r = httpx.post(f"{self.host}/api/chat", json=payload, timeout=self.timeout)
                    r.raise_for_status()
                    data = r.json()
                    msg = data.get("message")
                    if not isinstance(msg, dict):
                        raise OllamaUnavailable("unexpected response from Ollama (no message)")
                    self._record_usage(data)
                    return msg
                except httpx.HTTPError as exc:
                    if self._retry_wait(exc, attempt):
                        attempt += 1
                        continue
                    raise OllamaUnavailable(str(exc)) from exc

        # streaming: Ollama returns NDJSON; accumulate content + tool_calls, emit deltas.
        # Retry only while nothing has been emitted yet — we can't un-stream tokens.
        attempt = 0
        while True:
            content: list[str] = []
            tool_calls = None
            try:
                with httpx.stream("POST", f"{self.host}/api/chat", json=payload,
                                  timeout=self.timeout) as r:
                    r.raise_for_status()
                    for line in r.iter_lines():
                        if not line:
                            continue
                        obj = json.loads(line)
                        m = obj.get("message") or {}
                        delta = m.get("content") or ""
                        if delta:
                            content.append(delta)
                            on_token(delta)
                        if m.get("tool_calls"):
                            tool_calls = m["tool_calls"]
                        if obj.get("done"):
                            self._record_usage(obj)     # counts arrive in the final chunk
                            break
                break
            except httpx.HTTPError as exc:
                if not content and self._retry_wait(exc, attempt):
                    attempt += 1
                    continue
                raise OllamaUnavailable(str(exc)) from exc
        msg: dict[str, Any] = {"role": "assistant", "content": "".join(content)}
        if tool_calls:
            msg["tool_calls"] = tool_calls
        return msg

    # ---- OpenAI-compatible call (OpenRouter / OpenAI / vLLM / …) ----------
    def _to_openai_messages(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Translate our internal history into the OpenAI chat schema: assistant tool
        calls need ids + JSON-string arguments, and each tool result needs the matching
        tool_call_id. Tool results are paired by order with the preceding assistant call."""
        out: list[dict[str, Any]] = []
        pending: list[str] = []                  # tool_call ids awaiting their results
        for m in messages:
            role = m.get("role")
            if role == "tool":
                tcid = pending.pop(0) if pending else (m.get("tool_call_id") or "call_0")
                out.append({"role": "tool", "tool_call_id": tcid,
                            "content": m.get("content", "")})
            elif role == "assistant" and m.get("tool_calls"):
                pending = []
                calls = []
                for i, tc in enumerate(m["tool_calls"]):
                    fn = tc.get("function", {})
                    tcid = tc.get("id") or f"call_{i}"
                    pending.append(tcid)
                    args = fn.get("arguments")
                    if isinstance(args, (dict, list)):
                        args = json.dumps(args, ensure_ascii=False)
                    calls.append({"id": tcid, "type": "function",
                                  "function": {"name": fn.get("name", ""),
                                               "arguments": args or "{}"}})
                out.append({"role": "assistant", "content": m.get("content") or None,
                            "tool_calls": calls})
            else:
                out.append({"role": role, "content": m.get("content", "")})
        return out

    def _openai_payload(self, messages, use_tools, tools, fmt, stream):
        payload: dict[str, Any] = {
            "model": self._remote_name(),
            "messages": self._to_openai_messages(messages),
            "stream": stream,
            "temperature": self.temperature,
        }
        if use_tools:
            payload["tools"] = tools if tools is not None else self.tools
        if fmt is not None:
            payload["response_format"] = {"type": "json_object"}   # JSON mode (schema in prompt)
        if stream:
            payload["stream_options"] = {"include_usage": True}
        return payload

    def _chat_openai(self, messages, use_tools=True, on_token=None, tools=None, fmt=None):
        headers = {"Authorization": f"Bearer {self.api_key}",
                   "HTTP-Referer": "https://github.com/JOTARO365/cheng-ai",  # OpenRouter etiquette
                   "X-Title": "CHENG AI"}
        url = f"{self.api_base}/chat/completions"
        payload = self._openai_payload(messages, use_tools, tools, fmt, on_token is not None)

        if on_token is None:
            attempt = 0
            while True:
                try:
                    r = httpx.post(url, json=payload, headers=headers, timeout=self.timeout)
                    r.raise_for_status()
                    data = r.json()
                    choice = (data.get("choices") or [{}])[0].get("message") or {}
                    self._record_usage_openai(data.get("usage"))
                    return self._openai_msg(choice)
                except httpx.HTTPError as exc:
                    if self._retry_wait(exc, attempt):
                        attempt += 1
                        continue
                    raise OllamaUnavailable(self._api_error(exc)) from exc

        # streaming: SSE `data: {...}` chunks; assemble content + fragmented tool_calls.
        attempt = 0
        while True:
            content: list[str] = []
            acc: dict[int, dict[str, Any]] = {}
            usage = None
            try:
                with httpx.stream("POST", url, json=payload, headers=headers,
                                  timeout=self.timeout) as r:
                    r.raise_for_status()
                    for line in r.iter_lines():
                        if not line or not line.startswith("data:"):
                            continue
                        chunk = line[len("data:"):].strip()
                        if chunk == "[DONE]":
                            break
                        obj = json.loads(chunk)
                        if obj.get("usage"):
                            usage = obj["usage"]
                        delta = (obj.get("choices") or [{}])[0].get("delta") or {}
                        if delta.get("content"):
                            content.append(delta["content"])
                            on_token(delta["content"])
                        for tc in delta.get("tool_calls") or []:
                            slot = acc.setdefault(tc.get("index", 0),
                                                  {"id": None, "name": "", "args": []})
                            if tc.get("id"):
                                slot["id"] = tc["id"]
                            fn = tc.get("function") or {}
                            if fn.get("name"):
                                slot["name"] = fn["name"]
                            if fn.get("arguments"):
                                slot["args"].append(fn["arguments"])
                break
            except httpx.HTTPError as exc:
                if not content and not acc and self._retry_wait(exc, attempt):
                    attempt += 1
                    continue
                raise OllamaUnavailable(self._api_error(exc)) from exc
        self._record_usage_openai(usage)
        msg: dict[str, Any] = {"role": "assistant", "content": "".join(content)}
        if acc:
            msg["tool_calls"] = [
                {"id": s["id"], "function": {"name": s["name"], "arguments": "".join(s["args"])}}
                for _i, s in sorted(acc.items())]
        return msg

    @staticmethod
    def _openai_msg(choice: dict[str, Any]) -> dict[str, Any]:
        msg: dict[str, Any] = {"role": "assistant", "content": choice.get("content") or ""}
        if choice.get("tool_calls"):
            msg["tool_calls"] = [
                {"id": tc.get("id"),
                 "function": {"name": (tc.get("function") or {}).get("name", ""),
                              "arguments": (tc.get("function") or {}).get("arguments", "")}}
                for tc in choice["tool_calls"]]
        return msg

    @staticmethod
    def _api_error(exc: httpx.HTTPError) -> str:
        """A clean message for a remote failure — never echo the Authorization header."""
        if isinstance(exc, httpx.HTTPStatusError):
            code = exc.response.status_code
            hint = {401: "bad/missing API key", 402: "out of credits",
                    429: "rate limited", 404: "unknown model id"}.get(code, "")
            return f"remote API error {code}{' — ' + hint if hint else ''}"
        return f"remote API unreachable: {exc}"

    def _record_usage_openai(self, usage: dict[str, Any] | None) -> None:
        if not usage:
            return
        self._accumulate(int(usage.get("prompt_tokens") or 0),
                         int(usage.get("completion_tokens") or 0), 0.0)

    def _accumulate(self, pt: int, ct: int, ms: float) -> None:
        """Update session totals + the per-model tally (keyed by the model in use now)."""
        self.last_usage = {"prompt_tokens": pt, "completion_tokens": ct, "eval_ms": ms}
        self.usage_total["calls"] += 1
        self.usage_total["prompt_tokens"] += pt
        self.usage_total["completion_tokens"] += ct
        self.usage_total["eval_ms"] += ms
        m = self.usage_by_model.setdefault(
            self.model, {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0})
        m["calls"] += 1
        m["prompt_tokens"] += pt
        m["completion_tokens"] += ct

    def _record_usage(self, data: dict[str, Any]) -> None:
        """Capture Ollama's per-call token counts (prompt_eval_count / eval_count) and
        generation time. Cheap and best-effort — missing fields just count as 0."""
        pt = int(data.get("prompt_eval_count") or 0)
        ct = int(data.get("eval_count") or 0)
        ms = float(data.get("eval_duration") or 0) / 1e6      # ns → ms (generation only)
        self._accumulate(pt, ct, ms)

    def usage_summary(self) -> dict[str, float]:
        """Session totals + derived generation speed (tokens/sec) for /usage."""
        u = dict(self.usage_total)
        secs = u["eval_ms"] / 1000.0
        u["tokens_per_sec"] = round(u["completion_tokens"] / secs, 1) if secs else 0.0
        return u

    @staticmethod
    def _is_transient(exc: httpx.HTTPError) -> bool:
        """A retryable failure: connection/timeout/protocol errors, or a 5xx (model
        still loading, server busy). 4xx is a permanent request error — don't retry."""
        if isinstance(exc, httpx.HTTPStatusError):
            return exc.response.status_code >= 500
        return isinstance(exc, httpx.TransportError)

    def _retry_wait(self, exc: httpx.HTTPError, attempt: int) -> bool:
        """Sleep with exponential backoff and return True if the caller should retry;
        False once attempts are exhausted or the error is permanent."""
        if attempt >= self.retries or not self._is_transient(exc):
            return False
        delay = self.backoff * (2 ** attempt)
        log.warning("Ollama call failed (%s); retry %d/%d in %.1fs",
                    exc, attempt + 1, self.retries, delay)
        time.sleep(delay)
        return True


def _tool_msg(name: str, result: Any) -> dict[str, Any]:
    return {"role": "tool", "tool_name": name,
            "content": json.dumps(result, ensure_ascii=False, default=str)}


def _as_args(raw: Any) -> dict[str, Any]:
    """Ollama usually sends tool arguments as a dict, but some builds send a JSON
    string — accept both."""
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {}
        except json.JSONDecodeError:
            return {}
    return {}
