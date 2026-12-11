"""The providers the system knows.

kind: api           a cloud service paid per use, with an API key
      local         an LLM server reached over HTTP on this machine or the LAN
      subscription  a personal subscription sign-in: owner only, trial
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Spec:
    id: str
    kind: str
    base_url: str = ""            # fixed for api providers, the default for local ones
    key: str = "none"             # required | optional | none
    default_model: str = ""
    asks: bool = False            # a subscription the system can already send questions to
    efforts: tuple = ()           # reasoning effort levels it can be asked for

    @property
    def external(self) -> bool:
        """Whether what is sent leaves the company's own machines."""
        return self.kind != "local"

    @property
    def can_ask(self) -> bool:
        """Whether the system can send it a question."""
        return self.kind != "subscription" or self.asks


SPECS: dict[str, Spec] = {s.id: s for s in (
    # The efforts are those each API documents (read 2026-12-11).  A model may take fewer;
    # the provider then refuses and the page says so.
    Spec("anthropic", "api", "https://api.anthropic.com/v1", "required", "claude-opus-5-5",
         efforts=("low", "medium", "high", "xhigh", "max")),
    Spec("openai", "api", "https://api.openai.com/v1", "required",
         efforts=("low", "medium", "high", "xhigh", "max")),
    Spec("gemini", "api", "https://generativelanguage.googleapis.com/v1beta", "required",
         efforts=("low", "medium", "high", "xhigh")),
    Spec("deepseek", "api", "https://api.deepseek.com", "required", efforts=("low", "high", "max")),
    Spec("ollama", "local", "http://127.0.0.1:11434", efforts=("low", "medium", "high", "max")),
    Spec("openai_local", "local", "http://127.0.0.1:1234/v1", "optional",
         efforts=("low", "medium", "high")),
    # Codex says per model which it takes.  agy has none of its own: the model name holds it.
    Spec("codex_cli", "subscription", default_model="default", asks=True,
         efforts=("low", "medium", "high", "xhigh", "max")),
    Spec("agy_cli", "subscription", default_model="claude-opus-5-5-medium", asks=True),
    Spec("chatgpt_siwc", "subscription"),
    Spec("claude_cli", "subscription"),
)}
