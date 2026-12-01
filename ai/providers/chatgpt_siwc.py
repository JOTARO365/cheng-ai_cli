"""ChatGPT SIWC provider — Sign in with ChatGPT adapter.

Reuses OpenAIProvider but supplies the bearer access token from stored SIWC
credentials instead of a static API key.  Targets the OpenAI Responses API
(POST /v1/responses) via the OpenAI-compatible base URL.

Token management:
- Fetches a valid access token before each request via siwc.get_access_token().
- Refresh (near-expiry) is handled inside get_access_token(); transparent here.
- On token_expired from the API: retries once after a fresh token refresh.
- On subscription_sharing_invalid_user (401): raises ProviderError — re-auth required.
- On subscription_sharing_usage_limit_exceeded (429): raises ProviderError — plan limit.

UNVERIFIED items (marked inline):
- Exact Responses API base URL path and format (assumed same as Chat Completions).
- Exact error codes / HTTP status codes from the Responses API when tokens fail.
- Whether Brain._chat routes to Responses API when model uses 'api:' prefix.
  Currently Brain routes all 'api:*' to the OpenAI-compatible Chat endpoint —
  may need a separate httpx call to POST /v1/responses when that endpoint differs.
  Marked UNVERIFIED pending live test.

Security:
- Bearer token is injected as brain.api_key; it is never logged (Brain strips it).
- record_audit() is called before every request.
"""
from __future__ import annotations

import logging
from typing import Any

from ai.brain import Brain, OllamaUnavailable
from ai.providers.base import ChatResult, LLMProvider, ModelBlockedError, ProviderError
from ai.providers.ollama import _brain_msg_to_result

log = logging.getLogger(__name__)

# UNVERIFIED: Responses API may require a different base URL.
# Using the standard OpenAI base; adjust once confirmed.
_RESPONSES_BASE = "https://api.openai.com/v1"
_DEFAULT_MODEL = "gpt-4o"


class ChatGPTSIWCProvider(LLMProvider):
    """LLMProvider that calls the OpenAI Responses API using a SIWC bearer token.

    Bearer token is retrieved (and refreshed if near-expiry) on each chat() call
    via floormon.server.siwc.get_access_token().  The token is injected into Brain
    as the api_key field; Brain never logs it.
    """

    is_external = True  # data leaves the local machine; calls go to OpenAI

    def __init__(self, brain: Brain, model: str | None = None) -> None:
        self._brain = brain
        # Set base URL to OpenAI (not OpenRouter)
        self._brain.api_base = _RESPONSES_BASE
        model_name = model or _DEFAULT_MODEL
        # Ensure Brain's remote path prefix
        if not model_name.startswith("api:"):
            model_name = "api:" + model_name
        self._brain.model = model_name

    @property
    def model(self) -> str:
        return self._brain.model

    def health(self) -> bool:
        """Check if stored SIWC credentials exist and have a valid access token."""
        try:
            from floormon.server.siwc import load_credentials
            creds = load_credentials()
            return bool(creds.get("access_token")) and creds.get("chatgpt_tokens_use_direct", False)
        except Exception:
            return False

    def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int = 2048,
        temperature: float = 0.2,
        dept: str | None = None,
    ) -> ChatResult:
        # Policy: external provider blocked for confidential dept.
        self.check_dept_policy(self._brain.model, dept)

        # Audit before data leaves the local machine.
        self.record_audit("chat_message", "chatgpt_siwc", self._brain.model)

        # Get a valid access token (refreshes near-expiry automatically).
        token = self._get_token()
        self._brain.api_key = token  # injected; Brain never logs api_key

        result = self._do_chat(messages, tools, max_tokens, temperature)
        return result

    def _get_token(self) -> str:
        """Return a valid access token or raise ProviderError."""
        from floormon.server.siwc import SIWCError, get_access_token
        try:
            return get_access_token()
        except SIWCError as exc:
            raise ProviderError(f"SIWC token error ({exc.code}): {exc.detail}") from exc

    def _do_chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        max_tokens: int,
        temperature: float,
        _retry: bool = True,
    ) -> ChatResult:
        """Call Brain, retrying once on token-expired error from the API.

        UNVERIFIED: exact error shape from Responses API when token expires.
        """
        original_temp = self._brain.temperature
        self._brain.temperature = temperature
        try:
            msg = self._brain._chat(messages, use_tools=tools is not None, tools=tools)
        except OllamaUnavailable as exc:
            raise ProviderError(str(exc)) from exc
        except Exception as exc:
            # UNVERIFIED: check if Brain surfaces Responses API 401/429 here.
            err_str = str(exc).lower()
            if _retry and ("token_expired" in err_str or "subscription_sharing_invalid_user" in err_str):
                log.info("siwc: token_expired from API — refreshing once")
                from floormon.server.siwc import SIWCError, get_access_token, load_credentials
                try:
                    # Force refresh by clearing expires_at
                    creds = load_credentials()
                    creds["expires_at"] = 0.0
                    from floormon.server.siwc import save_credentials
                    save_credentials(creds)
                    token = get_access_token()
                    self._brain.api_key = token
                except SIWCError as siwc_exc:
                    raise ProviderError(f"SIWC re-auth needed ({siwc_exc.code})") from siwc_exc
                return self._do_chat(messages, tools, max_tokens, temperature, _retry=False)
            if "subscription_sharing_usage_limit_exceeded" in err_str:
                raise ProviderError("ChatGPT plan usage limit exceeded (subscription_sharing_usage_limit_exceeded)") from exc
            raise ProviderError(str(exc)) from exc
        finally:
            self._brain.temperature = original_temp

        return _brain_msg_to_result(msg, self._brain)
