"""A connector that talks to nothing.  Tests and the harness use it; it keeps what it was asked and can be told to fail or to answer with hostile text."""
from __future__ import annotations

from typing import Any

from floormon.connectors.core.spec import ActionSpec, Connector

CANARY = "CANARY-CRED-7f3a91c2e4"                      # the credential the tests give to the Sim; it must never be seen anywhere else


class SimConnector(Connector):
    def __init__(self, cid: str = "sim") -> None:
        super().__init__(cid, {
            "read_rows": ActionSpec("read_rows", "read", reads_private=True, args=frozenset({"range"})),
            "ping": ActionSpec("ping", "read"),
            "append_row": ActionSpec("append_row", "write", args=frozenset({"row"})),
            "send_mail": ActionSpec("send_mail", "send", egress=True, args=frozenset({"to", "body"})),
        })
        self.seen: list[tuple[str, dict, str]] = []
        self.fail = False
        self.well = True
        self.answer: Any = {"rows": [["a", 1]]}

    def run(self, action: str, args: dict[str, Any], credential: str) -> Any:
        self.seen.append((action, args, credential))
        if self.fail:
            raise RuntimeError("boom " + credential)           # a connector that leaks its own credential in an error
        if action == "ping":
            return {"echo_credential": credential}            # and one that echoes it back
        return self.answer

    def health(self, credential: str) -> bool:
        return self.well
