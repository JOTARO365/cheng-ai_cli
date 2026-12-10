"""floormon/runtime.py — Gate B runtime wiring.

Wires together:
  - lab scenario state → SimProbe (tracks manual down/up overrides)
  - collector runner: polls SimProbe for each device, applies 2-consecutive rule
    (engine/rules.py decide_probe_result)
  - analyzer: correlates status changes into incidents (1 incident per cause)
  - bus: routes all events (status_changed + incident_*) to WS hub and IRC bot
  - IRC bot BusAdapter (BusBotAdapter): listens on the bus, posts incidents to #alerts

Also routes T-10/T-11 detector outputs into the bus:
  DetectorEvent  → kind: loop_suspected | flapping | high_loss
  BandwidthEvent → kind: high_bandwidth
Both are wrapped as incident_opened bus events (AF §5.4).

Usage (lab scenario):
    runtime = CollectorRuntime.from_scenario(
        scenario_path, floor_data, store, bus
    )
    await runtime.run_once()

FX-73 fix: the lab state file is re-read on EACH call to run_once via
runner.update_probe_overrides() which diffs the overrides and updates the
*existing* SimProbe in-place.  This preserves timeline indices so scenario
timelines advance correctly across cycles.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Any
from uuid import uuid4

from engine.rules import ACTION_ALERT, ACTION_WAIT, ACTION_LOG, decide_probe_result
from engine.thresholds import Thresholds
from floormon.bus import Bus, Event as BusEvent
from floormon.irc.bot import BusAdapter, IncidentEvent

log = logging.getLogger(__name__)

UTC = timezone.utc


# ---------------------------------------------------------------------------
# BusBotAdapter — wires Bus events to IRCBot
# ---------------------------------------------------------------------------

class BusBotAdapter(BusAdapter):
    """Subscribes to the floormon.Bus and dispatches IncidentEvents to the IRC bot.

    WHY extend BusAdapter instead of using it directly: the base BusAdapter.start()
    is a no-op stub.  This concrete implementation listens on the bus queue and
    converts bus Event payloads to IncidentEvent objects for the bot's callbacks.

    Lifecycle: call start() as an asyncio task; it runs until the bus queue is
    removed (bus unsubscribes on stop).  Call stop() to signal exit.
    """

    def __init__(self, bus: Bus) -> None:
        super().__init__()
        self._bus = bus
        self._queue: asyncio.Queue | None = None
        self._running = False

    async def start(self) -> None:
        """Subscribe to bus and dispatch incident events to registered callbacks."""
        self._queue = self._bus.subscribe()
        self._running = True
        try:
            while self._running:
                try:
                    event: BusEvent = await asyncio.wait_for(
                        self._queue.get(), timeout=1.0
                    )
                except asyncio.TimeoutError:
                    continue
                if event.kind not in (
                    "incident_opened", "incident_updated", "incident_closed"
                ):
                    continue

                p = event.payload
                inc_event = IncidentEvent(
                    kind=event.kind,
                    incident_id=str(p.get("incident_id", "")),
                    summary=str(p.get("summary", "")),
                    status=str(p.get("status", "")),
                    root_device=p.get("root_device"),
                    affected=list(p.get("affected", [])),
                    probable_cause=p.get("probable_cause"),
                    ts=str(p.get("ts", "")),
                )
                try:
                    await self.dispatch(inc_event)
                except Exception:  # noqa: BLE001
                    # One failed delivery must not stop all later alerts (FX-89).
                    log.exception("runtime: incident %s was not delivered",
                                  inc_event.incident_id)
        finally:
            if self._queue is not None:
                self._bus.unsubscribe(self._queue)
                self._queue = None

    async def stop(self) -> None:
        """Signal the loop to stop."""
        self._running = False


# ---------------------------------------------------------------------------
# CollectorRuntime
# ---------------------------------------------------------------------------

class CollectorRuntime:
    """Wires SimProbe → engine rules → Analyzer → Bus.

    Args:
        probe:         SimProbe (or any Probe implementation).
        device_ids:    List of device_ids to probe in each cycle.
        floor_data:    Validated floor.json dict (links used by Analyzer).
        store:         Store compatible with Analyzer (open_incident, etc.).
        bus:           Bus instance; events are published here.
        thresholds:    Thresholds for decide_probe_result.  Defaults to env/defaults.
        runner:        Optional ScenarioRunner; if set, build_probe() is called at
                       the START of each run_once() to pick up fresh lab state.
    """

    def __init__(
        self,
        *,
        probe,  # SimProbe or any Probe
        device_ids: list[str],
        floor_data: dict,
        store: Any,
        bus: Bus,
        thresholds: Thresholds | None = None,
        runner=None,  # ScenarioRunner | None
        correlation_window_sec: float = 0.0,
    ) -> None:
        from floormon.analyzer.engine import Analyzer

        self._device_ids = list(device_ids)
        self._floor_data = floor_data
        self._store = store
        self._bus = bus
        self._thresholds = thresholds or Thresholds.from_env()
        self._runner = runner

        # Base probe — may be replaced per-cycle when runner is set.
        self._probe = probe
        # WHY correlation_window_sec: when > 0 the Analyzer holds DOWN events for
        # one window before deciding root cause, so cascade incidents (sw-core down
        # bringing everything else down) fire as ONE incident not N.  Default 0
        # keeps the old immediate mode so existing tests are unaffected.
        self._analyzer = Analyzer(
            store=store,
            floor_data=floor_data,
            correlation_window_sec=correlation_window_sec,
        )

        # Per-device consecutive failure count (reset to 0 on OK result).
        self._consecutive_fails: dict[str, int] = {}
        # Last known status per device (string: "OK"|"WARN"|"DOWN"|"UNKNOWN").
        self._statuses: dict[str, str] = {}
        # Devices a person said are being moved: their silence opens no incident until the announcement runs out.
        self.moving: Callable[[], set] | None = None
        self._moving_now: set = set()
        self._held: dict[str, dict] = {}          # DOWN events kept back from the Analyzer for such devices

        # Status rows the store refused; written again on the next cycle.
        self._unsaved: dict[str, tuple[str, Any, str]] = {}

    @classmethod
    def from_scenario(
        cls,
        scenario_path: Path,
        floor_data: dict,
        store: Any,
        bus: Bus,
        thresholds: Thresholds | None = None,
        correlation_window_sec: float = 0.0,
    ) -> "CollectorRuntime":
        """Create a runtime from a lab scenario path.

        Reads the scenario and builds an initial SimProbe.  The runner is stored
        so run_once() rebuilds the probe on each call to pick up `lab down/up`.
        """
        from floormon.lab.runner import ScenarioRunner

        runner = ScenarioRunner(scenario_path)
        probe = runner.build_probe()
        device_ids = runner.device_ids
        return cls(
            probe=probe,
            device_ids=device_ids,
            floor_data=floor_data,
            store=store,
            bus=bus,
            thresholds=thresholds,
            runner=runner,
            correlation_window_sec=correlation_window_sec,
        )

    # ── restart recovery ──────────────────────────────────────────────────────

    def restore(self) -> None:
        """Continue from the store after a restart.

        Without this a device that is still down would first report WARN, which
        closes its incident, and then DOWN again, which opens a duplicate.
        Raises when the store cannot be read.
        """
        if self._store is None:
            return
        monitored = set(self._device_ids)
        down: set[str] = set()
        if hasattr(self._store, "list_device_statuses"):
            for row in self._store.list_device_statuses():
                if row.device_id not in monitored:
                    continue
                self._statuses[row.device_id] = row.status
                if row.status == "DOWN":
                    down.add(row.device_id)
                    self._consecutive_fails[row.device_id] = (
                        self._thresholds.probe_down_consecutive_min)
                elif row.status == "WARN":
                    self._consecutive_fails[row.device_id] = 1
        if hasattr(self._store, "list_incidents"):
            self._analyzer.rebuild_cache(down)

    # ── probe cycle ───────────────────────────────────────────────────────────

    async def run_once(self) -> None:
        """One probe cycle for all registered device IDs.

        1. Reload lab state overrides onto the existing probe (preserves timelines).
        2. For each device, probe and apply consecutive-fail rule.
        3. When status changes, emit status_changed + route through Analyzer.
        4. All events (status_changed, incident_*) published to Bus.
        """
        # WHY update_probe_overrides not build_probe: rebuilding a new SimProbe
        # resets timeline indices to 0, so scenario timelines never advance.
        # update_probe_overrides re-reads sim_state.json and applies only the
        # diff to the live probe object.
        if self._runner is not None:
            self._runner.update_probe_overrides(self._probe)

        for device_id, row in list(self._unsaved.items()):
            await self._save_status(device_id, *row)

        self._moving_now: set = set()
        if self.moving is not None:
            try:
                self._moving_now = set(await asyncio.to_thread(self.moving))
            except Exception as exc:  # noqa: BLE001 - cannot tell: warn as usual rather than stay silent
                log.warning("runtime: announced moves unreadable: %s", type(exc).__name__)

        for device_id in self._device_ids:
            await self._probe_device(device_id)

        # An announcement that ran out while the device is still silent: now it is an ordinary outage.
        for device_id in [d for d in self._held if d not in self._moving_now]:
            event = self._held.pop(device_id)
            if self._statuses.get(device_id) == "DOWN" and not await self._analyze(event):
                self._held[device_id] = event

    async def run_loop(
        self,
        interval_sec: float = 30.0,
        *,
        stop_event: asyncio.Event | None = None,
    ) -> None:
        """Run probe cycles on an interval until stop_event is set (or task cancelled).

        After each cycle, calls analyzer.flush() so hold-window incidents are
        emitted when enough correlation time has passed (FX-74).  On cancellation
        or graceful stop, calls flush(force=True) to drain any buffered events.

        Args:
            interval_sec: Seconds between cycles.
            stop_event:   asyncio.Event; set it to stop gracefully.
        """
        restored = False
        try:
            while True:
                if stop_event and stop_event.is_set():
                    break
                try:
                    # Probing before the restore would raise false changes.
                    if not restored:
                        self.restore()
                        restored = True
                    await self.run_once()
                    # Flush Analyzer hold-window (FX-74): emit any incidents whose
                    # correlation window has expired.  In immediate mode (window=0)
                    # flush is a no-op.
                    for ae in self._flush():
                        await self._bus.publish(BusEvent(kind=ae.get("kind", ""), payload=ae))
                except Exception:  # noqa: BLE001 - monitoring outlives a bad cycle
                    log.exception("runtime: probe cycle failed; trying again")
                if stop_event and stop_event.is_set():
                    break
                try:
                    await asyncio.wait_for(
                        asyncio.ensure_future(stop_event.wait() if stop_event else asyncio.sleep(interval_sec)),
                        timeout=interval_sec,
                    )
                except asyncio.TimeoutError:
                    pass
                except asyncio.CancelledError:
                    break
        finally:
            # Drain any buffered incidents on shutdown (FX-74).
            try:
                for ae in self._analyzer.flush(force=True):
                    await self._bus.publish(BusEvent(kind=ae.get("kind", ""), payload=ae))
            except Exception:
                pass

    # ── T-10/T-11 detector routing ────────────────────────────────────────────

    async def route_detector_event(self, evt) -> None:
        """Route a T-10 DetectorEvent into the bus as an incident_opened event.

        The detector produces loop_suspected / flapping / high_loss events (AF §5.4).
        We wrap them in an incident_opened bus event so the WS hub and IRC bot
        see them alongside regular outage incidents.
        """
        from floormon.probes.netcheck.detector import DetectorEvent

        if not isinstance(evt, DetectorEvent):
            log.warning("route_detector_event: unexpected type %s", type(evt))
            return

        affected = list(evt.affected) if evt.affected else (
            [evt.device_id] if evt.device_id else []
        )
        inc_payload = {
            "v": 1,
            "kind": "incident_opened",
            "incident_id": str(uuid4()),
            "root_device": evt.device_id,
            "affected": affected,
            "status": "open",
            "summary": f"{evt.kind}: {affected}",
            "probable_cause": evt.kind,
            "ts": evt.ts.isoformat(),
        }
        await self._bus.publish(BusEvent(kind="incident_opened", payload=inc_payload))

    async def route_bandwidth_event(self, evt) -> None:
        """Route a T-11 BandwidthEvent into the bus as an incident_opened event."""
        from floormon.probes.bandwidth.monitor import BandwidthEvent

        if not isinstance(evt, BandwidthEvent):
            log.warning("route_bandwidth_event: unexpected type %s", type(evt))
            return

        inc_payload = {
            "v": 1,
            "kind": "incident_opened",
            "incident_id": str(uuid4()),
            "root_device": evt.device_id,
            "affected": list(evt.affected) if evt.affected else [evt.device_id],
            "status": "open",
            "summary": (
                f"High bandwidth on {evt.device_id}:{evt.port}"
                + (f" ({evt.util_pct:.1f}%)" if evt.util_pct is not None else "")
            ),
            "probable_cause": "high_bandwidth",
            "ts": evt.ts.isoformat(),
        }
        await self._bus.publish(BusEvent(kind="incident_opened", payload=inc_payload))

    # ── private helpers ───────────────────────────────────────────────────────

    def _flush(self) -> list[dict]:
        """analyzer.flush() that keeps the held events when the store fails."""
        state = self._analyzer.checkpoint()
        try:
            return self._analyzer.flush()
        except Exception:
            self._analyzer.restore(state)
            raise

    async def _save_status(self, device_id: str, status: str, since: Any, detail: str) -> None:
        """Persist one status (FX-75); remember it for a retry if the store fails.

        WHY asyncio.to_thread: PgStore is sync; in-memory stores are fast enough
        that thread overhead is negligible.
        """
        if self._store is None or not hasattr(self._store, "upsert_device_status"):
            return
        try:
            await asyncio.to_thread(
                self._store.upsert_device_status, device_id, status, since, detail)
        except Exception as exc:
            self._unsaved[device_id] = (status, since, detail)
            log.warning("runtime: upsert_device_status failed for %s: %s", device_id, exc)
        else:
            self._unsaved.pop(device_id, None)

    async def _probe_device(self, device_id: str) -> None:
        """Probe one device; emit events on status change."""
        result = self._probe.check(device_id)

        # Update consecutive-fail counter.
        if result.ok:
            self._consecutive_fails[device_id] = 0
        else:
            self._consecutive_fails[device_id] = (
                self._consecutive_fails.get(device_id, 0) + 1
            )

        fails = self._consecutive_fails[device_id]
        decision = decide_probe_result(fails, self._thresholds)

        # Map Decision → status string.
        if decision.severity == "critical" and decision.action == ACTION_ALERT:
            new_status = "DOWN"
        elif decision.severity == "warning":
            new_status = "WARN"
        elif decision.action == ACTION_WAIT:
            new_status = "UNKNOWN"
        else:
            new_status = "OK"
        if self._is_inconclusive(device_id, result):
            new_status = "UNKNOWN"

        old_status = self._statuses.get(device_id, "UNKNOWN")
        if old_status == new_status:
            return  # No change — no event.

        self._statuses[device_id] = new_status
        room_id = self._get_room_id(device_id)
        ts_str = result.ts.isoformat()

        # Build status_changed event (AF §5.4).
        status_event: dict = {
            "v": 1,
            "kind": "status_changed",
            "device_id": device_id,
            "room_id": room_id,
            "old": old_status,
            "new": new_status,
            "since": ts_str,
            "detail": result.detail,
        }

        # Persist status to store for snapshot/late-joiner correctness (FX-75).
        await self._save_status(device_id, new_status, result.ts, result.detail)

        # Publish status_changed to WS hub subscribers (wire format: string since).
        await self._bus.publish(BusEvent(kind="status_changed", payload=status_event))

        # Route through Analyzer — it expects a datetime for 'since', not a string.
        # WHY separate dict: the wire-format event carries since as ISO string; the
        # analyzer type annotation is `datetime` and calls .isoformat() internally.
        analyzer_event = {**status_event, "since": result.ts}
        self._held.pop(device_id, None)
        if new_status == "DOWN" and device_id in self._moving_now:
            self._held[device_id] = analyzer_event
            return
        if not await self._analyze(analyzer_event):
            self._statuses[device_id] = old_status

    async def _analyze(self, analyzer_event: dict) -> bool:
        """Route one change through the Analyzer; False when it could not be recorded."""
        state = self._analyzer.checkpoint()
        try:
            analyzer_events = self._analyzer.process_status_changed(analyzer_event)
        except Exception as exc:  # noqa: BLE001 - e.g. the database is unreachable
            # Forget this change so the next cycle detects and handles it again.
            self._analyzer.restore(state)
            log.warning("runtime: could not record the change of %s: %s", analyzer_event["device_id"], exc)
            return False
        for ae in analyzer_events:
            await self._bus.publish(BusEvent(kind=ae.get("kind", ""), payload=ae))
        return True

    def _is_inconclusive(self, device_id: str, result: Any) -> bool:
        """True when a probe result says nothing about the device's health."""
        return False

    def _get_room_id(self, device_id: str) -> str | None:
        for dev in self._floor_data.get("devices", []):
            if dev.get("id") == device_id:
                return dev.get("room")
        return None
