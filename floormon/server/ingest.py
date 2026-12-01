"""floormon/server/ingest.py — /ingest/events endpoint (AF §5.25 ฎ, T-07).

Security model (AUDIT A-8..A-10, FX-77):
  - HMAC-SHA256 + nonce + timestamp per collector to authenticate ingest requests.
  - HMAC is verified FIRST (constant-time compare) before recording nonces or
    spending rate-limit tokens — prevents DoS of nonce store and rate limit.
  - Timestamp (X-Collector-TS) must be within ±TIMESTAMP_WINDOW_S of server time.
    WHY: bounds the replay window even if a nonce is somehow evicted.
  - Nonces stored per time bucket so old buckets expire naturally.  Because we
    reject timestamps outside ±5 min first, an evicted nonce from an old bucket
    cannot be replayed (its timestamp would fail step 2).
  - Allowlist of accepted event kinds (arp_table included per A-88/FX-44).
  - Schema validation: required fields per event kind.
  - Rate limiting: simple in-memory token bucket (per collector key) — charged
    only for requests that pass authentication.
  - Binds localhost only (enforced at the ASGI server / app level).
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import time
from typing import Any

from fastapi import HTTPException, Request

log = logging.getLogger(__name__)

# ── allowed event kinds (allowlist — extend here, never in the handler) ──────
ALLOWED_EVENT_KINDS: frozenset[str] = frozenset({
    "status_changed",
    "device_lost",
    "device_found",
    "arp_table",          # A-88/FX-44: Windows ARP collector (S27, AF §5.32)
    "probe_result",
    "device_state",
})

# Required fields per event kind (minimum schema).
_REQUIRED_FIELDS: dict[str, frozenset[str]] = {
    "status_changed": frozenset({"device_id", "new"}),
    "device_lost":    frozenset({"device_id"}),
    "device_found":   frozenset({"device_id"}),
    "arp_table":      frozenset({"entries"}),
    "probe_result":   frozenset({"device_id", "ok"}),
    "device_state":   frozenset({"device_id", "state"}),
}

# Timestamp freshness window: reject requests whose timestamp differs from
# server clock by more than this many seconds.
_TIMESTAMP_WINDOW_S: int = 300  # 5 minutes

# Nonce bucket granularity: group nonces into 10-minute windows.
# We retain the current and previous bucket, giving up to 20 min of history.
# Since timestamps outside ±5 min are rejected first, a nonce from an expired
# bucket can never be replayed (its ts would be rejected at step 2).
_NONCE_BUCKET_S: int = 600  # 10 minutes

# Rate limit: max requests per second per key (simple token bucket).
_RATE_LIMIT_RPS = 100.0


class _TokenBucket:
    """Simple token-bucket rate limiter for one collector key."""

    def __init__(self, rate: float) -> None:
        self._rate = rate
        self._tokens = rate
        self._last = time.monotonic()

    def consume(self) -> bool:
        now = time.monotonic()
        self._tokens = min(self._rate, self._tokens + (now - self._last) * self._rate)
        self._last = now
        if self._tokens >= 1:
            self._tokens -= 1
            return True
        return False


class IngestGate:
    """Validates and authenticates ingest requests.

    Usage:
        gate = IngestGate({"collector-key-id": b"<32-byte-secret>"})
        gate.validate(body_dict, key_id, nonce, ts, signature, raw_body)

    The HMAC covers (nonce + "." + ts + "." + raw_body).  Collectors must
    send X-Collector-TS (Unix epoch seconds as a decimal string).
    """

    def __init__(self, keys: dict[str, bytes]) -> None:
        # keys: {key_id: secret_bytes}
        self._keys = keys
        # {(key_id, bucket_index): set[nonce]}  — bucket_index = ts // _NONCE_BUCKET_S
        self._nonces: dict[tuple[str, int], set[str]] = {}
        self._buckets: dict[str, _TokenBucket] = {}

    def validate(
        self,
        body: dict[str, Any],
        key_id: str,
        nonce: str,
        ts: str,
        signature: str,
        raw_body: bytes,
    ) -> None:
        """Raise HTTPException on any validation failure.

        Order: key → HMAC → timestamp window → nonce → rate limit → kind → schema.
        WHY this order: HMAC first so bad-signature requests never touch the nonce
        store or rate-limit bucket.  A flood of forged requests cannot evict valid
        nonces or exhaust the token bucket for the real collector.
        """
        # 1. Key must exist.
        secret = self._keys.get(key_id)
        if secret is None:
            raise HTTPException(status_code=401, detail="unknown collector key")

        # 2. HMAC-SHA256 over (nonce + "." + ts + "." + raw_body) — constant-time.
        # WHY ts in signed message: binds the signature to a time window; captured
        # requests cannot be replayed once their timestamp is outside the window.
        mac = hmac.new(secret, (nonce + "." + ts + ".").encode() + raw_body, hashlib.sha256)
        expected = mac.hexdigest()
        if not hmac.compare_digest(expected, signature):
            raise HTTPException(status_code=401, detail="invalid signature")

        # 3. Timestamp within ±window (parse after HMAC so only authentic ts is checked).
        try:
            ts_int = int(ts)
        except (ValueError, TypeError):
            raise HTTPException(status_code=401, detail="invalid timestamp")
        now = time.time()
        if abs(now - ts_int) > _TIMESTAMP_WINDOW_S:
            raise HTTPException(status_code=401, detail="timestamp out of window")

        # 4. Nonce deduplication — only reached by authentic, in-window requests.
        # Prune buckets older than one full period behind the current bucket.
        current_bucket = int(now) // _NONCE_BUCKET_S
        expired_keys = [k for k in self._nonces if k[1] < current_bucket - 1]
        for k in expired_keys:
            del self._nonces[k]

        nonce_slot = (key_id, ts_int // _NONCE_BUCKET_S)
        seen = self._nonces.setdefault(nonce_slot, set())
        if nonce in seen:
            raise HTTPException(status_code=401, detail="replay: nonce already seen")
        seen.add(nonce)

        # 5. Rate limit — charged only for authenticated requests.
        rate_bucket = self._buckets.setdefault(key_id, _TokenBucket(_RATE_LIMIT_RPS))
        if not rate_bucket.consume():
            raise HTTPException(status_code=429, detail="rate limit exceeded")

        # 6. Event kind allowlist.
        kind = body.get("kind", "")
        if kind not in ALLOWED_EVENT_KINDS:
            raise HTTPException(
                status_code=422, detail=f"event kind '{kind}' not allowed"
            )

        # 7. Minimum schema.
        required = _REQUIRED_FIELDS.get(kind, frozenset())
        missing = required - set(body.keys())
        if missing:
            raise HTTPException(
                status_code=422, detail=f"missing fields: {', '.join(sorted(missing))}"
            )
