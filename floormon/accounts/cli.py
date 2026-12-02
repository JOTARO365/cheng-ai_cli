"""Account commands for the person who runs the server.

    python -m floormon.accounts.cli create-owner
    python -m floormon.accounts.cli reset-password <username>
    python -m floormon.accounts.cli set-email <username>     (Google sign-in)
    python -m floormon.accounts.cli set-google-client        (save the OAuth client)
    python -m floormon.accounts.cli list
    python -m floormon.accounts.cli recovery-code            (make or replace the owner's offline code)
    python -m floormon.accounts.cli owners                   (how many owners; warns when there is one)

Uses the PostgreSQL settings of the server (FM_PG_*).  Passwords are typed at
the prompt (not shown) and are never taken from the command line.
"""
from __future__ import annotations

import argparse
import getpass
import os
import sys
from typing import Any, Callable

from floormon.accounts import google, passwords
from floormon.accounts.pg_repo import PgRepo
from floormon.accounts.service import AccountError, AccountService
from floormon.server.audit import AuditTrail

_RECOVERY_WHY = {
    "wrong_code": "That is not the owner's recovery code.",
    "locked": "Too many wrong codes. Wait 15 minutes.",
    "no_code": "There is no recovery code. Run recovery-code first.",
    "unknown_user": "There is no such user.",
    "not_burned": "The code could not be used up; nothing was changed.",
}
_WHY = {
    "bad_username": "User name: 3-32 characters, a-z 0-9 . _ - , starting with a letter or digit.",
    "bad_name": "The display name must be 1-64 characters.",
    "owner_exists": "An owner already exists. Use reset-password if the password is lost.",
    "unknown_user": "There is no such user.",
    "bad_email": "That is not an e-mail address.",
    "email_taken": "Another user already has that address.",
    "google_off": "Google sign-in needs migration 202612010003_google_login.sql (docs/ACCOUNTS.md).",
    "client_id": "The client ID ends with .apps.googleusercontent.com. Paste it with a right click.",
    "client_secret": "That secret does not look right. Paste it with a right click and try again.",
    "username_taken": "That user name is taken.",
    "password_short": f"The password needs at least {passwords.MIN_LENGTH} characters.",
    "password_long": f"The password can be at most {passwords.MAX_LENGTH} characters.",
    "password_has_username": "The password must not contain the user name.",
    "password_common": "That password is too easy to guess.",
    "password_missing": "Type a password.",
}


def _new_password(read_secret: Callable[[str], str], username: str) -> str:
    for _ in range(3):
        first = read_secret(f"New password (at least {passwords.MIN_LENGTH} characters): ")
        why = passwords.problem(first, username)
        if why:
            print(_WHY[why])
            continue
        if read_secret("Type it again: ") != first:
            print("The two passwords differ.")
            continue
        return first
    raise SystemExit("no password set")


def run(
    argv: list[str],
    service: AccountService,
    trail: Any = None,
    *,
    recovery: Any = None,
    read: Callable[[str], str] = input,
    read_secret: Callable[[str], str] = getpass.getpass,
) -> int:
    parser = argparse.ArgumentParser(prog="python -m floormon.accounts.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("create-owner", help="create the first owner account")
    sub.add_parser("reset-password", help="set a new password and re-enable a user") \
        .add_argument("username")
    sub.add_parser("set-email", help="set the Google address a user may sign in with") \
        .add_argument("username")
    sub.add_parser("set-google-client", help="save the Google OAuth client ID and secret")
    sub.add_parser("list", help="list users")
    sub.add_parser("recovery-code", help="make the owner's offline recovery code (shown once)")
    sub.add_parser("owners", help="how many owners can sign in")
    args = parser.parse_args(argv)

    if args.command == "set-google-client":
        path = google.config_path()
        client_id = read("Google client ID: ")
        secret = read_secret("Google client secret (not shown): ")
        try:
            google.save_client(path, client_id, secret)
        except ValueError as exc:
            print(_WHY[str(exc)])
            return 1
        if trail is not None:
            trail.record("cli", "google_client_set")
        print(f"Saved: {path}")
        return 0

    from floormon.hardening import recovery as rec
    code_file = recovery if recovery is not None else rec.RecoveryCode()
    try:
        if args.command == "owners":
            found = rec.owners(service)
            print(f"Active owners: {found['active_owners']}")
            print("Recovery code: " + ("set" if code_file.exists() else "NOT SET (run recovery-code)"))
            if found["warn_single_owner"]:
                print("WARNING: fewer than two owners. If this account is lost, so is the owner's say.")
            return 0
        if args.command == "recovery-code":
            current = read_secret("Current recovery code (empty if none): ") if code_file.exists() else None
            made = code_file.make(current)
            print("Write this code on paper and keep it away from this computer. It is shown once:")
            print()
            print("    " + made)
            print()
            if trail is not None:
                trail.record("cli", "owner_recovery_code_made")
            return 0
        if args.command == "list":
            for user in service.list_users():
                print(f"{user['username']:32} {user['role']:12} {user['status']:9} {user['name']}")
            return 0
        if args.command == "set-email":
            username = args.username.strip().lower()
            if service.repo.get_user(username) is None:
                raise AccountError("unknown_user", 404)
            service.set_email(username, read("Google e-mail address (empty removes it): "))
            user, action = {"username": username}, "user_update"
        elif args.command == "create-owner":
            if any(u["role"] == "owner" and u["status"] == "active" for u in service.list_users()):
                raise AccountError("owner_exists", 409)
            username = read("User name for the owner: ").strip().lower()
            name = read("Display name: ").strip()
            user = service.create_first_owner(username, name, _new_password(read_secret, username))
            action = "user_create"
        else:
            username = args.username.strip().lower()
            if service.repo.get_user(username) is None:
                raise AccountError("unknown_user", 404)
            code = None
            if rec.needs_code(service, code_file, username):
                code = read_secret("Owner recovery code: ")
                code_file.use(code, burn=False)           # the right code first, then the new password
            rec.reset_owner(service, code_file, username, code, _new_password(read_secret, username))
            user, action = {"username": username}, "user_reset_password"
    except rec.RecoveryError as exc:
        print(_RECOVERY_WHY.get(exc.code, exc.code))
        return 1
    except AccountError as exc:
        print(_WHY.get(exc.code, exc.code))
        return 1
    if trail is not None:
        trail.record("cli", action, user["username"])
    print(f"Done: {user['username']}")
    return 0


def main() -> None:
    from floormon.server.run import _make_store

    os.environ["FM_STORE"] = "postgres"
    store = _make_store()
    try:
        repo = PgRepo(store.pool)
        try:
            repo.check()
        except Exception as exc:  # noqa: BLE001
            raise SystemExit(
                f"the account tables cannot be used ({type(exc).__name__}): apply migration "
                "202612010002_accounts.sql (docs/ACCOUNTS.md)") from None
        code = run(sys.argv[1:], AccountService(repo), AuditTrail(store))
    finally:
        store.close()
    raise SystemExit(code)


if __name__ == "__main__":
    main()
