"""Start VISSANIX on this machine: chat relay, web server and chat gateway together.

    .venv\\Scripts\\python.exe -m floormon.launch            (or scripts\\start.ps1)
    ... -m floormon.launch --lan     also let staff report problems from the local network

Real sign-in and PostgreSQL, everything on 127.0.0.1.  Ctrl+C stops it all.
Nothing here changes the database; a missing update is only reported.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import secrets
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from floormon.irc.local_server import LocalRelay
from floormon.remote import catalogue
from floormon.lan import certs
from floormon.lan.net import check_bind, primary_address
from floormon.lan.server import open_socket
from floormon.server import ai_config

REPO = Path(__file__).resolve().parents[1]
DEFAULT_PORT = 8785             # the address registered for Google sign-in on the test machine
DEFAULT_CHAT_PORT = 8766
DEFAULT_LAN_PORT = 8443
START_TIMEOUT_SEC = 60

# Settings of the person's own that are passed on; every other FM_ variable is
# dropped, so a leftover test switch (stub sign-in, tunnel) cannot apply.
KEPT_SETTINGS = (
    "FM_PG_ADDR", "FM_PG_SSLMODE", "FM_PG_HOST", "FM_PG_PORT", "FM_PG_DB", "FM_PG_USER", "FM_PG_PASS_FILE",
    "FM_PG_AUDIT_USER", "FM_PG_AUDIT_PASS_FILE", "FM_SECRETS_DIR", "FM_GOOGLE_CLIENT_FILE",
    "FM_EMAIL_CONFIG", "FM_USER_FLOORS_DIR", "FM_ALERT_LANG", "FM_CODEX_MODEL",
    "FM_PING_INTERVAL_S", "FM_SNMP_COMMUNITY",
)


class LaunchError(Exception):
    """A reason the system cannot start, written for the person starting it."""


def prepare_lan(options: argparse.Namespace) -> dict | None:
    """Address and certificates of the staff door, or None when it is not asked for."""
    if not options.lan:
        return None
    try:
        address = primary_address() if options.lan == "auto" else check_bind(options.lan)
    except ValueError as exc:
        raise LaunchError(str(exc)) from None
    try:
        open_socket(address, options.lan_port).close()
    except OSError:
        raise LaunchError(f"cannot use {address}:{options.lan_port}: the port is taken, or this "
                          "machine does not have that address") from None
    files = certs.ensure(address, ai_config._secrets_dir() / "lan",
                         REPO / "data" / "lan" / "vissanix-ca.crt")
    return {**files, "address": address, "port": options.lan_port,
            "url": f"https://{address}:{options.lan_port}",
            "agent_kit": agent_kit(files["authority"])}


def agent_kit(authority: Path) -> Path:
    return catalogue.build_kit(REPO / "data" / "lan" / "agent-kit", authority)


def address_note() -> str | None:
    """Without --lan: this computer's address on the network, for the person who will open
    the staff door.  Sends nothing; None when there is no private address."""
    try:
        return primary_address()
    except ValueError:
        return None


def lan_notes(lan: dict) -> list[str]:
    """What the person still has to do for staff to get in."""
    return [
        f"staff (department members only) open:  {lan['url']}",
        f"install this certificate once on each staff device:  {lan['authority']}",
        f"certificate fingerprint (SHA-256):  {lan['fingerprint']}",
        f"to let IT run approved work on a computer, copy this folder to it:  {lan['agent_kit']}",
        "if they cannot connect, allow the port on PRIVATE networks only, in an administrator "
        "PowerShell (this program does not change the firewall):",
        f'  New-NetFirewallRule -DisplayName "VISSANIX staff" -Direction Inbound -Protocol TCP '
        f'-LocalPort {lan["port"]} -Profile Private -Action Allow',
    ]


def build_env(options: argparse.Namespace, chat_password: str, relay_port: int,
              scenario: Path | None, base: dict | None = None, lan: dict | None = None) -> dict:
    """The environment of the server and the gateway."""
    source = os.environ if base is None else base
    env = {k: v for k, v in source.items()
           if not k.upper().startswith("FM_") or k.upper() in KEPT_SETTINGS}
    env.update(
        FM_SERVER_HOST="127.0.0.1", FM_SERVER_PORT=str(options.port),
        FM_GW_HOST="127.0.0.1", FM_GW_PORT=str(options.chat_port),
        FM_STORE="postgres", FM_AUTH="password",
        FM_IRC_HOST="127.0.0.1", FM_IRC_PORT=str(relay_port), FM_IRC_PASS=chat_password,
        FM_MOCK_API="1",                       # sample data for the pages not built yet
        PYTHONIOENCODING="utf-8",
    )
    if scenario is not None:                   # the sample building, simulated
        env.update(FM_MONITOR_FLOORS="rpd/rpd1,rpd/rpd2,rpd/rpd3",
                   FM_LAB_SCENARIO=str(scenario), FM_PROBE_INTERVAL_S="3")
    if options.floor_ai:
        env["FM_FLOOR_AI"] = "codex"
    if lan is not None:
        env.update(FM_LAN_BIND=lan["address"], FM_LAN_PORT=str(lan["port"]))
    return env


def port_busy(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(1.0)
        return probe.connect_ex(("127.0.0.1", port)) == 0


def check_database(env: dict) -> list[str]:
    """Reach the database as the server will.  Returns notes; LaunchError if unusable."""
    import psycopg

    user = env.get("FM_PG_USER", "fm_control")
    secret = Path(env.get("FM_PG_PASS_FILE") or REPO / "deploy" / "db" / "secrets" / f"{user}_password")
    try:
        password = secret.read_text(encoding="utf-8").strip()
    except OSError:
        raise LaunchError(f"cannot read the database password file {secret} (docs/DB_SETUP.md)") from None
    try:
        from floormon.store.target import TargetError, from_env
        try:
            target = from_env(env)
        except TargetError as exc:
            raise LaunchError(f"the database address is not usable ({exc.code}); set FM_PG_ADDR like 192.168.1.1:5432") from None
        with psycopg.connect(host=target.host, port=target.port, dbname=env.get("FM_PG_DB", "vissanix_uat"), sslmode=target.sslmode,
                             user=user, password=password, connect_timeout=8) as conn:
            tables = {row[0] for row in conn.execute(
                "select tablename from pg_tables where schemaname = current_schema()")}
    except psycopg.Error:
        raise LaunchError(f"cannot connect to PostgreSQL at {target.addr()}; is the service running and reachable? (docs/DB_SETUP.md)") from None
    if "fm_user" not in tables:
        raise LaunchError("the database has no user table; apply the migrations first (docs/ACCOUNTS.md)")
    notes = []
    if "fm_ticket" not in tables:
        notes.append("tickets and work orders need a database update: apply "
                     "202612010004_tickets.sql (docs/TICKETS.md)")
    if "fm_work_approval" not in tables:
        notes.append("approvals and SLA warnings need a database update: apply "
                     "202612010005_work_approvals.sql (docs/TICKETS.md)")
    if "fm_invite" not in tables:
        notes.append("invitation links need a database update: apply "
                     "202612010006_invites.sql (docs/LAN.md)")
    if "fm_ticket_triage" not in tables:
        notes.append("the AI first look at tickets needs a database update: apply "
                     "202612010007_triage.sql (docs/TICKETS.md)")
    if "fm_job" not in tables:
        notes.append("approved work on computers needs a database update: apply "
                     "202612010008_remote.sql (docs/AGENT.md)")
    return notes


def wait_until_up(port: int, processes: list, timeout: float = START_TIMEOUT_SEC) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if any(p.poll() is not None for p in processes):
            break
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2):  # a fixed http address on this computer, only the port number varies  # nosec B310
                return
        except OSError:
            time.sleep(0.5)
    raise LaunchError("the server did not come up; see data\\logs\\server.log")


def _open_log(folder: Path, name: str):
    path = folder / f"{name}.log"
    if path.exists():
        os.replace(path, folder / f"{name}.previous.log")
    return path.open("wb")


def _stop(processes: list) -> None:
    for process in processes:
        if process.poll() is None:
            process.terminate()
    for process in processes:
        try:
            process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            process.kill()


async def run(options: argparse.Namespace) -> None:
    for port in (options.port, options.chat_port):
        if port_busy(port):
            raise LaunchError(f"port {port} is already in use; is VISSANIX already running?")
    data = REPO / "data"
    logs, work = data / "logs", data / "run"
    logs.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)
    scenario = None
    if not options.no_sample:
        scenario = work / "sample_scenario.json"      # a copy: tests may change the shipped one
        shutil.copy(REPO / "floormon" / "lab" / "scenarios" / "rpd_all_ok.json", scenario)

    chat_password = secrets.token_urlsafe(24)          # new every start, never written down
    relay = LocalRelay(chat_password)
    processes: list = []
    files: list = []
    try:
        await relay.start()
        lan = prepare_lan(options)
        env = build_env(options, chat_password, relay.port, scenario, lan=lan)
        notes = check_database(env)
        for name, module in (("server", "floormon.server.run"), ("gateway", "floormon.irc.gateway")):
            files.append(_open_log(logs, name))
            processes.append(subprocess.Popen(
                [sys.executable, "-m", module], cwd=REPO, env=env,
                stdin=subprocess.DEVNULL, stdout=files[-1], stderr=files[-1]))
        await asyncio.to_thread(wait_until_up, options.port, processes)
        for note in notes:
            print("note:", note)
        print(f"VISSANIX is running:  http://127.0.0.1:{options.port}/viewer/login.html")
        for line in lan_notes(lan) if lan else []:
            print(line)
        if lan is None and (address := address_note()):
            print(f"this computer's address on the network:  {address}  (not open to others: "
                  f"the app listens on 127.0.0.1 only; add --lan to open the staff door)")
        print(f"logs: {logs}")
        print("press Ctrl+C to stop", flush=True)
        while all(p.poll() is None for p in processes):
            await asyncio.sleep(1)
        raise LaunchError("a part of the system stopped; see the logs in data\\logs")
    finally:
        _stop(processes)
        await relay.close()
        for handle in files:
            handle.close()


def parse(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="floormon.launch", description="Start VISSANIX on this machine.")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="web address port (default 8785)")
    parser.add_argument("--chat-port", type=int, default=DEFAULT_CHAT_PORT, help="chat port (default 8766)")
    parser.add_argument("--no-sample", action="store_true", help="do not simulate the sample building")
    parser.add_argument("--floor-ai", action="store_true",
                        help="let the Codex CLI draw floors from pictures (pictures go to OpenAI)")
    parser.add_argument("--lan", nargs="?", const="auto", default="", metavar="ADDRESS",
                        help="let staff report problems from the local network, over HTTPS")
    parser.add_argument("--lan-port", type=int, default=DEFAULT_LAN_PORT,
                        help="port of the staff page (default 8443)")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    from floormon.envfile import load_dev_env
    load_dev_env()                                  # a developer's .env (FM_* only) wins over the machine's variables; never in production
    options = parse(argv)
    try:
        asyncio.run(run(options))
    except KeyboardInterrupt:
        print("stopped")
        return 0
    except LaunchError as exc:
        print("cannot start:", exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
