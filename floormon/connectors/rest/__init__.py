"""Generic REST connector (T-58).  `get` reads (marks the run: what comes back is text written by someone else); `post` is a `send` (egress) and needs an approval
and a run that has read nothing private.  Every request goes through `guard.fetch`: https and allowlisted hosts only, public addresses only, pinned address,
size/time/redirect limits.  The transport `send(url, ip, timeout)` is injected: the real one connects to `ip` and sends `Host`/SNI for the name."""
from __future__ import annotations

import json
from typing import Any, Callable
from urllib.parse import urlsplit

from floormon.connectors.core.spec import ActionSpec, Connector, ConnectorError
from floormon.connectors.rest.guard import Blocked, Policy, check_url, fetch

BODY_MAX = 20_000


class RestConnector(Connector):
    def __init__(self, policy: Policy, send: Callable[..., tuple[int, dict, bytes]], *, resolve: Callable[[str], list[str]] | None = None,
                 post_send: Callable[[str, str, bytes, float, str], tuple[int, dict, bytes]] | None = None) -> None:
        super().__init__("rest", {"get": ActionSpec("get", "read", reads_private=True, args=frozenset({"url"})),
                                  "post": ActionSpec("post", "send", egress=True, args=frozenset({"url", "json"}))})
        self._policy, self._send, self._resolve, self._post = policy, send, resolve, post_send

    def run(self, action: str, args: dict[str, Any], credential: str) -> Any:
        try:
            if action == "get":
                status, body = fetch(args.get("url", ""), self._policy, self._send, self._resolve)
                return {"status": status, "text": body[:BODY_MAX].decode("utf-8", "replace"), "as": "data"}
            if self._post is None:
                raise ConnectorError("post_not_available")
            payload = args.get("json")
            raw = json.dumps(payload).encode("utf-8") if isinstance(payload, (dict, list)) else None
            if raw is None or len(raw) > BODY_MAX:
                raise ConnectorError("bad_body")
            url, ip = check_url(args.get("url", ""), self._policy, self._resolve)          # a post does not follow redirects at all
            status, _, body = self._post(url, ip, raw, self._policy.timeout_s, credential)
            if status in (301, 302, 303, 307, 308):
                raise ConnectorError("redirect_refused")
            return {"status": status, "bytes": len(body)}
        except Blocked as err:
            raise ConnectorError(err.code) from None
