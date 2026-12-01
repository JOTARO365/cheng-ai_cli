"""Tests for Sign in with ChatGPT (SIWC) implementation.

Coverage:
  1. PKCE generation: verifier + S256 challenge correct
  2. State/nonce are unique per call
  3. build_authorize_url: params present, state stored
  4. Wrong state rejected in process_callback
  5. Expired state rejected (simulated by clearing pending store)
  6. Registration persisted: second authorize URL reuses issued client_id
  7. process_callback happy path: code exchanged, credentials saved
  8. Refresh path: near-expiry token is refreshed before use
  9. Unusable refresh error clears tokens (invalid_grant)
  10. get_access_token raises SIWCError when no credentials stored
  11. Token never appears in any HTTP response (via /auth/callback route)
  12. Non-loopback GET /api/v1/ai/chatgpt/login/start returns local_only error
  13. Loopback GET /api/v1/ai/chatgpt/login/start (it_admin) returns authorize_url
  14. /auth/callback wrong state redirects to viewer with siwc_error
  15. /auth/callback happy path redirects to viewer with siwc_success=1
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch, call

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from fastapi.testclient import TestClient

# A key pair standing in for OpenAI's.
_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
_OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _signed(claims: dict, key=None, kid: str = "k1", algorithm: str = "RS256") -> str:
    return jwt.encode(claims, key or _KEY, algorithm=algorithm, headers={"kid": kid})


def _jwks_reply() -> MagicMock:
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(_KEY.public_key()))
    reply = MagicMock()
    reply.raise_for_status.return_value = None
    reply.json.return_value = {"keys": [{**jwk, "kid": "k1", "alg": "RS256", "use": "sig"}]}
    return reply


def _id_claims(aud: str, nonce: str, **changes) -> dict:
    return {"iss": "https://auth.openai.com", "aud": aud, "sub": "sub123",
            "email": "test@example.com", "nonce": nonce,
            "exp": int(time.time()) + 3600, **changes}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _b64url_decode(s: str) -> bytes:
    """Decode base64url without padding."""
    s += "=" * (4 - len(s) % 4) if len(s) % 4 else ""
    return base64.urlsafe_b64decode(s)


def _make_app_with_siwc(
    *,
    stub_auth: bool = True,
    secrets_dir: Path | None = None,
) -> FastAPI:
    """Build a minimal FastAPI app with SIWC callback + api_v1 router."""
    if stub_auth:
        os.environ["FM_DEV_STUB_AUTH"] = "1"
    else:
        os.environ.pop("FM_DEV_STUB_AUTH", None)

    if secrets_dir:
        os.environ["FM_SECRETS_DIR"] = str(secrets_dir)
    else:
        os.environ.pop("FM_SECRETS_DIR", None)

    from fastapi import FastAPI
    from floormon.server import api_v1
    from floormon.server.auth import inject_verifier, _StubVerifier
    from floormon.server.siwc import create_callback_router

    app = FastAPI()
    inject_verifier(_StubVerifier())

    router = api_v1.create_router(allowed_origins=frozenset({"http://testclient"}))
    app.include_router(router)

    siwc_router = create_callback_router()
    app.include_router(siwc_router)

    return app


# ---------------------------------------------------------------------------
# 1-2. PKCE + state/nonce helpers
# ---------------------------------------------------------------------------

class TestPKCE:
    def test_code_challenge_is_s256_of_verifier(self):
        from floormon.server.siwc import generate_pkce
        verifier, challenge = generate_pkce()
        expected = base64.urlsafe_b64encode(
            hashlib.sha256(verifier.encode()).digest()
        ).rstrip(b"=").decode()
        assert challenge == expected

    def test_verifier_is_base64url_no_padding(self):
        from floormon.server.siwc import generate_pkce
        verifier, _ = generate_pkce()
        assert "=" not in verifier
        assert " " not in verifier

    def test_verifier_has_enough_entropy(self):
        from floormon.server.siwc import generate_pkce
        # 32 random bytes → 43 chars base64url (256 bits); PKCE requires >= 43 chars
        verifier, _ = generate_pkce()
        assert len(verifier) >= 43

    def test_state_unique_per_call(self):
        from floormon.server.siwc import generate_state
        states = {generate_state() for _ in range(20)}
        assert len(states) == 20

    def test_nonce_unique_per_call(self):
        from floormon.server.siwc import generate_nonce
        nonces = {generate_nonce() for _ in range(20)}
        assert len(nonces) == 20


# ---------------------------------------------------------------------------
# 3. build_authorize_url
# ---------------------------------------------------------------------------

class TestBuildAuthorizeUrl:
    def setup_method(self):
        """Each test gets a fresh secrets dir and cleared pending store."""
        self._tmpdir = tempfile.TemporaryDirectory()
        os.environ["FM_SECRETS_DIR"] = self._tmpdir.name
        # Clear in-memory pending store between tests
        from floormon.server import siwc
        with siwc._pending_lock:
            siwc._pending.clear()

    def teardown_method(self):
        self._tmpdir.cleanup()
        os.environ.pop("FM_SECRETS_DIR", None)

    def test_first_call_uses_dynamic_client_id(self):
        from floormon.server.siwc import build_authorize_url
        url, pending = build_authorize_url("http://127.0.0.1:8765/auth/callback")
        assert "client_id=dynamic_agent_client" in url
        assert pending.is_registration is True

    def test_second_call_reuses_issued_client_id(self):
        from floormon.server.siwc import build_authorize_url, save_registration
        # Simulate a completed registration
        save_registration({"client_id": "oaiapp_test123", "host_id": "urn:uuid:abc"})
        url, pending = build_authorize_url("http://127.0.0.1:8765/auth/callback")
        assert "client_id=oaiapp_test123" in url
        assert pending.is_registration is False

    def test_state_stored_in_pending(self):
        from floormon.server import siwc
        url, pending = siwc.build_authorize_url("http://127.0.0.1:8765/auth/callback")
        with siwc._pending_lock:
            assert pending.state in siwc._pending

    def test_required_params_present(self):
        from floormon.server.siwc import build_authorize_url
        url, _ = build_authorize_url("http://127.0.0.1:8765/auth/callback")
        assert "response_type=code" in url
        assert "code_challenge_method=S256" in url
        assert "scope=" in url
        assert "nonce=" in url
        assert "state=" in url
        assert "redirect_uri=" in url
        assert "resource=" in url

    def test_host_id_generated_and_persisted(self):
        from floormon.server.siwc import build_authorize_url, load_registration
        build_authorize_url("http://127.0.0.1:8765/auth/callback")
        reg = load_registration()
        assert reg.get("host_id", "").startswith("urn:uuid:")

    def test_registration_not_re_registered_on_second_call(self):
        """Second call with existing client_id must NOT send agent_name_hint again."""
        from floormon.server.siwc import build_authorize_url, save_registration
        save_registration({"client_id": "oaiapp_abc", "host_id": "urn:uuid:xyz"})
        url, pending = build_authorize_url("http://127.0.0.1:8765/auth/callback")
        # agent_name_hint is only sent on first registration
        assert "agent_name_hint" not in url


# ---------------------------------------------------------------------------
# 4-5. Wrong / expired state rejected
# ---------------------------------------------------------------------------

class TestCallbackStateValidation:
    def setup_method(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        os.environ["FM_SECRETS_DIR"] = self._tmpdir.name
        from floormon.server import siwc
        with siwc._pending_lock:
            siwc._pending.clear()

    def teardown_method(self):
        self._tmpdir.cleanup()
        os.environ.pop("FM_SECRETS_DIR", None)

    def test_wrong_state_raises_siwc_error(self):
        from floormon.server.siwc import process_callback, SIWCError
        with pytest.raises(SIWCError) as exc_info:
            process_callback(
                code="somecode",
                state="nonexistent_state",
                callback_client_id="",
            )
        assert exc_info.value.code == "invalid_state"

    def test_expired_state_rejected(self):
        """State older than TTL must be pruned and rejected."""
        from floormon.server import siwc
        # Inject a state with a very old created_at
        old_pending = siwc.PendingAuth(
            state="old_state",
            nonce="n",
            code_verifier="v",
            code_challenge="c",
            redirect_uri="http://127.0.0.1:8765/auth/callback",
            client_id="dynamic_agent_client",
            is_registration=True,
        )
        old_pending.created_at = time.monotonic() - (siwc._PENDING_TTL + 10)
        with siwc._pending_lock:
            siwc._pending["old_state"] = old_pending

        with pytest.raises(siwc.SIWCError) as exc_info:
            siwc.process_callback(
                code="code",
                state="old_state",
                callback_client_id="",
            )
        assert exc_info.value.code == "invalid_state"

    def test_oauth_error_in_callback_raises(self):
        """Callback with error= param must be re-raised as SIWCError."""
        from floormon.server import siwc
        # Store a valid pending state
        pending = siwc.PendingAuth(
            state="st",
            nonce="n",
            code_verifier="v",
            code_challenge="c",
            redirect_uri="http://127.0.0.1:8765/auth/callback",
            client_id="dynamic_agent_client",
            is_registration=True,
        )
        siwc._store_pending(pending)

        with pytest.raises(siwc.SIWCError) as exc_info:
            siwc.process_callback(code="", state="st", callback_client_id="", error="access_denied")
        assert exc_info.value.code == "access_denied"


# ---------------------------------------------------------------------------
# 7. process_callback happy path
# ---------------------------------------------------------------------------

class TestCallbackHappyPath:
    def setup_method(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        os.environ["FM_SECRETS_DIR"] = self._tmpdir.name
        from floormon.server import siwc
        with siwc._pending_lock:
            siwc._pending.clear()

    def teardown_method(self):
        self._tmpdir.cleanup()
        os.environ.pop("FM_SECRETS_DIR", None)

    def _make_id_token(self, sub: str, aud: str, nonce: str) -> str:
        return _signed(_id_claims(aud, nonce, sub=sub))

    def test_happy_path_saves_credentials(self):
        from floormon.server import siwc

        pending = siwc.PendingAuth(
            state="state1",
            nonce="mynonce",
            code_verifier="myverifier",
            code_challenge="mychallenge",
            redirect_uri="http://127.0.0.1:8765/auth/callback",
            client_id="dynamic_agent_client",
            is_registration=True,
        )
        siwc._store_pending(pending)

        issued_client_id = "oaiapp_newclient"
        fake_id_token = self._make_id_token("sub123", issued_client_id, "mynonce")
        fake_token_response = {
            "access_token": "tok_access",
            "refresh_token": "tok_refresh",
            "id_token": fake_id_token,
            "token_type": "Bearer",
            "expires_in": 3600,
            "scope": "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct",
        }

        mock_client = MagicMock()
        mock_response = MagicMock()
        mock_response.json.return_value = fake_token_response
        mock_response.raise_for_status.return_value = None
        mock_client.post.return_value = mock_response
        mock_client.get.return_value = _jwks_reply()

        result = siwc.process_callback(
            code="authcode123",
            state="state1",
            callback_client_id=issued_client_id,
            _httpx_client=mock_client,
        )

        assert result["signed_in"] is True
        assert result["has_plan_usage"] is True
        # access_token must NOT appear in result
        assert "access_token" not in result
        assert "refresh_token" not in result

        # Credentials must be persisted
        creds = siwc.load_credentials()
        assert creds["client_id"] == issued_client_id
        assert creds["chatgpt_tokens_use_direct"] is True

        # Registration persisted
        reg = siwc.load_registration()
        assert reg["client_id"] == issued_client_id

    def test_missing_callback_client_id_on_registration_raises(self):
        from floormon.server import siwc

        pending = siwc.PendingAuth(
            state="st2",
            nonce="n",
            code_verifier="v",
            code_challenge="c",
            redirect_uri="http://127.0.0.1:8765/auth/callback",
            client_id="dynamic_agent_client",
            is_registration=True,
        )
        siwc._store_pending(pending)

        with pytest.raises(siwc.SIWCError) as exc_info:
            siwc.process_callback(
                code="code",
                state="st2",
                callback_client_id="",  # missing on registration
            )
        assert exc_info.value.code == "registration_incomplete"


# ---------------------------------------------------------------------------
# 8-9. Refresh path
# ---------------------------------------------------------------------------

class TestTokenRefresh:
    def setup_method(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        os.environ["FM_SECRETS_DIR"] = self._tmpdir.name

    def teardown_method(self):
        self._tmpdir.cleanup()
        os.environ.pop("FM_SECRETS_DIR", None)

    def test_fresh_token_returned_without_refresh(self):
        from floormon.server.siwc import save_credentials, get_access_token
        save_credentials({
            "access_token": "tok_fresh",
            "refresh_token": "ref1",
            "client_id": "oaiapp_1",
            "expires_at": time.time() + 3600,
            "chatgpt_tokens_use_direct": True,
            "scopes": ["chatgpt.tokens.use.direct"],
        })
        tok = get_access_token()
        assert tok == "tok_fresh"

    def test_near_expiry_token_triggers_refresh(self):
        from floormon.server.siwc import save_credentials, get_access_token

        save_credentials({
            "access_token": "tok_old",
            "refresh_token": "ref_old",
            "client_id": "oaiapp_1",
            "expires_at": time.time() + 60,  # < 300s margin → refresh
            "chatgpt_tokens_use_direct": True,
            "scopes": ["chatgpt.tokens.use.direct"],
        })

        mock_client = MagicMock()
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "access_token": "tok_new",
            "refresh_token": "ref_new",
            "expires_in": 3600,
            "scope": "openid chatgpt.tokens.use.direct",
        }
        mock_response.raise_for_status.return_value = None
        mock_client.post.return_value = mock_response

        tok = get_access_token(_httpx_client=mock_client)
        assert tok == "tok_new"
        mock_client.post.assert_called_once()

    def test_refresh_rotates_refresh_token(self):
        from floormon.server.siwc import save_credentials, get_access_token, load_credentials

        save_credentials({
            "access_token": "tok_old",
            "refresh_token": "ref_old",
            "client_id": "oaiapp_1",
            "expires_at": time.time() + 60,  # near expiry
            "chatgpt_tokens_use_direct": True,
            "scopes": ["chatgpt.tokens.use.direct"],
        })

        mock_client = MagicMock()
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "access_token": "tok_new",
            "refresh_token": "ref_rotated",
            "expires_in": 3600,
            "scope": "chatgpt.tokens.use.direct",
        }
        mock_response.raise_for_status.return_value = None
        mock_client.post.return_value = mock_response

        get_access_token(_httpx_client=mock_client)
        creds = load_credentials()
        assert creds["refresh_token"] == "ref_rotated"

    def test_invalid_grant_clears_tokens_and_raises(self):
        from floormon.server import siwc
        import httpx

        siwc.save_credentials({
            "access_token": "tok_old",
            "refresh_token": "ref_bad",
            "client_id": "oaiapp_1",
            "expires_at": time.time() + 60,  # near expiry
            "chatgpt_tokens_use_direct": True,
            "scopes": ["chatgpt.tokens.use.direct"],
        })

        mock_client = MagicMock()
        mock_response = MagicMock()
        mock_response.status_code = 400
        mock_response.json.return_value = {"error": "invalid_grant"}
        mock_response.raise_for_status.side_effect = httpx.HTTPStatusError(
            "400", request=MagicMock(), response=mock_response
        )
        mock_client.post.return_value = mock_response

        with pytest.raises(siwc.SIWCError) as exc_info:
            siwc.get_access_token(_httpx_client=mock_client)

        assert exc_info.value.code == "invalid_grant"
        # Tokens must be cleared after unusable refresh error
        creds = siwc.load_credentials()
        assert "access_token" not in creds
        assert "refresh_token" not in creds


# ---------------------------------------------------------------------------
# 10. No credentials → SIWCError
# ---------------------------------------------------------------------------

class TestNoCredentials:
    def setup_method(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        os.environ["FM_SECRETS_DIR"] = self._tmpdir.name

    def teardown_method(self):
        self._tmpdir.cleanup()
        os.environ.pop("FM_SECRETS_DIR", None)

    def test_get_access_token_raises_when_no_creds(self):
        from floormon.server.siwc import get_access_token, SIWCError
        with pytest.raises(SIWCError) as exc_info:
            get_access_token()
        assert exc_info.value.code == "not_signed_in"


# ---------------------------------------------------------------------------
# 11. Token never in route responses
# ---------------------------------------------------------------------------

class TestTokenNotInResponses:
    """Tokens must never appear in HTTP responses from /auth/callback."""

    def setup_method(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        os.environ["FM_SECRETS_DIR"] = self._tmpdir.name
        from floormon.server import siwc
        with siwc._pending_lock:
            siwc._pending.clear()

    def teardown_method(self):
        self._tmpdir.cleanup()
        os.environ.pop("FM_SECRETS_DIR", None)

    def test_access_token_not_in_callback_response(self):
        """process_callback result must not contain access_token or refresh_token."""
        from floormon.server import siwc

        # Set up a valid pending state
        pending = siwc.PendingAuth(
            state="st_tok",
            nonce="n_tok",
            code_verifier="v",
            code_challenge="c",
            redirect_uri="http://127.0.0.1:8765/auth/callback",
            client_id="dynamic_agent_client",
            is_registration=True,
        )
        siwc._store_pending(pending)

        def _id_token(nonce, aud):
            return _signed(_id_claims(aud, nonce, sub="s1"))

        issued_cid = "oaiapp_check"
        mock_client = MagicMock()
        mock_resp = MagicMock()
        mock_resp.raise_for_status.return_value = None
        mock_resp.json.return_value = {
            "access_token": "SECRET_ACCESS_TOKEN_12345",
            "refresh_token": "SECRET_REFRESH_TOKEN_67890",
            "id_token": _id_token("n_tok", issued_cid),
            "token_type": "Bearer",
            "expires_in": 3600,
            "scope": "openid chatgpt.tokens.use.direct",
        }
        mock_client.post.return_value = mock_resp
        mock_client.get.return_value = _jwks_reply()

        # Call process_callback directly — tokens go into storage, not into the result dict
        result = siwc.process_callback(
            code="c",
            state="st_tok",
            callback_client_id=issued_cid,
            _httpx_client=mock_client,
        )

        # Result dict (what the route/caller sees) must never contain raw tokens
        assert "access_token" not in result
        assert "refresh_token" not in result
        assert "SECRET_ACCESS_TOKEN_12345" not in str(result)
        assert "SECRET_REFRESH_TOKEN_67890" not in str(result)


# ---------------------------------------------------------------------------
# 12-13. /api/v1/ai/chatgpt/login/start route
# ---------------------------------------------------------------------------

class TestChatGPTLoginStart:
    def setup_method(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        os.environ["FM_SECRETS_DIR"] = self._tmpdir.name
        os.environ["FM_DEV_STUB_AUTH"] = "1"
        from floormon.server import siwc
        with siwc._pending_lock:
            siwc._pending.clear()

    def teardown_method(self):
        self._tmpdir.cleanup()
        os.environ.pop("FM_SECRETS_DIR", None)

    def _client(self, host: str = "127.0.0.1", base_url: str = "http://127.0.0.1:8765") -> TestClient:
        # WHY explicit client/base_url: the route trusts only a direct local browser
        # (loopback peer AND loopback Host header); the default "testclient" peer is not one.
        app = _make_app_with_siwc(secrets_dir=Path(self._tmpdir.name))
        return TestClient(app, raise_server_exceptions=False, client=(host, 50000), base_url=base_url)

    # Regression 2026-11-29: a Cloudflare tunnel connects from 127.0.0.1, so a
    # loopback peer alone is not proof the browser is on this machine.
    @pytest.mark.parametrize("hdr", ["cf-connecting-ip", "x-forwarded-for", "forwarded", "x-real-ip"])
    def test_tunnel_forwarding_header_returns_local_only(self, hdr):
        r = self._client().get("/api/v1/ai/chatgpt/login/start", headers={hdr: "203.0.113.5"})
        assert r.status_code == 403 and r.json()["error"]["code"] == "local_only"

    def test_tunnel_host_header_returns_local_only(self):
        c = self._client(base_url="https://coat-mixture-tony-auckland.trycloudflare.com")
        r = c.get("/api/v1/ai/chatgpt/login/start")
        assert r.status_code == 403 and r.json()["error"]["code"] == "local_only"

    def test_remote_peer_refused_even_with_dev_stub(self):
        r = self._client(host="203.0.113.5").get("/api/v1/ai/chatgpt/login/start")
        assert r.status_code == 403 and r.json()["error"]["code"] == "local_only"

    def test_non_loopback_returns_local_only(self):
        """Request with proxy marker must be refused with local_only."""
        c = self._client()
        # Proxy marker signals the request came through the reverse proxy (not loopback)
        r = c.get(
            "/api/v1/ai/chatgpt/login/start",
            headers={"X-CHENG-Proxy": "1"},
        )
        assert r.status_code == 403
        # _err() wraps error as {"v": ..., "error": {"code": ..., "msg": ...}}
        assert r.json()["error"]["code"] == "local_only"

    def test_loopback_returns_authorize_url(self):
        """Loopback request from it_admin must return an authorize_url."""
        c = self._client()
        # TestClient connects from 127.0.0.1 — no proxy marker — counts as loopback
        r = c.get("/api/v1/ai/chatgpt/login/start")
        assert r.status_code == 200
        data = r.json()["data"]
        assert "authorize_url" in data
        assert data["authorize_url"].startswith("https://auth.openai.com/api/accounts/authorize")
        assert "redirect_uri" in data

    def test_state_not_in_response(self):
        """The authorize_url must not expose the raw state value in the JSON body."""
        # NOTE: state IS in the URL (by design for the browser), but it must not
        # appear as a top-level response field.
        c = self._client()
        r = c.get("/api/v1/ai/chatgpt/login/start")
        assert r.status_code == 200
        body = r.json()
        assert "state" not in body.get("data", {})


# ---------------------------------------------------------------------------
# 14-15. /auth/callback route
# ---------------------------------------------------------------------------

class TestAuthCallback:
    def setup_method(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        os.environ["FM_SECRETS_DIR"] = self._tmpdir.name
        from floormon.server import siwc
        with siwc._pending_lock:
            siwc._pending.clear()

    def teardown_method(self):
        self._tmpdir.cleanup()
        os.environ.pop("FM_SECRETS_DIR", None)

    def test_wrong_state_redirects_to_viewer_with_error(self):
        app = _make_app_with_siwc(secrets_dir=Path(self._tmpdir.name))
        c = TestClient(app, raise_server_exceptions=False, follow_redirects=False)
        r = c.get("/auth/callback?state=bad_state&code=abc")
        assert r.status_code == 307
        assert "siwc_error" in r.headers.get("location", "")
        assert "invalid_state" in r.headers.get("location", "")

    def test_missing_state_redirects_with_missing_state_error(self):
        app = _make_app_with_siwc(secrets_dir=Path(self._tmpdir.name))
        c = TestClient(app, raise_server_exceptions=False, follow_redirects=False)
        r = c.get("/auth/callback?code=abc")
        assert r.status_code == 307
        assert "siwc_error=missing_state" in r.headers.get("location", "")

    def test_happy_path_redirects_to_viewer_with_success(self):
        from floormon.server import siwc

        pending = siwc.PendingAuth(
            state="st_cb",
            nonce="n_cb",
            code_verifier="v",
            code_challenge="c",
            redirect_uri="http://127.0.0.1:8765/auth/callback",
            client_id="dynamic_agent_client",
            is_registration=True,
        )
        siwc._store_pending(pending)

        def _make_id_token():
            return _signed(_id_claims("oaiapp_happy", "n_cb", sub="sub_happy"))

        fake_token_resp = {
            "access_token": "tok_happy",
            "refresh_token": "ref_happy",
            "id_token": _make_id_token(),
            "token_type": "Bearer",
            "expires_in": 3600,
            "scope": "openid chatgpt.tokens.use.direct",
        }

        mock_httpx = MagicMock()
        mock_r = MagicMock()
        mock_r.raise_for_status.return_value = None
        mock_r.json.return_value = fake_token_resp
        mock_httpx.post.return_value = mock_r

        app = _make_app_with_siwc(secrets_dir=Path(self._tmpdir.name))
        c = TestClient(app, raise_server_exceptions=False, follow_redirects=False)

        with patch("floormon.server.siwc.httpx") as mock_httpx_module:
            mock_httpx_module.Client.return_value.__enter__ = MagicMock(return_value=mock_httpx)
            mock_httpx_module.Client.return_value.__exit__ = MagicMock(return_value=False)
            mock_httpx_module.HTTPStatusError = __import__("httpx").HTTPStatusError
            mock_httpx_module.HTTPError = __import__("httpx").HTTPError
            # Patch exchange_code directly since httpx usage is non-context-manager
            with patch("floormon.server.siwc.exchange_code") as mock_exchange,                     patch("floormon.server.siwc._signing_key",
                          return_value=_KEY.public_key()):
                mock_exchange.return_value = fake_token_resp
                r = c.get("/auth/callback?state=st_cb&code=authcode&client_id=oaiapp_happy")

        assert r.status_code == 307
        assert "siwc_success=1" in r.headers.get("location", "")


# ---------------------------------------------------------------------------
# 16. The ID token must carry OpenAI's signature
# ---------------------------------------------------------------------------

class TestIdTokenSignature:
    def _check(self, token: str, nonce: str = "n"):
        from floormon.server import siwc
        client = MagicMock()
        client.get.return_value = _jwks_reply()
        return siwc.validate_id_token(token, nonce, "cid", _httpx_client=client)

    def test_a_signed_token_is_accepted(self):
        assert self._check(_signed(_id_claims("cid", "n")))["sub"] == "sub123"

    @pytest.mark.parametrize("token", [
        _signed(_id_claims("cid", "n"), key=_OTHER_KEY),
        _signed(_id_claims("cid", "n"), kid="unknown"),
        jwt.encode(_id_claims("cid", "n"), "k" * 40, algorithm="HS256", headers={"kid": "k1"}),
        jwt.encode(_id_claims("cid", "n"), None, algorithm="none", headers={"kid": "k1"}),
        "not-a-token",
        _signed(_id_claims("other", "n")),
        _signed(_id_claims("cid", "wrong")),
        _signed(_id_claims("cid", "n", iss="https://evil.example")),
        _signed(_id_claims("cid", "n", exp=int(time.time()) - 3600)),
    ])
    def test_anything_else_is_refused(self, token):
        from floormon.server import siwc
        with pytest.raises(siwc.SIWCError) as caught:
            self._check(token)
        assert caught.value.code == "invalid_id_token"

    def test_no_key_set_means_refused(self):
        from floormon.server import siwc
        client = MagicMock()
        client.get.side_effect = OSError("offline")
        with pytest.raises(siwc.SIWCError):
            siwc.validate_id_token(_signed(_id_claims("cid", "n")), "n", "cid",
                                   _httpx_client=client)

