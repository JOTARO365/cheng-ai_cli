"""Tests for AI provider management API endpoints (new endpoints added to api_v1.py).

Coverage:
  1. GET /api/v1/ai/status — public, returns active provider + state
  2. GET /api/v1/ai/providers — it_admin only, lists providers with key_hint
  3. POST /api/v1/ai/provider — it_admin + Origin check; stores key, sets active
  4. POST /api/v1/ai/provider/test — it_admin + Origin check; calls fake health
  5. POST /api/v1/ai/claude/login/start — it_admin; lane error → 503
  6. POST /api/v1/ai/claude/login/finish — it_admin; code not logged
  7. Origin wrong on write routes → 403
  8. Non-it_admin → 403 on protected routes
  9. Unknown provider id → 400
  10. confidential dept blocked for external providers (via existing policy)
  11. DeepSeek data_residency_warning=True in provider list
  12. API key never appears in any response
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

# ---------------------------------------------------------------------------
# Test app factory
# ---------------------------------------------------------------------------

def _make_app(
    *,
    stub_auth: bool = True,
    secrets_dir: Path | None = None,
    active_provider: str | None = None,
    cached_state: str = "connected",
) -> Any:
    """Build a minimal FastAPI app with the api_v1 router attached."""
    import os
    if stub_auth:
        os.environ["FM_DEV_STUB_AUTH"] = "1"
    else:
        os.environ.pop("FM_DEV_STUB_AUTH", None)

    if secrets_dir:
        os.environ["FM_SECRETS_DIR"] = str(secrets_dir)

    from fastapi import FastAPI
    from floormon.server import api_v1
    from floormon.server.auth import inject_verifier, _StubVerifier, _NullVerifier

    app = FastAPI()
    verifier = _StubVerifier() if stub_auth else _NullVerifier()
    inject_verifier(verifier)

    # Patch ai_status_cache to return a fixed state
    with patch("floormon.server.ai_status_cache.get_cached_status",
               return_value={"state": cached_state}):
        with patch("floormon.server.ai_config.get_active_provider_id",
                   return_value=active_provider):
            router = api_v1.create_router(
                allowed_origins=frozenset({"http://testclient"}),
            )

    app.include_router(router)
    return app


# TestClient always sends Origin from its base_url — patch allowed_origins to include it.

ORIGIN = "http://testclient"


def _client(app: Any) -> TestClient:
    return TestClient(app, raise_server_exceptions=False)


# ---------------------------------------------------------------------------
# 1. GET /api/v1/ai/status — public
# ---------------------------------------------------------------------------

class TestAiStatus:
    def test_no_active_provider(self):
        with patch("floormon.server.ai_config.get_active_provider_id", return_value=None):
            with patch("floormon.server.ai_status_cache.get_cached_status",
                       return_value={"state": "unavailable"}):
                from fastapi import FastAPI
                from floormon.server import api_v1
                app = FastAPI()
                router = api_v1.create_router(allowed_origins=frozenset({ORIGIN}))
                app.include_router(router)
                c = TestClient(app)
                r = c.get("/api/v1/ai/status")
        assert r.status_code == 200
        d = r.json()
        assert d["data"]["provider"] is None

    def test_with_active_provider(self):
        with patch("floormon.server.ai_config.get_active_provider_id",
                   return_value="claude_cli"):
            with patch("floormon.server.ai_status_cache.get_cached_status",
                       return_value={"state": "connected"}):
                from fastapi import FastAPI
                from floormon.server import api_v1
                app = FastAPI()
                router = api_v1.create_router(allowed_origins=frozenset({ORIGIN}))
                app.include_router(router)
                c = TestClient(app)
                r = c.get("/api/v1/ai/status")
        assert r.status_code == 200
        d = r.json()
        assert d["data"]["provider"] == "claude_cli"
        assert d["data"]["state"] == "connected"
        # Status response MUST NOT contain any credential/key data
        raw = r.text
        assert "api_key" not in raw
        assert "key" not in raw.lower() or "key_hint" in raw


# ---------------------------------------------------------------------------
# 2. GET /api/v1/ai/providers — it_admin only
# ---------------------------------------------------------------------------

class TestListProviders:
    def test_requires_auth(self):
        os.environ.pop("FM_DEV_STUB_AUTH", None)
        from fastapi import FastAPI
        from floormon.server import api_v1
        from floormon.server.auth import inject_verifier, _NullVerifier
        app = FastAPI()
        inject_verifier(_NullVerifier())
        router = api_v1.create_router(allowed_origins=frozenset({ORIGIN}))
        app.include_router(router)
        c = TestClient(app)
        r = c.get("/api/v1/ai/providers")
        assert r.status_code == 403

    def test_returns_provider_list_for_admin(self):
        os.environ["FM_DEV_STUB_AUTH"] = "1"
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["FM_SECRETS_DIR"] = tmp
            from fastapi import FastAPI
            from floormon.server import api_v1
            from floormon.server.auth import inject_verifier, _StubVerifier
            app = FastAPI()
            inject_verifier(_StubVerifier())
            router = api_v1.create_router(allowed_origins=frozenset({ORIGIN}))
            app.include_router(router)
            c = TestClient(app)
            r = c.get("/api/v1/ai/providers")
        assert r.status_code == 200
        providers = r.json()["data"]["providers"]
        ids = {p["id"] for p in providers}
        assert "claude_cli" in ids
        assert "anthropic" in ids
        assert "gemini" in ids
        assert "deepseek" in ids
        assert "ollama" in ids

    def test_key_hint_not_full_key(self):
        """key_hint must never be the full key, only last 4 chars."""
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["FM_SECRETS_DIR"] = tmp
            os.environ["FM_DEV_STUB_AUTH"] = "1"
            # Store a fake key
            from floormon.server.ai_config import set_api_key
            set_api_key("anthropic", "sk-testabc1234xyz")
            from fastapi import FastAPI
            from floormon.server import api_v1
            from floormon.server.auth import inject_verifier, _StubVerifier
            app = FastAPI()
            inject_verifier(_StubVerifier())
            router = api_v1.create_router(allowed_origins=frozenset({ORIGIN}))
            app.include_router(router)
            c = TestClient(app)
            r = c.get("/api/v1/ai/providers")
        providers = r.json()["data"]["providers"]
        anth = next(p for p in providers if p["id"] == "anthropic")
        hint = anth.get("key_hint", "")
        # Must not contain the full key
        assert "sk-testabc1234xyz" not in r.text
        # Hint must be short (last 4 + prefix)
        if hint:
            assert len(hint) <= 10

    def test_deepseek_has_data_residency_warning(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["FM_SECRETS_DIR"] = tmp
            os.environ["FM_DEV_STUB_AUTH"] = "1"
            from fastapi import FastAPI
            from floormon.server import api_v1
            from floormon.server.auth import inject_verifier, _StubVerifier
            app = FastAPI()
            inject_verifier(_StubVerifier())
            router = api_v1.create_router(allowed_origins=frozenset({ORIGIN}))
            app.include_router(router)
            c = TestClient(app)
            r = c.get("/api/v1/ai/providers")
        providers = r.json()["data"]["providers"]
        ds = next(p for p in providers if p["id"] == "deepseek")
        assert ds.get("data_residency_warning") is True


# ---------------------------------------------------------------------------
# 3. POST /api/v1/ai/provider — sets active provider
# ---------------------------------------------------------------------------

class TestSetProvider:
    def _setup(self, tmp: str) -> TestClient:
        os.environ["FM_DEV_STUB_AUTH"] = "1"
        os.environ["FM_SECRETS_DIR"] = tmp
        from fastapi import FastAPI
        from floormon.server import api_v1
        from floormon.server.auth import inject_verifier, _StubVerifier
        app = FastAPI()
        inject_verifier(_StubVerifier())
        router = api_v1.create_router(allowed_origins=frozenset({ORIGIN}))
        app.include_router(router)
        return TestClient(app)

    def test_set_provider_with_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            c = self._setup(tmp)
            r = c.post(
                "/api/v1/ai/provider",
                json={"id": "anthropic", "api_key": "sk-secret1234"},
                headers={"Origin": ORIGIN},
            )
        assert r.status_code == 200
        assert r.json()["data"]["set"] == "anthropic"
        # Key must NOT appear in the response
        assert "sk-secret1234" not in r.text

    def test_unknown_provider_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            c = self._setup(tmp)
            r = c.post(
                "/api/v1/ai/provider",
                json={"id": "fakeprovider"},
                headers={"Origin": ORIGIN},
            )
        assert r.status_code == 400

    def test_wrong_origin_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            c = self._setup(tmp)
            r = c.post(
                "/api/v1/ai/provider",
                json={"id": "anthropic"},
                headers={"Origin": "http://evil.example.com"},
            )
        assert r.status_code == 403

    def test_ollama_private_base_url_accepted(self):
        with tempfile.TemporaryDirectory() as tmp:
            c = self._setup(tmp)
            r = c.post(
                "/api/v1/ai/provider",
                json={"id": "ollama", "base_url": "http://192.168.1.100:11434"},
                headers={"Origin": ORIGIN},
            )
        assert r.status_code == 200

    def test_ollama_external_base_url_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            c = self._setup(tmp)
            r = c.post(
                "/api/v1/ai/provider",
                json={"id": "ollama", "base_url": "http://example.com/api"},
                headers={"Origin": ORIGIN},
            )
        assert r.status_code == 400

    def test_key_stored_not_logged(self, caplog):
        import logging
        with tempfile.TemporaryDirectory() as tmp:
            c = self._setup(tmp)
            with caplog.at_level(logging.DEBUG):
                c.post(
                    "/api/v1/ai/provider",
                    json={"id": "openai", "api_key": "sk-openai-supersecret"},
                    headers={"Origin": ORIGIN},
                )
        # Key must not appear anywhere in logs
        assert "sk-openai-supersecret" not in caplog.text


# ---------------------------------------------------------------------------
# 4. POST /api/v1/ai/provider/test
# ---------------------------------------------------------------------------

class TestTestProvider:
    def _setup(self, tmp: str) -> TestClient:
        os.environ["FM_DEV_STUB_AUTH"] = "1"
        os.environ["FM_SECRETS_DIR"] = tmp
        from fastapi import FastAPI
        from floormon.server import api_v1
        from floormon.server.auth import inject_verifier, _StubVerifier
        app = FastAPI()
        inject_verifier(_StubVerifier())
        router = api_v1.create_router(allowed_origins=frozenset({ORIGIN}))
        app.include_router(router)
        return TestClient(app)

    def test_test_ollama_returns_ok_structure(self):
        with tempfile.TemporaryDirectory() as tmp:
            c = self._setup(tmp)
            # Patch httpx to simulate ollama responding
            with patch("httpx.get") as mock_get:
                mock_get.return_value = MagicMock(
                    status_code=200,
                    json=lambda: {"models": [{"name": "qwen2.5:3b"}]},
                )
                r = c.post(
                    "/api/v1/ai/provider/test",
                    json={"id": "ollama"},
                    headers={"Origin": ORIGIN},
                )
        assert r.status_code == 200
        d = r.json()["data"]
        assert "ok" in d
        assert "latency_ms" in d

    def test_test_no_key_returns_no_key_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            c = self._setup(tmp)
            r = c.post(
                "/api/v1/ai/provider/test",
                json={"id": "anthropic"},
                headers={"Origin": ORIGIN},
            )
        assert r.status_code == 200
        d = r.json()["data"]
        assert d["ok"] is False
        assert d["error_code"] == "no_key"

    def test_unknown_provider_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            c = self._setup(tmp)
            r = c.post(
                "/api/v1/ai/provider/test",
                json={"id": "unknown"},
                headers={"Origin": ORIGIN},
            )
        assert r.status_code == 400


# ---------------------------------------------------------------------------
# 5. POST /ai/claude/login/start — lane error → 503
# ---------------------------------------------------------------------------

class TestClaudeLogin:
    def _setup(self) -> TestClient:
        os.environ["FM_DEV_STUB_AUTH"] = "1"
        from fastapi import FastAPI
        from floormon.server import api_v1
        from floormon.server.auth import inject_verifier, _StubVerifier
        app = FastAPI()
        inject_verifier(_StubVerifier())
        router = api_v1.create_router(allowed_origins=frozenset({ORIGIN}))
        app.include_router(router)
        return TestClient(app)

    def test_login_start_lane_error_returns_503(self):
        from floormon.lanes.runner import LaneError, LaneResult
        c = self._setup()
        # Patch LaneRunner to raise LaneError (WSL not available)
        with patch("floormon.lanes.runner.LaneRunner.submit",
                   side_effect=LaneError("wsl not found")):
            r = c.post(
                "/api/v1/ai/claude/login/start",
                headers={"Origin": ORIGIN},
            )
        assert r.status_code == 503

    def test_login_finish_code_not_in_response(self):
        from floormon.lanes.runner import LaneError
        c = self._setup()
        secret_code = "oauth-secret-code-12345"
        with patch("floormon.lanes.runner.LaneRunner.submit",
                   side_effect=LaneError("not installed")):
            r = c.post(
                "/api/v1/ai/claude/login/finish",
                json={"code": secret_code},
                headers={"Origin": ORIGIN},
            )
        # The secret code must NOT appear in the response body
        assert secret_code not in r.text
        assert r.status_code == 503


# ---------------------------------------------------------------------------
# 6. confidential dept — external providers blocked by existing policy
# ---------------------------------------------------------------------------

class TestConfidentialPolicy:
    def test_external_provider_ids_flagged(self):
        """External providers should be in EXTERNAL_PROVIDER_IDS."""
        from floormon.server.ai_config import EXTERNAL_PROVIDER_IDS
        assert "claude_cli" in EXTERNAL_PROVIDER_IDS
        assert "anthropic" in EXTERNAL_PROVIDER_IDS
        assert "gemini" in EXTERNAL_PROVIDER_IDS
        assert "deepseek" in EXTERNAL_PROVIDER_IDS
        # local ollama should NOT be external
        assert "ollama" not in EXTERNAL_PROVIDER_IDS


# ---------------------------------------------------------------------------
# 7. [FX-85] DeepSeek adapter sends requests to api.deepseek.com only
# ---------------------------------------------------------------------------

class TestDeepSeekEndpoint:
    """[FX-85] DeepSeek key must go to api.deepseek.com, never openrouter."""

    def test_deepseek_uses_deepseek_host(self):
        """get_provider(deepseek) must configure brain.api_base = api.deepseek.com."""
        import os
        from unittest.mock import patch, MagicMock

        # Set up minimal brain mock
        fake_brain = MagicMock()
        fake_brain.model = "api:deepseek-chat"
        fake_brain.temperature = 0.2
        fake_brain.last_usage = {}
        fake_brain.api_key = ""
        fake_brain.api_base = "https://openrouter.ai/api/v1"  # wrong default

        with patch.dict(os.environ, {
            "FM_LLM_PROVIDER": "deepseek",
            "DEEPSEEK_API_KEY": "sk-ds-test",
        }, clear=False):
            with patch("floormon.server.ai_config.get_active_provider_id", return_value=None):
                from ai.providers import get_provider
                p = get_provider(brain=fake_brain)

        # After get_provider, brain.api_base must NOT be openrouter
        assert "openrouter" not in fake_brain.api_base, (
            f"DeepSeek key went to openrouter! brain.api_base={fake_brain.api_base!r}. "
            "Must be api.deepseek.com."
        )
        assert "deepseek.com" in fake_brain.api_base, (
            f"brain.api_base should point to api.deepseek.com, got {fake_brain.api_base!r}"
        )


# ---------------------------------------------------------------------------
# 8. [FX-85] SSRF-style base_url rejected by _is_safe_base_url
# ---------------------------------------------------------------------------

class TestSsrfBaseUrl:
    """[FX-85] http://127.0.0.1:80@evil.example/ must return 400."""

    def _setup(self, tmp: str) -> "TestClient":
        os.environ["FM_DEV_STUB_AUTH"] = "1"
        os.environ["FM_SECRETS_DIR"] = tmp
        from fastapi import FastAPI
        from floormon.server import api_v1
        from floormon.server.auth import inject_verifier, _StubVerifier
        app = FastAPI()
        inject_verifier(_StubVerifier())
        router = api_v1.create_router(allowed_origins=frozenset({ORIGIN}))
        app.include_router(router)
        from fastapi.testclient import TestClient
        return TestClient(app)

    def test_ssrf_url_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            c = self._setup(tmp)
            r = c.post(
                "/api/v1/ai/provider",
                json={"id": "ollama", "base_url": "http://127.0.0.1:80@evil.example/"},
                headers={"Origin": ORIGIN},
            )
        assert r.status_code == 400, (
            f"SSRF-style URL should return 400, got {r.status_code}. "
            "_is_safe_base_url must use urllib.parse + ipaddress to detect @-based SSRF."
        )

    def test_userinfo_url_rejected(self):
        """http://user:pass@192.168.1.1/ has userinfo; must be rejected or treated as SSRF."""
        with tempfile.TemporaryDirectory() as tmp:
            c = self._setup(tmp)
            r = c.post(
                "/api/v1/ai/provider",
                json={"id": "ollama", "base_url": "http://user:pass@192.168.1.1/"},
                headers={"Origin": ORIGIN},
            )
        # Userinfo makes the host ambiguous — must reject
        assert r.status_code == 400, (
            f"URL with userinfo should return 400, got {r.status_code}."
        )


