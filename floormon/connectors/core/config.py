"""connectors.yaml.  Everything is off until a person turns it on: a connector is `enabled: false` unless it says otherwise, and a department may call
only the actions listed for it.  A file that says anything this parser does not know is refused whole."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from floormon.connectors.core.spec import ConnectorError

_ID = re.compile(r"[a-z][a-z0-9_]{1,31}")
_KEYS = {"enabled", "departments", "rate_per_minute", "fail_limit"}


@dataclass(frozen=True)
class ConnectorConfig:
    enabled: bool = False
    departments: dict[str, frozenset[str]] = field(default_factory=dict)
    rate_per_minute: int = 30
    fail_limit: int = 3


def parse(data: object) -> dict[str, ConnectorConfig]:
    rows = data.get("connectors") if isinstance(data, dict) else None
    if not isinstance(rows, dict) or len(rows) > 64:
        raise ConnectorError("config_bad")
    out: dict[str, ConnectorConfig] = {}
    for cid, row in rows.items():
        if not isinstance(cid, str) or not _ID.fullmatch(cid) or not isinstance(row, dict) or set(row) - _KEYS:
            raise ConnectorError("config_bad")
        enabled = row.get("enabled", False)
        rate, fails = row.get("rate_per_minute", 30), row.get("fail_limit", 3)
        deps = row.get("departments", {})
        if not isinstance(enabled, bool) or not isinstance(deps, dict):
            raise ConnectorError("config_bad")
        for n in (rate, fails):
            if type(n) is not int or not 1 <= n <= 10000:
                raise ConnectorError("config_bad")
        allow: dict[str, frozenset[str]] = {}
        for dept, actions in deps.items():
            if not isinstance(dept, str) or not _ID.fullmatch(dept) or not isinstance(actions, list) or not all(isinstance(a, str) and _ID.fullmatch(a) for a in actions):
                raise ConnectorError("config_bad")
            allow[dept] = frozenset(actions)
        out[cid] = ConnectorConfig(enabled, allow, rate, fails)
    return out


def load(path: str | Path) -> dict[str, ConnectorConfig]:
    import yaml
    p = Path(path)
    if not p.is_file():
        return {}                                       # no file: no connector is on
    return parse(yaml.safe_load(p.read_text(encoding="utf-8")))
