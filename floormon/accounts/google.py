"""Sign in with Google (OpenID Connect, authorization code + PKCE).

Google only says who the person is; what they may do comes from fm_user, which
an administrator fills in first (invite only).  The OAuth client is created by
the owner in Google Cloud and saved as the JSON file Google offers for download
(data/auth/google_client.json or FM_GOOGLE_CLIENT_FILE); see docs/ACCOUNTS.md.
The client secret and tokens are never logged or returned.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlencode

import httpx
import jwt

log = logging.getLogger(__name__)

AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
KEYS_URL = "https://www.googleapis.com/oauth2/v3/certs"
ISSUERS = ("https://accounts.google.com", "accounts.google.com")
SCOPES = "openid email profile"

TIMEOUT_SEC = 10.0
KEYS_TTL_SEC = 3600.0
KEYS_RETRY_SEC = 60.0           # an unknown key id fetches again at most this often
PENDING_SEC = 600.0
PENDING_MAX = 100
LEEWAY_SEC = 60


class GoogleError(Exception):
    """*code* is safe to show; details go to the log only."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Client:
    client_id: str
    client_secret: str

    def __repr__(self) -> str:
        return "Client(...)"


def config_path() -> Path:
    custom = os.getenv("FM_GOOGLE_CLIENT_FILE", "")
    if custom:
        return Path(custom)
    return Path(__file__).resolve().parents[2] / "data" / "auth" / "google_client.json"


def load_client(path: Path) -> Client | None:
    """None when there is no usable file (the reason is logged, without values)."""
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        log.warning("google: cannot read the client file: %s", type(exc).__name__)
        return None
    section = raw.get("web") or raw.get("installed") if isinstance(raw, dict) else None
    if isinstance(section, dict):
        client_id, secret = section.get("client_id"), section.get("client_secret")
        if (isinstance(client_id, str) and client_id.endswith(".apps.googleusercontent.com")
                and isinstance(secret, str) and secret):
            return Client(client_id, secret)
    log.warning("google: the client file lacks web/installed client_id and client_secret")
    return None


def save_client(path: Path, client_id: str, client_secret: str) -> None:
    """Write the client file.  ValueError (naming the field only) if a value is unusable."""
    client_id, client_secret = client_id.strip(), client_secret.strip()
    if not (client_id.endswith(".apps.googleusercontent.com") and client_id.isascii()
            and client_id.isprintable() and " " not in client_id):
        raise ValueError("client_id")
    if not (8 <= len(client_secret) <= 512 and client_secret.isascii()
            and client_secret.isprintable() and " " not in client_secret):
        raise ValueError("client_secret")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    staging = path.with_name(path.name + ".new")
    staging.write_text(json.dumps(
        {"web": {"client_id": client_id, "client_secret": client_secret}}), encoding="utf-8")
    os.replace(staging, path)


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