# ---------------------------------------------------------------------------
# 9. [FX-85] claude_cli provider test returns connected/not_connected, not unavailable
# ---------------------------------------------------------------------------

class TestClaudeCliProviderTestAsync:
    """[FX-85] POST /ai/provider/test {id:claude_cli} must not return 'unavailable'
    due to a nested event loop error; it must return the actual state."""

    def _setup(self) -> "TestClient":
        os.environ["FM_DEV_STUB_AUTH"] = "1"
        from fastapi import FastAPI
        from floormon.server import api_v1
        from floormon.server.auth import inject_verifier, _StubVerifier
        app = FastAPI()
        inject_verifier(_StubVerifier())
        router = api_v1.create_router(allowed_origins=frozenset({ORIGIN}))
        app.include_router(router)
        from fastapi.testclient import TestClient
        return TestClient(app)

    def test_claude_cli_test_returns_state_not_unavailable(self):
        """Mock ClaudeCliProvider.health_detail to return not_connected;
        the route must relay that — not swallow it as 'unavailable'."""
        from fastapi.testclient import TestClient
        from unittest.mock import patch

        c = self._setup()
        with patch(
            "ai.providers.claude_cli.ClaudeCliProvider.health_detail",
            return_value={"state": "not_connected", "plan_line": ""},
        ):
            r = c.post(
                "/api/v1/ai/provider/test",
                json={"id": "claude_cli"},
                headers={"Origin": ORIGIN},
            )
        assert r.status_code == 200
        d = r.json()["data"]
        assert d["ok"] is False
        # Must NOT be "unavailable" — that is the error code when health_detail
        # throws "Cannot run the event loop while another loop is running"
        assert d.get("error_code") != "unavailable", (
            "error_code='unavailable' means health_detail() threw a RuntimeError "
            "due to a nested event loop. Fix: run health_detail() in asyncio.to_thread."
        )
        assert d.get("error_code") == "not_connected"

    def test_claude_cli_connected_state(self):
        """When CLI is logged in, test must return ok=True."""
        from fastapi.testclient import TestClient
        from unittest.mock import patch

        c = self._setup()
        with patch(
            "ai.providers.claude_cli.ClaudeCliProvider.health_detail",
            return_value={"state": "connected", "plan_line": "Sign-in ends: 2026-12-31"},
        ):
            r = c.post(
                "/api/v1/ai/provider/test",
                json={"id": "claude_cli"},
                headers={"Origin": ORIGIN},
            )
        assert r.status_code == 200
        d = r.json()["data"]
        assert d["ok"] is True


