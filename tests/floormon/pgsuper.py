"""Where the tests that log in as the database superuser get that password.

Default: deploy/db/secrets/pg_superuser_password (the old container's secret).  The Windows service on 5432 holds other databases and has its own `postgres`
password, so set FM_TEST_PG_SUPERUSER_FILE to a file (one line, outside the repository) that holds it.  The password is read from the file only; it is
never put in an environment variable, a log or a message.  When it does not work the tests are skipped, not failed."""
from __future__ import annotations

import os
import socket
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEFAULT = ROOT / "deploy" / "db" / "secrets" / "pg_superuser_password"


def secret_file() -> Path:
    from floormon.envfile import load_dev_env
    load_dev_env()                                   # FM_TEST_PG_SUPERUSER_FILE may be set in .env
    given = os.environ.get("FM_TEST_PG_SUPERUSER_FILE", "").strip()
    return Path(given) if given else DEFAULT


def password() -> str:
    return secret_file().read_text(encoding="utf-8").splitlines()[0].strip()


def usable(port: int = 5432) -> bool:
    """The server answers and the superuser password in the file is accepted."""
    try:
        import psycopg
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            pass
        psycopg.connect(host="127.0.0.1", port=port, dbname="postgres", user="postgres", password=password(), connect_timeout=3).close()
        return True
    except Exception:  # noqa: BLE001
        return False
