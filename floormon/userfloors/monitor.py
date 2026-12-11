"""Check the real devices of the saved floors and feed the live status stream."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any

from floormon.probes.arp import arp_alive
from floormon.probes.base import ProbeResult
from floormon.probes.real import RealProbe
from floormon.runtime import CollectorRuntime
from floormon.userfloors.model import Plan, PlanError
from floormon.userfloors.store import FloorStore

log = logging.getLogger(__name__)


def lan_probe(ip: str) -> RealProbe:
    """Ping, then ARP for devices on this network that ignore ping."""
    return RealProbe(ip, arp=arp_alive)


class PlanProbe:
    """Checks every device that has an address, all at once, once per cycle.

    check() only reads the cached answers, so the event loop never blocks on ping.
    """

    def __init__(self, plan: Plan, probe_factory=lan_probe) -> None:
        self._probes = {
            d["id"]: probe_factory(d["ip"]) for d in plan.data["devices"] if d["ip"]
        }
        self._results: dict[str, ProbeResult] = {}

    async def refresh(self) -> None:
        ids = list(self._probes)
        results = await asyncio.gather(
            *(asyncio.to_thread(self._probes[i].check, i) for i in ids))
        self._results = dict(zip(ids, results))

    def check(self, device_id: str) -> ProbeResult:
        result = self._results.get(device_id)
        if result is None:
            return ProbeResult(ok=False, detail="no IP address set",
                               ts=datetime.now(timezone.utc))
        return result


class PlanRuntime(CollectorRuntime):
    """CollectorRuntime for one saved floor.

    A device with no address, or one that sleeps when idle, shows UNKNOWN when it
    does not answer.  It never raises an incident.
    """

    def __init__(self, plan: Plan, *, probe: PlanProbe, **kwargs: Any) -> None:
        super().__init__(probe=probe, device_ids=plan.device_ids, **kwargs)
        self._quiet = {
            d["id"] for d in plan.data["devices"] if d["sleeps"] or not d["ip"]
        }

    async def run_once(self) -> None:
        await self._probe.refresh()
        await super().run_once()

    def _is_inconclusive(self, device_id: str, result: ProbeResult) -> bool:
        return not result.ok and device_id in self._quiet


class FloorService:
    """Owns the saved floors and one monitoring task per floor.

    floor_data is the server's shared "monitored floors" dict (used for the
    WebSocket snapshot); this service adds and removes its floors' entries.
    """

    def __init__(
        self,
        files: FloorStore,
        *,
        store: Any,
        bus: Any,
        floor_data: dict,
        interval_sec: float = 10.0,
        correlation_window_sec: float = 0.0,
        probe_factory=lan_probe,
    ) -> None:
        self.files = files
        self._store = store
        self._bus = bus
        self._floor_data = floor_data
        self._interval = interval_sec
        self._window = correlation_window_sec
        self._probe_factory = probe_factory
        for key in ("rooms", "devices", "links"):
            floor_data.setdefault(key, [])
        # Ids of the shipped floors: a saved floor must not reuse them.
        self._reserved = {d.get("id") for d in floor_data["devices"]}
        self._added: dict[str, dict] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        self.on_removed = None                          # called with the ids of devices a person took off a floor
        self.moving = None                              # the ids of devices a person said are being moved
        self._lock = asyncio.Lock()

    def device_ids(self) -> set[str]:
        """Ids of the devices on the user's floors that are being monitored."""
        return {d["id"] for floor in list(self._added.values()) for d in floor["devices"]}

    # ── lifecycle ───────────────────────────────────────────────────────────

    async def start_all(self) -> None:
        async with self._lock:
            for floor_id in self.files.ids():
                try:
                    plan = self.files.load(floor_id)
                    self._check_ids(plan, floor_id)
                    self._start(floor_id, plan)
                except (PlanError, OSError, ValueError) as exc:
                    log.error("userfloors: %s not monitored: %s", floor_id, exc)

    async def stop_all(self) -> None:
        async with self._lock:
            for floor_id in list(self._tasks):
                await self._stop(floor_id)

    # ── changes ─────────────────────────────────────────────────────────────

    async def create(self, plan: Plan) -> str:
        async with self._lock:
            floor_id = self.files.new_id()
            self._check_ids(plan, floor_id)
            self.files.save(floor_id, plan)
            self._start(floor_id, plan)
            return floor_id

    async def update(self, floor_id: str, plan: Plan, *, keep_mac: bool = False) -> None:
        async with self._lock:
            self.files.path(floor_id)   # KeyError if unknown
            self._check_ids(plan, floor_id)
            before = self._ids_on(floor_id)
            self.files.save(floor_id, plan)
            await self._stop(floor_id)
            self._start(floor_id, plan)
            await self._removed(before - set(plan.device_ids), keep_mac)

    async def delete(self, floor_id: str, *, keep_mac: bool = False) -> None:
        async with self._lock:
            self.files.path(floor_id)
            before = self._ids_on(floor_id)
            await self._stop(floor_id)
            self.files.delete(floor_id)
            await self._removed(before, keep_mac)

    # ── internals ───────────────────────────────────────────────────────────

    def _ids_on(self, floor_id: str) -> set[str]:
        try:
            return set(self.files.load(floor_id).device_ids)
        except (PlanError, OSError, ValueError):
            return set()                                # unreadable: nothing can be said to have been removed

    async def _removed(self, device_ids: set[str], keep_mac: bool = False) -> None:
        if self.on_removed is None or not device_ids:
            return
        try:
            await asyncio.to_thread(self.on_removed, device_ids, **({"keep_mac": True} if keep_mac else {}))
        except Exception:  # noqa: BLE001 - the floor is saved; forgetting must not fail the request
            log.exception("userfloors: removed devices could not be forgotten")

    def _check_ids(self, plan: Plan, floor_id: str) -> None:
        taken = set(self._reserved)
        for other in self.files.ids():
            if other != floor_id:
                try:
                    taken.update(self.files.load(other).device_ids)
                except PlanError:
                    continue
        clashes = sorted(taken.intersection(plan.device_ids))
        if clashes:
            raise PlanError(
                [f"device '{c}': id is already used on another floor" for c in clashes])

    def _start(self, floor_id: str, plan: Plan) -> None:
        floor = self.files.floor_data(floor_id)
        self._added[floor_id] = floor
        for key in ("rooms", "devices", "links"):
            self._floor_data[key].extend(floor.get(key, []))
        runtime = PlanRuntime(
            plan,
            probe=PlanProbe(plan, self._probe_factory),
            floor_data=floor,
            store=self._store,
            bus=self._bus,
            correlation_window_sec=self._window,
        )
        runtime.moving = lambda: self.moving() if self.moving is not None else set()       # set later by the app, so asked each time
        self._tasks[floor_id] = asyncio.create_task(
            runtime.run_loop(interval_sec=self._interval), name=f"userfloor-{floor_id}")

    async def _stop(self, floor_id: str) -> None:
        task = self._tasks.pop(floor_id, None)
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        floor = self._added.pop(floor_id, None)
        if floor is None:
            return
        for key in ("rooms", "devices", "links"):
            gone = {id(item) for item in floor.get(key, [])}
            self._floor_data[key][:] = [i for i in self._floor_data[key] if id(i) not in gone]
        self._forget({d["id"] for d in floor.get("devices", [])})

    def _forget(self, device_ids: set[str]) -> None:
        """Drop statuses and close incidents that belong to removed devices."""
        if hasattr(self._store, "delete_device_status"):
            for device_id in device_ids:
                self._store.delete_device_status(device_id)
        if hasattr(self._store, "list_incidents"):
            for state in ("open", "acknowledged"):
                for incident in self._store.list_incidents(status=state):
                    if device_ids.intersection(incident.affected):
                        self._store.update_incident(incident.incident_id, status="closed")
