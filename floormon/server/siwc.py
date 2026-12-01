"""floormon/server/siwc.py — Sign in with ChatGPT (SIWC) OAuth flow.

Implements the authorization-code + PKCE flow documented at:
  https://developers.openai.com/siwc/token-sharing-open-source/sign-in

Key properties:
- Public client (no client secret).
- First-time registration uses client_id=dynamic_agent_client; the issued
  client ID (oaiapp_...) is persisted and reused on subsequent sign-ins.
- Redirect URI: http://127.0.0.1:<port>/auth/callback (never localhost).
- Scopes: openid profile email offline_access resource.invoke chatgpt.tokens.use.direct
- Resource: https://api.openai.com/v1
- PKCE: S256 (fresh verifier per attempt).
- Credentials stored atomically to secrets dir, never logged or returned.

UNVERIFIED items (marked inline; verify once a real SIWC flow is tested):
- Exact token response field names (access_token, refresh_token, expires_in).
- Whether `resource` is accepted in the token exchange POST body.
- Refresh token rotation: exact endpoint params (grant_type=refresh_token assumed).
- id_token signature verification via JWKS (marked as TODO below).
- Whether `client_id` is always present in the callback query params.
- Exact `expires_in` unit (assumed seconds from docs example).
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import platform
import secrets
import threading
import time
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any

import httpx
import jwt
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# SIWC constants (from docs)
# ---------------------------------------------------------------------------

_AUTHORIZATION_ENDPOINT = "https://auth.openai.com/api/accounts/authorize"
_TOKEN_ENDPOINT = "https://auth.openai.com/api/accounts/oauth/token"
_ISSUER = "https://auth.openai.com"
_JWKS_URI = "https://auth.openai.com/.well-known/jwks.json"
# UNVERIFIED: exact set of supported scopes beyond what docs show
_SCOPES = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"
_RESOURCE = "https://api.openai.com/v1"
_REGISTRATION_CLIENT_ID = "dynamic_agent_client"
# App name shown to users in account selector — keep consistent across installs
_AGENT_NAME_HINT = "CHENG Floor Monitor"
# Provider id used throughout the system
PROVIDER_ID = "chatgpt_siwc"


# ---------------------------------------------------------------------------
# Secrets storage
# ---------------------------------------------------------------------------

def _secrets_dir() -> Path:
    """Return the secrets directory (same as ai_config._secrets_dir)."""
    env = os.getenv("FM_SECRETS_DIR")
    if env:
        return Path(env)
    if platform.system() == "Windows":
        local_app = os.getenv("LOCALAPPDATA", os.path.expanduser("~"))
        return Path(local_app) / "vissanic" / "secrets"
    return Path.home() / ".config" / "vissanic" / "secrets"


def _creds_path() -> Path:
    return _secrets_dir() / "chatgpt_siwc.json"


def _registration_path() -> Path:
    return _secrets_dir() / "chatgpt_siwc_registration.json"


def _atomic_write(path: Path, data: dict) -> None:
    """Write JSON atomically with owner-only permissions. Never logs the data."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    try:
        tmp.write_text(json.dumps(data))
        if platform.system() != "Windows":
            tmp.chmod(0o600)
        tmp.replace(path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _load_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text())
    except Exception:
        return {}


def load_credentials() -> dict[str, Any]:
    """Load stored SIWC credentials. Returns {} if none stored."""
    return _load_json(_creds_path())


def delete_credentials() -> None:
    """Sign out: forget the stored tokens (the app registration is kept)."""
    _creds_path().unlink(missing_ok=True)


def save_credentials(creds: dict[str, Any]) -> None:
    """Persist credentials atomically. Never logs any credential value."""
    _atomic_write(_creds_path(), creds)
    log.info("siwc: credentials saved (sub=%s)", creds.get("subject", "?"))


def load_registration() -> dict[str, Any]:
    """Load persisted registration (issued client_id, host_id)."""
    return _load_json(_registration_path())


