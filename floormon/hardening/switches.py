"""Two kill switches that anyone running the server can pull, without a sign-in and without code.

    FM_AI=off            no text goes to any language model (every provider call is refused)
    FM_REMEDIATION=off   nothing is carried out: no approved action is claimed, no doer acts

A switch is off when its environment variable is ``off`` (any case) or when the file
``<data>/switches/<name>.off`` exists, so it can be pulled from a running server by making the file.
Anything else, or no setting at all, means on.  It is read on every call, never cached: pulling a
switch must take effect at once.  Approving a request still records the agreement while the switch is
off; only the doing stops.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Mapping

NAMES = {"ai": "FM_AI", "remediation": "FM_REMEDIATION"}
FOLDER = Path(__file__).resolve().parents[2] / "data" / "switches"


def is_off(name: str, env: Mapping[str, str] | None = None, folder: Path | None = None) -> bool:
    if name not in NAMES:
        raise ValueError(name)
    values = os.environ if env is None else env
    if str(values.get(NAMES[name], "")).strip().lower() == "off":
        return True
    try:
        return (Path(folder) if folder is not None else FOLDER).joinpath(name + ".off").is_file()
    except OSError:
        return True                    # cannot tell: fail closed


def ai_on() -> bool:
    return not is_off("ai")


def remediation_on() -> bool:
    return not is_off("remediation")


def state(env: Mapping[str, str] | None = None, folder: Path | None = None) -> dict[str, str]:
    return {name: ("off" if is_off(name, env, folder) else "on") for name in NAMES}
