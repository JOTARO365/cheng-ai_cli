"""The person who runs the server asks for the first-run token.

    python -m floormon.setup.cli new-token

Prints where the token file is and when it runs out.  Never prints the token.
"""
from __future__ import annotations

import argparse
import os
import sys
from typing import Any, Callable

from floormon.setup.bootstrap import Bootstrap, SetupError

_WHY = {
    "owner_exists": "There is already an owner. Use `python -m floormon.accounts.cli reset-password` if the password is lost.",
    "cannot_protect_token": "The token file could not be made readable by this account only, so it was not kept.",
}


def run(argv: list[str], boot: Bootstrap, out: Callable[[str], Any] = print) -> int:
    parser = argparse.ArgumentParser(prog="python -m floormon.setup.cli")
    parser.add_subparsers(dest="command", required=True).add_parser("new-token", help="make the first-run token file")
    parser.parse_args(argv)
    try:
        path, expires = boot.issue()
    except SetupError as exc:
        out(_WHY.get(exc.code, exc.code))
        return 1
    out(f"Token file: {path}")
    out(f"Valid until: {expires.isoformat()}")
    out("Open the file, copy the token into the first-run page with the owner's name and password.")
    out("Only this account can read it; it is deleted when the owner has been made.")
    return 0


def main() -> None:
    from floormon.accounts.pg_repo import PgRepo
    from floormon.accounts.service import AccountService
    from floormon.server.run import _make_store

    os.environ["FM_STORE"] = "postgres"
    store = _make_store()
    try:
        repo = PgRepo(store.pool)
        repo.check()
        code = run(sys.argv[1:], Bootstrap(AccountService(repo)))
    finally:
        store.close()
    raise SystemExit(code)


if __name__ == "__main__":
    main()