def save_registration(reg: dict[str, Any]) -> None:
    """Persist registration data atomically."""
    _atomic_write(_registration_path(), reg)
    log.info("siwc: registration saved (client_id hint=%s)", reg.get("client_id", "?")[-4:])


# ---------------------------------------------------------------------------
# PKCE + state/nonce helpers
# ---------------------------------------------------------------------------

def _b64url(data: bytes) -> str:
    """Base64url-encode without padding."""
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def generate_pkce() -> tuple[str, str]:
    """Return (code_verifier, code_challenge). Challenge = base64url(SHA-256(verifier))."""
    verifier = _b64url(secrets.token_bytes(32))
    challenge = _b64url(hashlib.sha256(verifier.encode()).digest())
    return verifier, challenge


def generate_state() -> str:
    return _b64url(secrets.token_bytes(24))


def generate_nonce() -> str:
    return _b64url(secrets.token_bytes(24))


def generate_host_id() -> str:
    """Generate a stable host identifier (urn:uuid format)."""
    import uuid
    return f"urn:uuid:{uuid.uuid4()}"


# ---------------------------------------------------------------------------
# In-memory pending request store (state → PendingAuth)
# Protected by a lock; entries expire after 10 minutes.
# ---------------------------------------------------------------------------

_PENDING_TTL = 600  # seconds


@dataclass
class PendingAuth:
    state: str
    nonce: str
    code_verifier: str
    code_challenge: str
    redirect_uri: str
    client_id: str           # dynamic_agent_client or issued id
    is_registration: bool    # True if first-time (using dynamic_agent_client)
    created_at: float = field(default_factory=time.monotonic)


_pending_lock = threading.Lock()
_pending: dict[str, PendingAuth] = {}


def _store_pending(p: PendingAuth) -> None:
    with _pending_lock:
        _prune_expired()
        _pending[p.state] = p


def _pop_pending(state: str) -> PendingAuth | None:
    """Remove and return the pending auth for state; return None if absent or expired."""
    with _pending_lock:
        p = _pending.pop(state, None)
        if p is None:
            return None
        # Reject expired entries — pop already removed it
        if time.monotonic() - p.created_at > _PENDING_TTL:
            return None
        return p


def _prune_expired() -> None:
    now = time.monotonic()
    stale = [s for s, p in _pending.items() if now - p.created_at > _PENDING_TTL]
    for s in stale:
        del _pending[s]


# ---------------------------------------------------------------------------
# Authorization URL builder
# ---------------------------------------------------------------------------

def build_authorize_url(redirect_uri: str) -> tuple[str, PendingAuth]:
    """Build the authorization URL and a PendingAuth record.

    Uses the persisted issued client_id if available; otherwise registers.
    Returns (authorize_url, pending) — never logs state/nonce/verifier.
    """
    reg = load_registration()
    issued_client_id = reg.get("client_id", "")
    host_id = reg.get("host_id", "")

    # Ensure stable host_id exists (created once per installation)
    if not host_id:
        host_id = generate_host_id()
        reg["host_id"] = host_id
        save_registration(reg)

    is_registration = not bool(issued_client_id)
    client_id_for_auth = issued_client_id if issued_client_id else _REGISTRATION_CLIENT_ID

    state = generate_state()
    nonce = generate_nonce()
    code_verifier, code_challenge = generate_pkce()

    pending = PendingAuth(
        state=state,
        nonce=nonce,
        code_verifier=code_verifier,
        code_challenge=code_challenge,
        redirect_uri=redirect_uri,
        client_id=client_id_for_auth,
        is_registration=is_registration,
    )
    _store_pending(pending)

    params: dict[str, str] = {
        "client_id": client_id_for_auth,
        "ext_agent_host_id": host_id,
        "response_type": "code",
        "redirect_uri": redirect_uri,
        "scope": _SCOPES,
        "resource": _RESOURCE,
        "state": state,
        "nonce": nonce,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    }
    # Send agent_name_hint only on first registration (not on reauthorization)
    if is_registration:
        params["agent_name_hint"] = _AGENT_NAME_HINT

    # Include id_token_hint on reauthorization to skip the account selector
    creds = load_credentials()
    if not is_registration and creds.get("id_token"):
        params["id_token_hint"] = creds["id_token"]

    query = "&".join(f"{k}={_url_encode(v)}" for k, v in params.items())
    url = f"{_AUTHORIZATION_ENDPOINT}?{query}"
    return url, pending


