"""LLM Provider layer for CHENG Floor Monitor.

Selects and returns the configured LLMProvider based on FM_LLM_PROVIDER env var.

Supported values (case-insensitive):
  ollama        — local Ollama (default)
  anthropic     — Anthropic Messages API (requires ANTHROPIC_API_KEY)
  openai        — OpenAI-compatible endpoint via OpenRouter (requires OPENROUTER_API_KEY
                  or OPENAI_API_KEY)
  claude_cli    — Claude via WSL lane (requires WSL fm-claude setup; see docs/CLAUDE_LANE.md)
  gemini        — Google Gemini API (requires GEMINI_API_KEY)
  deepseek      — DeepSeek API, OpenAI-compatible (requires DEEPSEEK_API_KEY)
  chatgpt_siwc  — ChatGPT via Sign in with ChatGPT (SIWC); requires stored SIWC credentials
                  from GET /api/v1/ai/chatgpt/login/start + /auth/callback flow

Design rule: external providers are only enabled when explicitly configured.
If FM_LLM_PROVIDER is not set, the system stays local (ollama).
"""
from __future__ import annotations

import os
from typing import TYPE_CHECKING

from ai.providers.base import (
    ChatResult,
    LLMProvider,
    ModelBlockedError,
    ProviderError,
)

if TYPE_CHECKING:
    from ai.brain import Brain

__all__ = [
    "LLMProvider",
    "ChatResult",
    "ProviderError",
    "ModelBlockedError",
    "get_provider",
    "make_ollama_provider",
]


def make_ollama_provider(brain: "Brain") -> LLMProvider:
    """Convenience: build an OllamaProvider from an existing Brain instance."""
    from ai.providers.ollama import OllamaProvider
    return OllamaProvider(brain)


def get_provider(brain: "Brain | None" = None) -> LLMProvider:
    """Return the LLMProvider for the active configuration.

    Priority (highest first):
      1. ai_config.get_active_provider_id() — set via POST /api/v1/ai/provider
      2. FM_LLM_PROVIDER env var
      3. default: "ollama"

    For providers that require an API key, the key is read from:
      1. ai_config.get_api_key(provider_id)
      2. The provider-specific env var (ANTHROPIC_API_KEY, GEMINI_API_KEY, etc.)

    Args:
        brain: An existing Brain instance.  Required for 'ollama', 'openai', 'deepseek',
               and 'chatgpt_siwc' adapters.  Ignored for 'anthropic', 'claude_cli', 'gemini'.

    Raises:
        ValueError: for an unknown provider value.
    """
    # Import here to avoid circular imports at module load time
    try:
        from floormon.server.ai_config import (
            get_active_provider_id as _get_active,
            get_api_key as _get_key,
        )
        saved_id = _get_active()
    except Exception:
        saved_id = None
        _get_key = lambda pid: None  # noqa: E731

    if saved_id == "codex_cli":
        saved_id = None     # the web assistant's own lane; this older program cannot use it

    # ai_config saved provider takes precedence over env
    provider_name = (
        saved_id
        or os.environ.get("FM_LLM_PROVIDER", "ollama")
    ).lower().strip()

    if provider_name == "ollama":
        if brain is None:
            raise ValueError("ollama provider requires a Brain instance")
        from ai.providers.ollama import OllamaProvider
        return OllamaProvider(brain)

    if provider_name == "anthropic":
        from ai.providers.anthropic import AnthropicProvider
        key = _get_key("anthropic") or os.environ.get("ANTHROPIC_API_KEY", "")
        return AnthropicProvider(api_key=key or None)

    if provider_name == "openai":
        if brain is None:
            raise ValueError("openai provider requires a Brain instance")
        from ai.providers.openai import OpenAIProvider
        key = _get_key("openai") or os.environ.get("OPENROUTER_API_KEY") or os.environ.get("OPENAI_API_KEY", "")
        return OpenAIProvider(brain, api_key=key or None)

    if provider_name == "claude_cli":
        from ai.providers.claude_cli import ClaudeCliProvider
        return ClaudeCliProvider()

    if provider_name == "gemini":
        from ai.providers.gemini import GeminiProvider
        key = _get_key("gemini") or os.environ.get("GEMINI_API_KEY", "")
        return GeminiProvider(api_key=key or None)

    if provider_name == "deepseek":
        # Uses the OpenAI-compatible adapter with DeepSeek's endpoint.
        # WHY api_base parameter: setting p._base_url after construction is
        # a dead write — OpenAIProvider reads brain.api_base, not _base_url.
        # Passing api_base= in the constructor sets brain.api_base correctly.
        from ai.providers.openai import OpenAIProvider
        key = _get_key("deepseek") or os.environ.get("DEEPSEEK_API_KEY", "")
        if brain is None:
            raise ValueError("deepseek provider requires a Brain instance")
        return OpenAIProvider(
            brain,
            api_key=key or None,
            api_base="https://api.deepseek.com/v1",
        )

    if provider_name == "openai_local":
        from ai.providers.openai import OpenAIProvider
        from floormon.ai import service as ai_service
        spec = ai_service.SPECS["openai_local"]
        if brain is None:
            raise ValueError("openai_local provider requires a Brain instance")
        return OpenAIProvider(brain, api_key=ai_service.key_of(spec) or None,
                              api_base=ai_service.base_url(spec))

    if provider_name == "chatgpt_siwc":
        if brain is None:
            raise ValueError("chatgpt_siwc provider requires a Brain instance")
        from ai.providers.chatgpt_siwc import ChatGPTSIWCProvider
        return ChatGPTSIWCProvider(brain)

    source = "saved provider" if saved_id else "FM_LLM_PROVIDER"
    raise ValueError(
        f"Unknown {source} value {provider_name!r}. "
        "Valid values: ollama (default), anthropic, openai, claude_cli, gemini, deepseek, chatgpt_siwc."
    )