class GoogleLogin:
    def __init__(
        self,
        path: Path,
        *,
        http: Callable[[], Any] = lambda: httpx.Client(timeout=TIMEOUT_SEC),
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.path = Path(path)
        self._http = http
        self._clock = clock
        self._lock = threading.Lock()
        self._pending: dict[str, dict] = {}
        self._keys: dict[str, Any] = {}
        self._keys_at = float("-inf")

    def available(self) -> bool:
        return load_client(self.path) is not None

    # ── step 1: send the browser to Google ──────────────────────────────────

    def begin(self, redirect_uri: str) -> tuple[str, str]:
        """(state, Google URL).  The state must come back in this browser's cookie."""
        client = load_client(self.path)
        if client is None:
            raise GoogleError("google_off")
        state, nonce, verifier = (secrets.token_urlsafe(32) for _ in range(3))
        now = self._clock()
        with self._lock:
            for key in [k for k, p in self._pending.items() if p["expires"] <= now]:
                del self._pending[key]
            while len(self._pending) >= PENDING_MAX:
                del self._pending[next(iter(self._pending))]
            self._pending[state] = {"nonce": nonce, "verifier": verifier,
                                    "redirect_uri": redirect_uri, "expires": now + PENDING_SEC}
        query = urlencode({
            "client_id": client.client_id, "redirect_uri": redirect_uri, "response_type": "code",
            "scope": SCOPES, "state": state, "nonce": nonce, "prompt": "select_account",
            "code_challenge": _b64(hashlib.sha256(verifier.encode()).digest()),
            "code_challenge_method": "S256"})
        return state, f"{AUTHORIZE_URL}?{query}"

    # ── step 2: Google sent the browser back ────────────────────────────────

    def finish(self, state: str, cookie_state: str, code: str) -> dict:
        """The verified claims of the ID token.  GoogleError otherwise."""
        if not state or not cookie_state or not hmac.compare_digest(
                state.encode(), cookie_state.encode()):
            raise GoogleError("google_expired")
        with self._lock:
            pending = self._pending.pop(state, None)        # usable once
        if pending is None or pending["expires"] <= self._clock():
            raise GoogleError("google_expired")
        client = load_client(self.path)
        if client is None:
            raise GoogleError("google_off")
        if not code:
            raise GoogleError("google_failed")
        try:
            with self._http() as http:
                reply = http.post(TOKEN_URL, data={
                    "grant_type": "authorization_code", "code": code,
                    "client_id": client.client_id, "client_secret": client.client_secret,
                    "redirect_uri": pending["redirect_uri"], "code_verifier": pending["verifier"]})
        except Exception as exc:  # noqa: BLE001 - network, TLS, proxy
            log.warning("google: cannot reach the token endpoint: %s", type(exc).__name__)
            raise GoogleError("google_unreachable") from None
        try:
            body = reply.json()
            token = body["id_token"] if reply.status_code == 200 else None
        except (ValueError, KeyError, TypeError):
            body, token = {}, None
        if not isinstance(token, str):
            error = body.get("error") if isinstance(body, dict) else None
            log.warning("google: code refused: HTTP %s %s", reply.status_code, str(error)[:60])
            raise GoogleError("google_failed")
        return self.verify(token, client.client_id, pending["nonce"])

    # ── the ID token ────────────────────────────────────────────────────────

    def _key(self, key_id: str) -> Any:
        now = self._clock()
        with self._lock:
            known = self._keys.get(key_id)
            age = now - self._keys_at
        if known is not None and age < KEYS_TTL_SEC:
            return known
        if known is None and age < KEYS_RETRY_SEC:
            raise GoogleError("google_failed")
        try:
            with self._http() as http:
                reply = http.get(KEYS_URL)
            reply.raise_for_status()
            keys = {k["kid"]: jwt.PyJWK(k, algorithm="RS256").key
                    for k in reply.json()["keys"] if k.get("kty") == "RSA"}
        except Exception as exc:  # noqa: BLE001
            log.warning("google: cannot fetch the signing keys: %s", type(exc).__name__)
            raise GoogleError("google_unreachable") from None
        with self._lock:
            self._keys, self._keys_at = keys, now
        if key_id not in keys:
            raise GoogleError("google_failed")
        return keys[key_id]

    def verify(self, token: str, client_id: str, nonce: str) -> dict:
        """Signature (RS256, Google's keys), issuer, audience, times and nonce."""
        try:
            key = self._key(str(jwt.get_unverified_header(token).get("kid", "")))
            claims = jwt.decode(
                token, key, algorithms=["RS256"], audience=client_id, leeway=LEEWAY_SEC,
                options={"require": ["exp", "iat", "aud", "iss", "sub"]})
        except GoogleError:
            raise
        except Exception as exc:  # noqa: BLE001 - any bad token
            log.warning("google: ID token refused: %s", type(exc).__name__)
            raise GoogleError("google_failed") from None
        problem = ""
        if claims.get("iss") not in ISSUERS:
            problem = "issuer"
        elif claims.get("azp", client_id) != client_id:
            problem = "authorized party"
        elif claims.get("aud") != client_id:             # a list of audiences is not expected
            problem = "audience"
        elif not hmac.compare_digest(str(claims.get("nonce", "")).encode(), nonce.encode()):
            problem = "nonce"
        elif not (isinstance(claims.get("sub"), str) and 0 < len(claims["sub"]) <= 255):
            problem = "subject"
        if problem:
            log.warning("google: ID token refused: wrong %s", problem)
            raise GoogleError("google_failed")
        return claims