# ---------------------------------------------------------------------------
# 10. [FX-85] get_provider() uses ai_config saved provider + key
# ---------------------------------------------------------------------------

class TestGetProviderFromConfig:
    """[FX-85] After POST /ai/provider {id:gemini, api_key:...},
    get_provider() must return GeminiProvider using that key."""

    def test_get_provider_reads_saved_config(self):
        """get_provider() must prefer ai_config saved provider over FM_LLM_PROVIDER env."""
        import os
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as tmp:
            os.environ["FM_SECRETS_DIR"] = tmp
            # Simulate: admin previously saved gemini as active provider with a key
            from floormon.server.ai_config import set_active_provider_id, set_api_key
            set_active_provider_id("gemini")
            set_api_key("gemini", "sk-gemini-test-key")

            # Even if env says ollama, ai_config takes precedence
            with patch.dict(os.environ, {"FM_LLM_PROVIDER": "ollama"}, clear=False):
                from importlib import reload
                import ai.providers as _p
                reload(_p)
                from ai.providers import get_provider
                p = get_provider(brain=None)

        from ai.providers.gemini import GeminiProvider
        assert isinstance(p, GeminiProvider), (
            f"Expected GeminiProvider (from saved ai_config), got {type(p).__name__}. "
            "get_provider() must read active provider from ai_config, not just env."
        )
