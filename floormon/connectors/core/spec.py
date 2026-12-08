"""What a connector is.  A connector names its actions, and each action has a risk and says whether it sends something out of the organisation.
Nothing else about a connector is trusted: it never sees another connector's credential, and a run never sees its own."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

RISKS = ("read", "write", "send")                    # read: look only · write: change something inside · send: something leaves the organisation
_NAME = re.compile(r"[a-z][a-z0-9_]{1,31}")


class ConnectorError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class ActionSpec:
    name: str
    risk: str
    egress: bool = False                              # data leaves the organisation (a mail, a post, a request to a stranger)
    reads_private: bool = False                       # the answer holds the organisation's own data or text written by others
    args: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        if not _NAME.fullmatch(self.name) or self.risk not in RISKS:
            raise ConnectorError("bad_action_spec")
        if self.egress and self.risk != "send":
            raise ConnectorError("egress_must_be_send")


@dataclass
class Connector:
    """Subclass and fill `id` and `actions`; implement `run` and `health`."""
    id: str = ""
    actions: dict[str, ActionSpec] = field(default_factory=dict)

    def run(self, action: str, args: dict[str, Any], credential: str) -> Any:
        raise NotImplementedError

    def health(self, credential: str) -> bool:
        return True

    def label(self, action: str, args: dict[str, Any]) -> str:
        """A short fixed word for the audit row that says WHICH thing was asked (a query name).  Never text from a person: only a name the connector itself knows."""
        return ""
