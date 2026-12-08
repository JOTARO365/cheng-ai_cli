"""Developer settings from a local .env file, for FM_* names only.

On a developer machine the file `.env` (never committed, never shipped) may set FM_* values; they WIN over the machine's own environment variables of the same name, so a developer can
point at a test database without touching the machine settings.  On a server there is no .env, so the machine's variables are used.  Guards:
  - only names of the form FM_[A-Z0-9_]+ are taken; every other line (the older keys of config.py, anything else) is ignored here;
  - nothing is loaded when the machine says FM_ENV=production, so a stray .env on a server cannot override real settings;
  - when a value replaces a different machine value, its NAME (never the value) is returned so it can be logged.
The file is read as text and parsed with python-dotenv; nothing in it is executed."""
from __future__ import annotations

import logging
import os
import re
from pathlib import Path

log = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parents[1]
_NAME = re.compile(r"^FM_[A-Z0-9_]+$")


def load_dev_env(path: Path | None = None, environ: dict | None = None) -> dict:
    """Returns {"loaded": [names], "overrode": [names], "skipped": reason or ""}.  *environ* defaults to os.environ (changed in place)."""
    env = os.environ if environ is None else environ
    if str(env.get("FM_ENV", "")).strip().lower() == "production":
        return {"loaded": [], "overrode": [], "skipped": "production"}
    file = path or ROOT / ".env"
    if not file.is_file():
        return {"loaded": [], "overrode": [], "skipped": "no_file"}
    try:
        from dotenv import dotenv_values
        values = dotenv_values(file)
    except Exception:  # noqa: BLE001 - a broken file must not stop the program; it just is not used
        return {"loaded": [], "overrode": [], "skipped": "unreadable"}
    loaded, overrode = [], []
    for name, value in values.items():
        if not isinstance(name, str) or not _NAME.fullmatch(name) or not isinstance(value, str) or "\x00" in value:
            continue
        if name in env and env[name] != value:
            overrode.append(name)
        env[name] = value
        loaded.append(name)
    if overrode:
        log.warning("the .env file replaced these machine settings: %s", ", ".join(sorted(overrode)))
    return {"loaded": sorted(loaded), "overrode": sorted(overrode), "skipped": ""}
