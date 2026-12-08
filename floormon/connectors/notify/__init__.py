"""Notify connector (T-58): the alert channels as one `send` action.  `deliver(channel, title, body)` is injected (the real one is `alert.dispatch`).
`send` leaves the organisation, so the Hub requires an approval and refuses it to a run that has read private data.  Channels are named, never addresses."""
from __future__ import annotations

from typing import Any, Callable

from floormon.connectors.core.spec import ActionSpec, Connector, ConnectorError

TITLE_MAX, BODY_MAX = 120, 1500


class NotifyConnector(Connector):
    def __init__(self, deliver: Callable[[str, str, str], bool], channels: frozenset[str]) -> None:
        super().__init__("notify", {"send": ActionSpec("send", "send", egress=True, args=frozenset({"channel", "title", "body"}))})
        self._deliver, self._channels = deliver, channels

    def run(self, action: str, args: dict[str, Any], credential: str) -> Any:
        channel, title, body = args.get("channel"), args.get("title"), args.get("body", "")
        if channel not in self._channels:
            raise ConnectorError("channel_not_listed")
        if not isinstance(title, str) or not title.strip() or len(title) > TITLE_MAX or not isinstance(body, str) or len(body) > BODY_MAX:
            raise ConnectorError("bad_message")
        if not self._deliver(channel, title.strip(), body):
            raise RuntimeError("delivery_failed")                      # an outage: counts against the connector's health
        return {"sent": channel}
