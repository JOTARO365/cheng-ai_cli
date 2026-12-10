"""floormon/server/run.py — Uvicorn entry point for the Floor Monitor server.

Assembles the full system:
  - FastAPI app with viewer, floors, WS hub, ingest endpoint
  - CollectorRuntime driven by FM_LAB_SCENARIO (lab/dev mode)
  - BusBotAdapter + IRCBot when FM_IRC_HOST is set
  - In-memory _LabStore for dev/lab mode (no PostgreSQL required)

Default bind: 127.0.0.1 (localhost only).  Opening to the LAN is conditional
(AF §5.15 item 4) and needs an explicit FM_SERVER_HOST.  The dev auth stub is
refused on any non-loopback address.

Environment variables:
    FM_SERVER_HOST          Bind host (default 127.0.0.1)
    FM_SERVER_PORT          Bind port (default 8765)
    FM_PUBLIC_BASE_URL      Overrides the Origin allowlist base (default http://127.0.0.1:<port>)
    FM_DEV_STUB_AUTH=1      Use stub authenticator (loopback only)
    FM_LAB_SCENARIO         Path to a scenario JSON for CollectorRuntime
    FM_PROBE_INTERVAL_S     Probe cycle interval in seconds (default 3)
    FM_IRC_HOST             IRC server host — if set, IRC bot is started
    FM_IRC_PORT             IRC server port (default 6667)
    FM_IRC_PASS             IRC password (plain text; prefer FM_IRC_PASS_FILE)
    FM_IRC_PASS_FILE        Path to file containing the IRC password
    FM_STORE                memory (default; lost on exit) | postgres
    FM_PG_HOST / FM_PG_PORT / FM_PG_DB / FM_PG_USER
                            default 127.0.0.1 / 5432 / cheng / fm_control
    FM_PG_PASS_FILE         password file of that user
                            (default deploy/db/secrets/<user>_password)

Usage:
    # Lab demo (no DB, no IRC):
    FM_DEV_STUB_AUTH=1 FM_LAB_SCENARIO=floormon/lab/scenarios/office1_core_switch_down.json \\
        python -m floormon.server.run

    # Lab demo with FakeIRC:
    FM_DEV_STUB_AUTH=1 FM_LAB_SCENARIO=... FM_IRC_HOST=127.0.0.1 FM_IRC_PORT=6667 \\
        python -m floormon.server.run
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import uvicorn

from floormon.bus import Bus
from floormon.server.app import create_app
from floormon.server.auth import dev_stub_enabled
from floormon.store.models import AuditEntry

log = logging.getLogger(__name__)

# WHY 127.0.0.1 not 0.0.0.0: binding to all interfaces would expose the control
# plane on the LAN without authentication.  Reverse proxy handles LAN exposure.
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
LOOPBACK_HOSTS = ("127.0.0.1", "::1", "localhost")

UTC = timezone.utc


# ---------------------------------------------------------------------------
# In-memory lab store (no PostgreSQL dependency for lab/dev mode)
# ---------------------------------------------------------------------------

@dataclass
class _LabIncident:
    incident_id: UUID
    root_device_id: str | None
    affected: list[str]
    status: str
    summary: str
    probable_cause: str | None
    opened_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    acknowledged_at: datetime | None = None
    closed_at: datetime | None = None


@dataclass
class _LabDeviceStatus:
    device_id: str
    status: str
    since: datetime
    detail: str | None = None


class _LabStore:
    """Thread-safe in-memory store for lab/dev mode.

    Satisfies the Analyzer and snapshot interfaces without PostgreSQL.
    All writes are protected by an asyncio-friendly lock (the store is called
    via asyncio.to_thread from the runtime, so a plain threading.Lock suffices).
    """

    def __init__(self) -> None:
        self._incidents: dict[UUID, _LabIncident] = {}
        self._statuses: dict[str, _LabDeviceStatus] = {}
        self._outbox: dict[int, dict] = {}     # unsent only
        self._outbox_last = 0
        self._outbox_lock = threading.Lock()
        self._audit: deque = deque(maxlen=500)
        self._audit_last = 0

    # ── Audit log (memory only here: gone when the server stops) ────────────

    def write_audit(self, actor: str, action: str, detail: dict | None = None) -> None:
        with self._outbox_lock:
            self._audit_last += 1
            self._audit.append(AuditEntry(
                id=self._audit_last, event_ts=datetime.now(UTC), actor=actor, action=action,
                detail=dict(detail or {}), prev_hash=None, row_hash=""))

    def list_audit(self, limit: int = 100) -> list:
        with self._outbox_lock:
            return list(self._audit)[::-1][:limit]

    # ── Outbox (same calls as PgStore; memory only here) ────────────────────

    def outbox_add(self, kind: str, payload: dict) -> int:
        with self._outbox_lock:
            self._outbox_last += 1
            now = datetime.now(UTC)
            self._outbox[self._outbox_last] = {
                "id": self._outbox_last, "kind": kind, "payload": dict(payload),
                "attempts": 0, "created_at": now, "next_retry": now}
            return self._outbox_last

    def outbox_due(self, kind: str, limit: int = 50) -> list[dict]:
        now = datetime.now(UTC)
        with self._outbox_lock:
            return [dict(r) for r in self._outbox.values()
                    if r["kind"] == kind and r["next_retry"] <= now][:limit]

    def outbox_mark_sent(self, ids: list[int]) -> None:
        with self._outbox_lock:
            for row_id in ids:
                self._outbox.pop(row_id, None)

    def outbox_retry(self, ids: list[int], delay_sec: float) -> None:
        with self._outbox_lock:
            for row_id in ids:
                if row_id in self._outbox:
                    self._outbox[row_id]["attempts"] += 1
                    self._outbox[row_id]["next_retry"] = (
                        datetime.now(UTC) + timedelta(seconds=delay_sec))

    def outbox_pending(self, kind: str) -> int:
        with self._outbox_lock:
            return sum(1 for r in self._outbox.values() if r["kind"] == kind)

    # ── Store protocol stubs (unused in lab but required by type checks) ─────

    def get_node(self, host: str) -> None:
        return None

    def list_nodes(self, status: str | None = None) -> list:
        return []

    def upsert_node(self, host: str, status: str, latency_ms: float | None,
                    consecutive_fails: int, last_seen: str | None) -> None:
        pass

    def record_event(self, source: str, kind: str, severity: str, message: str,
                     host: str | None = None, data: dict | None = None) -> int:
        return 0

    def record_alert(self, severity: str, title: str, body: str) -> int:
        return 0

    # ── Analyzer interface ───────────────────────────────────────────────────

    def open_incident(
        self,
        summary: str,
        affected: list[str],
        root_device_id: str | None = None,
        probable_cause: str | None = None,
        detail: Any = None,
    ) -> UUID:
        iid = uuid4()
        self._incidents[iid] = _LabIncident(
            incident_id=iid,
            root_device_id=root_device_id,
            affected=list(affected),
            status="open",
            summary=summary,
            probable_cause=probable_cause,
        )
        return iid

    def update_incident(
        self,
        incident_id: UUID,
        *,
        status: str | None = None,
        summary: str | None = None,
        probable_cause: str | None = None,
    ) -> None:
        inc = self._incidents.get(incident_id)
        if inc is None:
            return
        if status is not None:
            inc.status = status
            if status == "acknowledged":
                inc.acknowledged_at = datetime.now(UTC)
            elif status == "closed":
                inc.closed_at = datetime.now(UTC)
        if summary is not None:
            inc.summary = summary
        if probable_cause is not None:
            inc.probable_cause = probable_cause

    def get_incident(self, incident_id: UUID) -> _LabIncident | None:
        return self._incidents.get(incident_id)

    def list_incidents(self, status: str | None = None, limit: int = 50) -> list:
        incs = list(self._incidents.values())
        if status is not None:
            incs = [i for i in incs if i.status == status]
        return incs[:limit]

    # ── Device status (FX-75) ────────────────────────────────────────────────

    def upsert_device_status(
        self,
        device_id: str,
        status: str,
        since: datetime,
        detail: str | None = None,
    ) -> None:
        self._statuses[device_id] = _LabDeviceStatus(
            device_id=device_id,
            status=status,
            since=since,
            detail=detail,
        )

    def get_device_status(self, device_id: str) -> _LabDeviceStatus | None:
        return self._statuses.get(device_id)

    def delete_device_status(self, device_id: str) -> None:
        self._statuses.pop(device_id, None)

    def list_device_statuses(self) -> list[_LabDeviceStatus]:
        return sorted(self._statuses.values(), key=lambda d: d.device_id)


# ---------------------------------------------------------------------------
# Assembly helpers
# ---------------------------------------------------------------------------

def _load_floor_data(floors_dir: Path, floor_id: str = "office1") -> dict:
    """Load and return parsed floor.json data for the given floor ID."""
    json_path = floors_dir / f"{floor_id}.floor.json"
    if not json_path.exists():
        log.warning("run: floor data not found: %s", json_path)
        return {}
    try:
        return json.loads(json_path.read_text(encoding="utf-8"))
    except Exception as exc:
        log.warning("run: cannot load floor data %s: %s", json_path, exc)
        return {}


def _merge_floors(floors: list[dict]) -> dict:
    """Merge several floor.json dicts; device/room ids must be unique across floors."""
    if len(floors) == 1:
        return floors[0]
    merged: dict = {"version": 1, "rooms": [], "devices": [], "links": []}
    seen: set[str] = set()
    for f in floors:
        for key in ("rooms", "devices"):
            for item in f.get(key, []):
                if item.get("id") in seen:
                    raise SystemExit(f"duplicate id across monitored floors: {item.get('id')!r}")
                seen.add(item.get("id"))
                merged[key].append(item)
        merged["links"].extend(f.get("links", []))
    return merged


def _read_irc_password() -> str:
    """Read IRC password from FM_IRC_PASS_FILE or FM_IRC_PASS."""
    pass_file = os.getenv("FM_IRC_PASS_FILE", "")
    if pass_file:
        try:
            return Path(pass_file).read_text(encoding="utf-8").strip()
        except OSError as exc:
            log.warning("run: cannot read FM_IRC_PASS_FILE %s: %s", pass_file, exc)
    return os.getenv("FM_IRC_PASS", "")


def _make_store() -> Any:
    """The store chosen by FM_STORE; exits with a reason if it cannot be used."""
    kind = os.getenv("FM_STORE", "memory").strip().lower()
    if kind == "memory":
        return _LabStore()
    if kind != "postgres":
        raise SystemExit(f"refusing to start: FM_STORE must be memory or postgres, not {kind!r}")

    from floormon.store.target import TargetError, from_env
    try:
        target = from_env()                                   # FM_PG_ADDR (host:port) or FM_PG_HOST + FM_PG_PORT; a remote database needs TLS
    except TargetError as exc:
        raise SystemExit(f"refusing to start: the database address is not usable ({exc.code}); set FM_PG_ADDR like 192.168.1.1:5432") from None
    host, port = target.host, str(target.port)
    dbname = os.getenv("FM_PG_DB", "vissanix_uat")
    user = os.getenv("FM_PG_USER", "fm_control")
    secrets_dir = Path(__file__).resolve().parents[2] / "deploy" / "db" / "secrets"
    pass_file = Path(os.getenv("FM_PG_PASS_FILE", "") or secrets_dir / f"{user}_password")
    try:
        password = pass_file.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise SystemExit(
            f"refusing to start: cannot read the database password file {pass_file} "
            f"({type(exc).__name__})") from None

    from psycopg.conninfo import make_conninfo

    from floormon.store.pg_store import PgStore
    # The audit log is inserted by a second role that can do nothing else.
    audit_user = os.getenv("FM_PG_AUDIT_USER", "fm_audit_writer")
    audit_file = Path(os.getenv("FM_PG_AUDIT_PASS_FILE", "")
                      or secrets_dir / f"{audit_user}_password")
    audit_dsn = None
    try:
        audit_dsn = make_conninfo(
            host=host, port=port, dbname=dbname, user=audit_user, sslmode=target.sslmode,
            password=audit_file.read_text(encoding="utf-8").strip())
    except OSError as exc:
        log.warning("run: audit log cannot be written: cannot read %s (%s)",
                    audit_file, type(exc).__name__)
    store = PgStore.from_dsn(make_conninfo(
        host=host, port=port, dbname=dbname, user=user, password=password, sslmode=target.sslmode),
        audit_dsn=audit_dsn)
    try:
        store.wait_ready()
    except Exception as exc:  # noqa: BLE001 - the reason is logged by psycopg_pool
        store.close()
        raise SystemExit(
            f"refusing to start: cannot connect to PostgreSQL {user}@{host}:{port}/{dbname} "
            f"({type(exc).__name__}); is the PostgreSQL service running and reachable at that address?") from None
    log.info("run: using PostgreSQL %s@%s:%s/%s", user, host, port, dbname)
    return store


def _make_accounts(store: Any) -> Any:
    """The account service on the PostgreSQL store; exits if it cannot be used."""
    from floormon.accounts.pg_repo import PgRepo
    from floormon.accounts.service import AccountService

    repo = PgRepo(store.pool)
    try:
        repo.check()
    except Exception as exc:  # noqa: BLE001
        store.close()
        raise SystemExit(
            f"refusing to start: the account tables cannot be used ({type(exc).__name__}); "
            "apply migration 202612010002_accounts.sql (docs/ACCOUNTS.md)") from None
    service = AccountService(repo)
    if not service.has_users():
        log.warning("run: no users yet: python -m floormon.accounts.cli create-owner")
    return service


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------

def main() -> None:
    from floormon.envfile import load_dev_env
    load_dev_env()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    from floormon.health.diagnostics import install_ring
    install_ring()                                   # the last log lines are kept for the diagnostics bundle

    # WHY the FM_ prefix: a generic SERVER_HOST set for another tool must not expose us.
    host = os.getenv("FM_SERVER_HOST", DEFAULT_HOST)
    port = int(os.getenv("FM_SERVER_PORT", str(DEFAULT_PORT)))

    if dev_stub_enabled() and host not in LOOPBACK_HOSTS:
        raise SystemExit(
            f"refusing to start: FM_DEV_STUB_AUTH=1 with non-loopback host {host!r}"
        )

    # FM_MOCK_API=1 on a non-loopback host is refused (T-09c safety constraint).
    # WHY same rule as stub auth: mock API exposes unvalidated write endpoints that
    # must never be reachable from the LAN.
    from floormon.server.mock_api import mock_enabled as _mock_enabled
    if _mock_enabled() and host not in LOOPBACK_HOSTS:
        raise SystemExit(
            f"refusing to start: FM_MOCK_API=1 with non-loopback host {host!r}"
        )

    # Build public_base_url from actual port so Origin allowlist matches the
    # real listening address (not the hardcoded :8765 default).
    public_base_url = os.getenv(
        "FM_PUBLIC_BASE_URL", f"http://127.0.0.1:{port}"
    )

    # Locate project directories relative to this file.
    # run.py lives at floormon/server/run.py → parent.parent = floormon/
    here = Path(__file__).parent.parent
    floors_dir = here / "floors"
    viewer_dir = here / "viewer"

    # Lab scenario and probe interval.
    lab_scenario_path = os.getenv("FM_LAB_SCENARIO", "")
    probe_interval = float(os.getenv("FM_PROBE_INTERVAL_S", "3"))
    # WHY default = probe_interval: the hold window should be ≈ 1 probe cycle so
    # sw-core DOWN + all downstream devices DOWN (cascade) all arrive within one
    # window and produce ONE incident, not N separate ones.
    correlation_window_sec = float(os.getenv("FM_CORRELATION_WINDOW_S", str(probe_interval)))

    # IRC settings.
    irc_host = os.getenv("FM_IRC_HOST", "")
    irc_port = int(os.getenv("FM_IRC_PORT", "6667"))
    irc_pass = _read_irc_password()

    # Sign-in: "demo" (development stub or nobody) or "password" (fm_user).
    auth_mode = os.getenv("FM_AUTH", "demo").strip().lower()
    if auth_mode not in ("demo", "password"):
        raise SystemExit(f"refusing to start: FM_AUTH must be demo or password, not {auth_mode!r}")
    if auth_mode == "password":
        if dev_stub_enabled():
            raise SystemExit("refusing to start: FM_AUTH=password cannot run with "
                             "FM_DEV_STUB_AUTH=1")
        if host not in LOOPBACK_HOSTS:
            raise SystemExit(f"refusing to start: FM_AUTH=password on {host!r} would send "
                             "passwords without HTTPS; use 127.0.0.1")
        if os.getenv("FM_STORE", "memory").strip().lower() != "postgres":
            raise SystemExit("refusing to start: FM_AUTH=password needs FM_STORE=postgres")

    # The staff door on the local network (floormon/lan): off unless turned on, on the
    # Server page or by the start command.
    door: dict = {}                    # its controller, once the server is running
    lan_bind = os.getenv("FM_LAN_BIND", "").strip()
    lan_port = int(os.getenv("FM_LAN_PORT", "8443"))
    if lan_bind:
        from floormon.lan.net import check_bind
        if auth_mode != "password":
            raise SystemExit("refusing to start: FM_LAN_BIND needs FM_AUTH=password")
        try:
            lan_bind = check_bind(lan_bind)
        except ValueError as exc:
            raise SystemExit(f"refusing to start: {exc}") from None

    # Create shared objects.
    store = _make_store()
    accounts = _make_accounts(store) if auth_mode == "password" else None
    bus = Bus()

    # Floors to monitor: FM_MONITOR_FLOORS="rpd/rpd1,rpd/rpd2,rpd/rpd3" (default office1).
    # Rooms/devices/links of all listed floors are merged into one monitored set.
    floor_data = _merge_floors(
        [_load_floor_data(floors_dir, f.strip())
         for f in os.getenv("FM_MONITOR_FLOORS", "office1").split(",") if f.strip()]
    )

    # The user's own floor plans: stored outside the shipped floors (git-ignored),
    # pinged for real.  It shares floor_data so the WebSocket snapshot sees them.
    from floormon.userfloors.monitor import FloorService
    from floormon.userfloors.store import FloorStore
    user_floors_dir = os.getenv("FM_USER_FLOORS_DIR", "") or str(here.parent / "data" / "floors_user")
    user_floors = FloorService(
        FloorStore(Path(user_floors_dir)),
        store=store,
        bus=bus,
        floor_data=floor_data,
        interval_sec=float(os.getenv("FM_PING_INTERVAL_S", "10")),
        correlation_window_sec=correlation_window_sec,
    )

    # AI that draws rooms from a picture.  Opt-in: the picture leaves this machine.
    floor_vision = None
    if os.getenv("FM_FLOOR_AI", "").strip().lower() == "codex":
        from floormon.userfloors.codex_vision import CodexVision
        floor_vision = CodexVision.find()
        if floor_vision is None:
            log.warning("run: FM_FLOOR_AI=codex but the codex CLI was not found")
        else:
            log.info("run: floor pictures can be drawn by %s", floor_vision.name)

    # Create the FastAPI app with full viewer/floors wiring.
    app = create_app(
        store=store,
        bus=bus,
        floor_data=floor_data,
        viewer_dir=str(viewer_dir) if viewer_dir.exists() else None,
        floors_dir=str(floors_dir) if floors_dir.exists() else None,
        floor_allowlist=frozenset({"office1", "rpd1", "rpd2", "rpd3"}),
        building_allowlist=frozenset({"rpd"}),
        public_base_url=public_base_url,
        user_floors=user_floors,
        floor_vision=floor_vision,
        monitoring=True,
        irc_configured=bool(irc_host),
        accounts=accounts,
        lan_url=lambda: door["lan"].url if "lan" in door else "",
        address_book=here.parent / "data" / "devices" / "addresses.json",
        watch_file=here.parent / "data" / "watch" / "checks.json",
        knowledge_file=here.parent / "data" / "kb" / "knowledge.json",
        files_dir=here.parent / "data" / "files",
        auto_file=here.parent / "data" / "auto" / "policy.json",
        profile_file=here.parent / "data" / "profile" / "profiles.json",
        attachments_dir=here.parent / "data" / "attachments",
        insight_file=here.parent / "data" / "insight" / "settings.json",
        ransom_dir=here.parent / "data" / "ransom",
        assets_file=here.parent / "data" / "assets" / "register.json",
        board_file=here.parent / "data" / "staff" / "board.json",
        moves_file=here.parent / "data" / "devices" / "moves.json",
    )

    # Wire startup: start collector runtime and IRC bot inside uvicorn's event loop.
    # WHY add_event_handler with hasattr guard: tests mock create_app to return
    # object() so they can inspect uvicorn.run kwargs; a decorator on a bare object
    # raises AttributeError.  add_event_handler with a guard lets those tests run
    # without caring about startup wiring.
    irc_tasks: list[asyncio.Task] = []

    # E-mail alerts: idle until data/notify/email.json exists (docs/EMAIL_SETUP.md).
    from floormon.notify.mail import EmailNotifier, config_path
    mailer = EmailNotifier(bus, store, config_path(), own_devices=user_floors.device_ids)
    if hasattr(app, "state"):
        app.state.mailer = mailer

    async def _startup() -> None:
        irc_tasks.extend(mailer.start())     # first: it must hear every incident
        await user_floors.start_all()
        # SLA warnings for tickets, to e-mail and the team chat.
        work = getattr(getattr(app, "state", None), "work", None)
        if work is not None:
            from floormon.work.notices import watch_sla
            irc_tasks.append(asyncio.create_task(watch_sla(work, app.state), name="sla-watch"))
        # The daily summary, when an administrator turned it on.
        insight = getattr(app.state, "insight", None) if hasattr(app, "state") else None
        if insight is not None:
            from floormon.insight.service import watch_digest, watch_risks
            from floormon.work.notices import deliver as deliver_notice, has_channel
            irc_tasks.append(asyncio.create_task(watch_digest(
                insight, lambda: has_channel(app.state),
                lambda kind, params: deliver_notice(app.state, kind, params)), name="daily-digest"))
            irc_tasks.append(asyncio.create_task(watch_risks(insight), name="risk-signals"))
        reports = getattr(app.state, "reports", None) if hasattr(app, "state") else None
        if reports is not None:
            from floormon.report.service import watch_report
            from floormon.work.notices import deliver as deliver_report, has_channel as has_report_channel
            irc_tasks.append(asyncio.create_task(watch_report(
                reports, lambda: has_report_channel(app.state),
                lambda kind, params: deliver_report(app.state, kind, params)), name="executive-report"))
        health_watch = getattr(app.state, "health_watch", None) if hasattr(app, "state") else None
        if health_watch is not None:
            from floormon.health.watch import watch_health
            irc_tasks.append(asyncio.create_task(watch_health(health_watch), name="system-health"))
        app.state.tasks = irc_tasks                  # the health check looks at these
        ransom = getattr(app.state, "ransom", None) if hasattr(app, "state") else None
        if ransom is not None:
            from floormon.watch.ransom import watch_ransom
            irc_tasks.append(asyncio.create_task(watch_ransom(ransom), name="ransom-look"))
        # New staff tickets to the AI, when the owner turned that on.
        approval = getattr(app.state, "auto", None) if hasattr(app, "state") else None
        if approval is not None:
            from floormon.work.auto import watch_tickets
            irc_tasks.append(asyncio.create_task(watch_tickets(approval), name="ai-auto-look"))
        # Shared, changed or moved device addresses, to e-mail and the team chat.
        book = getattr(getattr(app, "state", None), "addresses", None)
        if book is not None:
            from floormon.devices.addresses import watch as watch_addresses
            from floormon.work.notices import send as send_notice
            irc_tasks.append(asyncio.create_task(watch_addresses(
                book, lambda kind, params: send_notice(app.state, kind, params)),
                name="address-watch"))
        relocation = getattr(getattr(app, "state", None), "relocation", None)
        if relocation is not None:
            from floormon.devices.relocation.watcher import watch as watch_relocation
            from floormon.work.notices import send as send_relocation_notice
            irc_tasks.append(asyncio.create_task(watch_relocation(
                relocation, tell=lambda kind, params: send_relocation_notice(app.state, kind, params),
                # the address watch told a conflict; a wrong address for the room is the IP plan's to tell, and only when the owner switched it on
                quiet=lambda kind, device_id: kind == "ip_mismatch" or (kind == "ip_conflict" and app.state.addresses.in_conflict(device_id))),
                name="relocation-watch"))
        # Warnings from the IP plan: nothing happens until the owner switches them on.
        ip_watch = getattr(getattr(app, "state", None), "ip_watch", None)
        if ip_watch is not None:
            from floormon.devices.ip_watch import watch as watch_ip_plan
            from floormon.work.notices import has_channel as has_notice_channel, send as send_ip_notice
            irc_tasks.append(asyncio.create_task(watch_ip_plan(
                ip_watch, lambda kind, params: send_ip_notice(app.state, kind, params), lambda: has_notice_channel(app.state)),
                name="ip-plan-watch"))
        # Announced moves: back, or not back in time.
        moves = getattr(getattr(app, "state", None), "moves", None)
        if moves is not None:
            from floormon.devices.moves import watch as watch_moves
            from floormon.work.notices import send as send_move_notice
            irc_tasks.append(asyncio.create_task(watch_moves(
                moves, lambda kind, params: send_move_notice(app.state, kind, params)),
                name="move-watch"))
        # Backups and expiry dates, told the same way.
        watched = getattr(getattr(app, "state", None), "watch", None)
        if watched is not None:
            from floormon.watch.book import watch as watch_checks
            from floormon.work.notices import send as send_check_notice
            irc_tasks.append(asyncio.create_task(watch_checks(
                watched, lambda kind, params: send_check_notice(app.state, kind, params)),
                name="backup-expiry-watch"))
        if accounts is not None and work is not None:
            from floormon.lan.app import create_lan_app
            from floormon.lan.control import Controller
            from floormon.server import ai_config

            def _staff_app(url: str, parts):
                return create_lan_app(
                    repo=accounts.repo, work=work, remote=getattr(app.state, "remote", None),
                    base_url=url, parts=parts, audit=getattr(app.state, "audit", None),
                    state=app.state, board=getattr(app.state, "board", None),
                    location=getattr(app.state, "location", None))

            made = here.parent / "data" / "lan"
            controller = Controller(
                folder=ai_config._secrets_dir() / "lan", publish=made / "vissanix-ca.crt",
                kit=made / "agent-kit", make_app=_staff_app,
                from_command={"address": lan_bind, "port": lan_port} if lan_bind else None)
            app.state.lan = door["lan"] = controller
            app.router.on_shutdown.insert(0, controller.close)
            await controller.start_saved()
        # Start CollectorRuntime from the lab scenario.
        if lab_scenario_path:
            scenario_path = Path(lab_scenario_path)
            if scenario_path.exists():
                from floormon.runtime import CollectorRuntime
                runtime = CollectorRuntime.from_scenario(
                    scenario_path, floor_data, store, bus,
                    correlation_window_sec=correlation_window_sec,
                )
                asyncio.create_task(
                    runtime.run_loop(interval_sec=probe_interval),
                    name="collector-runtime",
                )
                log.info("run: CollectorRuntime started (scenario=%s, interval=%.1fs)",
                         scenario_path.name, probe_interval)
            else:
                log.warning("run: FM_LAB_SCENARIO not found: %s", lab_scenario_path)

        # Start IRC bot when FM_IRC_HOST is configured.
        if irc_host:
            from floormon.irc.bot import IRCBot
            from floormon.runtime import BusBotAdapter

            adapter = BusBotAdapter(bus)
            bot = IRCBot(host=irc_host, port=irc_port, password=irc_pass)
            if hasattr(app, "state"):
                app.state.irc_bot = bot          # for GET /api/v1/notifications
            adapter.on_incident(bot.post_incident)
            # run_forever connects, answers PING and reconnects (FX-89).  The bot
            # keeps its own no-op BusAdapter, so nothing is posted twice.  Alerts
            # raised before the first join are held and sent after it.
            # WHY keep the references: asyncio holds tasks only weakly.
            irc_tasks.append(asyncio.create_task(adapter.start(), name="bus-bot-adapter"))
            irc_tasks.append(asyncio.create_task(bot.run_forever(), name="irc-bot"))
            log.info("run: IRC bot started for %s:%s", irc_host, irc_port)

    # WHY app.router.on_startup not add_event_handler: FastAPI 0.100+ removed
    # add_event_handler (it existed in <0.93).  router.on_startup is the
    # underlying list that Starlette reads during ASGI lifespan startup.
    app.router.on_startup.append(_startup)
    if hasattr(store, "close"):
        app.router.on_shutdown.append(store.close)

    uvicorn.run(_wrap_asgi(app), host=host, port=port, log_level="warning", access_log=False)


def _wrap_asgi(app):
    """Outer layers, outermost first: tunnel gate (optional) -> locality check -> app.

    WHY this order: the gate marks requests it approved; the locality check then
    lets those through and refuses every other forwarded/tunnelled request (FX-92).
    """
    from floormon.server.locality import LocalityMiddleware
    return _maybe_gate(LocalityMiddleware(app))


def _maybe_gate(app):
    """Wrap the app in the tunnel access-key gate when FM_TUNNEL_TOKEN is set.

    WHY at the outermost layer: a tunnel forwards internet traffic to 127.0.0.1, so
    the loopback-only rules for stub login / mock API no longer protect anything —
    every request, WebSocket included, must pass the key check first.
    """
    token = os.getenv("FM_TUNNEL_TOKEN", "")
    if not token:
        return app
    from floormon.server.tunnel_gate import TunnelGateMiddleware, check_token_strength
    try:
        check_token_strength(token)
    except ValueError as exc:
        raise SystemExit(f"refusing to start: {exc}") from exc
    log.warning("run: tunnel gate ON — key required, write requests blocked (read-only demo)")
    return TunnelGateMiddleware(app, token=token)


if __name__ == "__main__":
    main()