def _url_encode(s: str) -> str:
    from urllib.parse import quote
    return quote(s, safe="")


# ---------------------------------------------------------------------------
# Token exchange
# ---------------------------------------------------------------------------

def exchange_code(
    *,
    code: str,
    client_id: str,
    code_verifier: str,
    redirect_uri: str,
    _httpx_client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Exchange authorization code for tokens. Never logs tokens.

    UNVERIFIED: exact response field names and whether `resource` is accepted.
    """
    client = _httpx_client or httpx.Client(timeout=30.0)
    payload = {
        "grant_type": "authorization_code",
        "client_id": client_id,
        "code": code,
        "code_verifier": code_verifier,
        "redirect_uri": redirect_uri,
        "resource": _RESOURCE,  # UNVERIFIED: may not be needed
    }
    try:
        r = client.post(_TOKEN_ENDPOINT, data=payload)
        r.raise_for_status()
        return r.json()
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        try:
            body = exc.response.json()
        except Exception:
            body = {}
        raise SIWCError(
            code=body.get("error", f"http_{status}"),
            detail=body.get("error_description", str(exc)),
        ) from exc
    except httpx.HTTPError as exc:
        raise SIWCError(code="network_error", detail=str(exc)) from exc


def refresh_tokens(
    refresh_token: str,
    client_id: str,
    *,
    _httpx_client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Refresh the access token. Rotates refresh_token; never logs tokens.

    UNVERIFIED: exact refresh endpoint parameters and whether `resource` is needed.
    """
    client = _httpx_client or httpx.Client(timeout=30.0)
    payload = {
        "grant_type": "refresh_token",
        "client_id": client_id,
        "refresh_token": refresh_token,
        "resource": _RESOURCE,  # UNVERIFIED
    }
    try:
        r = client.post(_TOKEN_ENDPOINT, data=payload)
        r.raise_for_status()
        return r.json()
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        try:
            body = exc.response.json()
        except Exception:
            body = {}
        err_code = body.get("error", f"http_{status}")
        raise SIWCError(code=err_code, detail=body.get("error_description", str(exc))) from exc
    except httpx.HTTPError as exc:
        raise SIWCError(code="network_error", detail=str(exc)) from exc


# Error codes that mean the refresh token is unusable (clear + re-auth required)
UNUSABLE_REFRESH_CODES = frozenset({
    "invalid_grant",
    "invalid_refresh_token",
    "token_expired",
    "refresh_token_expired",
    "refresh_token_invalidated",
    "refresh_token_reused",
})


def is_unusable_refresh_error(code: str) -> bool:
    return code in UNUSABLE_REFRESH_CODES


# ---------------------------------------------------------------------------
# ID token validation (partial — UNVERIFIED signature check)
# ---------------------------------------------------------------------------

def _signing_key(key_id: str, client: Any) -> Any:
    """OpenAI's public key with this id, from the published key set."""
    own = client is None
    client = client or httpx.Client(timeout=10.0)
    try:
        reply = client.get(_JWKS_URI)
        reply.raise_for_status()
        for entry in reply.json()["keys"]:
            if entry.get("kid") == key_id and entry.get("kty") == "RSA":
                return jwt.PyJWK(entry, algorithm="RS256").key
    except Exception as exc:  # noqa: BLE001 - network or a malformed key set
        raise SIWCError(code="invalid_id_token",
                        detail=f"cannot get the signing key: {type(exc).__name__}") from None
    finally:
        if own:
            client.close()
    raise SIWCError(code="invalid_id_token", detail="unknown signing key")


def validate_id_token(
    id_token: str, nonce: str, client_id: str, *, _httpx_client: Any = None
) -> dict[str, Any]:
    """The claims of an ID token that OpenAI signed for this sign-in.

    Checks the RS256 signature against OpenAI's published keys, issuer, audience,
    expiry and nonce.
    """
    try:
        key_id = str(jwt.get_unverified_header(id_token).get("kid", ""))
    except Exception:  # noqa: BLE001
        raise SIWCError(code="invalid_id_token", detail="not a JWT") from None
    key = _signing_key(key_id, _httpx_client)
    try:
        payload = jwt.decode(
            id_token, key, algorithms=["RS256"], audience=client_id, issuer=_ISSUER,
            leeway=60, options={"require": ["exp", "iss", "aud", "sub"]})
    except Exception as exc:  # noqa: BLE001 - any bad token
        raise SIWCError(code="invalid_id_token", detail=type(exc).__name__) from None
    if payload.get("nonce") != nonce:
        raise SIWCError(code="invalid_id_token", detail="nonce mismatch")
    return payload


# ---------------------------------------------------------------------------
# Token getter (used by the provider adapter)
# ---------------------------------------------------------------------------

_TOKEN_REFRESH_MARGIN_S = 300  # refresh if less than 5 min remain


def get_access_token(*, _httpx_client: httpx.Client | None = None) -> str:
    """Return a valid access token, refreshing if near expiry.

    Raises SIWCError if no credentials or refresh fails irrecoverably.
    """
    creds = load_credentials()
    if not creds:
        raise SIWCError(code="not_signed_in", detail="No SIWC credentials stored")

    if not creds.get("chatgpt_tokens_use_direct"):
        raise SIWCError(
            code="scope_missing",
            detail="chatgpt.tokens.use.direct scope not granted; re-sign-in with that scope",
        )

    expires_at = creds.get("expires_at", 0.0)
    if time.time() < expires_at - _TOKEN_REFRESH_MARGIN_S:
        return creds["access_token"]  # still fresh

    # Refresh needed
    client_id = creds.get("client_id", "")
    refresh_token = creds.get("refresh_token", "")
    if not refresh_token or not client_id:
        raise SIWCError(code="not_signed_in", detail="No refresh token stored")

    try:
        tok = refresh_tokens(refresh_token, client_id, _httpx_client=_httpx_client)
        _update_credentials_from_token_response(creds, tok)
        save_credentials(creds)
        return creds["access_token"]
    except SIWCError as exc:
        if is_unusable_refresh_error(exc.code):
            # Clear unusable tokens; caller must re-auth
            creds.pop("access_token", None)
            creds.pop("refresh_token", None)
            save_credentials(creds)
        raise


def _update_credentials_from_token_response(creds: dict, tok: dict) -> None:
    """Update credential dict in-place from a token endpoint response.

    UNVERIFIED: exact field names; `access_token`, `refresh_token`, `expires_in` assumed.
    """
    creds["access_token"] = tok.get("access_token", creds.get("access_token", ""))
    # Refresh token rotates on each use
    if tok.get("refresh_token"):
        creds["refresh_token"] = tok["refresh_token"]
    expires_in = tok.get("expires_in", 3600)  # UNVERIFIED: assumed seconds
    creds["expires_at"] = time.time() + expires_in
    # Update granted scopes if returned
    scope_str = tok.get("scope", "")
    if scope_str:
        creds["scopes"] = scope_str.split()
        creds["chatgpt_tokens_use_direct"] = "chatgpt.tokens.use.direct" in creds["scopes"]
    creds["saved_at"] = time.time()


# ---------------------------------------------------------------------------
# Callback processor (called by the FastAPI route)
# ---------------------------------------------------------------------------

def process_callback(
    *,
    code: str,
    state: str,
    callback_client_id: str,  # client_id from callback query params (may be "" on reauth)
    error: str = "",
    _httpx_client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Validate callback, exchange code, store credentials. Returns safe summary dict.

    Never logs tokens, access_token, refresh_token, or code.
    """
    pending = _pop_pending(state)
    if pending is None:
        raise SIWCError(code="invalid_state", detail="State not found or expired")

    if error:
        raise SIWCError(code=error, detail=f"OAuth error from authorization server: {error}")

    # Determine the client_id to use for token exchange:
    # - New registration: callback returns the issued client_id
    # - Reauthorization: callback may omit client_id; use the pending one
    if pending.is_registration:
        if not callback_client_id:
            raise SIWCError(
                code="registration_incomplete",
                detail="No client_id returned in callback (registration incomplete)",
            )
        # Persist the issued client_id for future sign-ins
        reg = load_registration()
        reg["client_id"] = callback_client_id
        save_registration(reg)
        exchange_client_id = callback_client_id
    else:
        # Reauthorization: use pending client_id; validate if callback includes one
        if callback_client_id and callback_client_id != pending.client_id:
            raise SIWCError(
                code="client_id_mismatch",
                detail="Callback returned unexpected client_id",
            )
        exchange_client_id = pending.client_id

    tok = exchange_code(
        code=code,
        client_id=exchange_client_id,
        code_verifier=pending.code_verifier,
        redirect_uri=pending.redirect_uri,
        _httpx_client=_httpx_client,
    )

    # Validate the id_token
    id_token = tok.get("id_token", "")
    if not id_token:
        raise SIWCError(code="invalid_id_token", detail="No id_token in token response")
    claims = validate_id_token(id_token, pending.nonce, exchange_client_id,
                               _httpx_client=_httpx_client)

    # Build credential record — never log any credential values
    scopes = tok.get("scope", "").split()
    has_usage = "chatgpt.tokens.use.direct" in scopes
    creds = {
        "client_id": exchange_client_id,
        "ext_agent_host_id": load_registration().get("host_id", ""),
        "subject": claims.get("sub", ""),
        "email": claims.get("email", ""),
        "issuer": _ISSUER,
        "id_token": id_token,
        "access_token": tok.get("access_token", ""),
        "refresh_token": tok.get("refresh_token", ""),
        "token_type": tok.get("token_type", "Bearer"),
        "scopes": scopes,
        "chatgpt_tokens_use_direct": has_usage,
        "expires_at": time.time() + tok.get("expires_in", 3600),
        "saved_at": time.time(),
    }
    save_credentials(creds)

    return {
        "signed_in": True,
        "has_plan_usage": has_usage,
        "email_domain": claims.get("email", "@").split("@")[-1],  # domain only, not full email
    }


# ---------------------------------------------------------------------------
# Error type
# ---------------------------------------------------------------------------

class SIWCError(Exception):
    def __init__(self, *, code: str, detail: str) -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail


# ---------------------------------------------------------------------------
# FastAPI callback router (GET /auth/callback)
# ---------------------------------------------------------------------------

def create_callback_router() -> APIRouter:
    """Return an APIRouter with the OAuth callback route at root path."""
    router = APIRouter()

    @router.get("/auth/callback")
    async def oauth_callback(request: Request) -> RedirectResponse:
        """OAuth callback: validates state, exchanges code, redirects to viewer.

        This is a GET route (OAuth always uses GET for the callback), so it
        passes through the tunnel gate that blocks write routes.
        """
        params = dict(request.query_params)
        state = params.get("state", "")
        code = params.get("code", "")
        error = params.get("error", "")
        callback_client_id = params.get("client_id", "")  # UNVERIFIED: may be absent

        if not state:
            # Redirect to viewer with error
            return RedirectResponse(url="/viewer/app.html?siwc_error=missing_state")

        try:
            process_callback(
                code=code,
                state=state,
                callback_client_id=callback_client_id,
                error=error,
            )
            return RedirectResponse(url="/viewer/app.html?siwc_success=1")
        except SIWCError as exc:
            # The detail is OpenAI's own description or an error type, never a token
            # or code; printable and short so it cannot forge log lines.
            reason = "".join(c if c.isprintable() else " " for c in str(exc.detail))[:300]
            log.warning("siwc callback error: %s: %s", exc.code, reason)
            from urllib.parse import quote
            return RedirectResponse(
                url=f"/viewer/app.html?siwc_error={quote(exc.code)}"
            )

    return router
