"""floormon/analyzer/engine.py — Incident correlator (AF §5.32, §6.1, T-07, FX-74).

Responsibilities:
- Receive status_changed and device_lost events.
- Use floor.json `links` to identify root_device when a switch/upstream device
  goes DOWN (link-based incident grouping).
- Open exactly ONE incident per cause (not per device — A-84/FX-41).
- Suppress DOWN alerts for devices in `moving` state (AF §5.32).
- Merge device_lost + existing DOWN into a single incident (no duplicate).
- Room-level aggregation: when >= room_down_threshold fraction of devices in a
  room go DOWN, open ONE room-level incident instead of per-device alerts.
  Link-based grouping (switch→children) takes priority: if all DOWN devices
  already share ONE link-based incident, skip the room incident.

Order-independence (FX-74):
  When ``correlation_window_sec > 0`` (hold-window mode), DOWN events are
  buffered.  ``flush()`` processes them as a batch in topology order:
  upstream (link-parent) devices first, then remaining devices grouped by room.
  This guarantees exactly ONE incident_opened per real outage regardless of
  the order that probes return.

  When ``correlation_window_sec == 0`` (immediate mode, default), events are
  processed individually as before — results depend on probe order.  Immediate
  mode is kept for backward-compatibility with existing tests that call
  ``process_status_changed`` directly and check the returned events.

  WHY two modes: the runtime (runtime.py, FX-73) will be updated to call
  ``flush()`` after each probe cycle; until then, immediate mode preserves the
  behaviour that existing tests assert.

Bug fix (FX-74): ``_check_room_incident`` now emits an explicit
``incident_closed`` event for every provisional per-device incident that is
superseded by the room-level incident (previously closed silently).

The Analyzer is SYNCHRONOUS (runs inside asyncio.to_thread for the control plane).
WHY events returned, not published directly: the analyzer is a pure-ish transform
(state → events) so it can be tested without a live bus or event loop.
"""
from __future__ import annotations

import logging
import math
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Collection, NamedTuple
from uuid import UUID

from engine.rules import find_root_device

log = logging.getLogger(__name__)

UTC = timezone.utc

# Default fraction of room devices that must be DOWN to trigger a room-level incident.
# 1.0 = all devices; 0.5 = half or more.
_DEFAULT_ROOM_THRESHOLD = 1.0


def _build_downstream_map(links: list[dict]) -> dict[str, list[str]]:
    """Return {upstream: [direct_downstream, ...]} from floor.json links list."""
    result: dict[str, list[str]] = defaultdict(list)
    for edge in links:
        src = edge.get("from")
        dst = edge.get("to")
        if src and dst:
            result[src].append(dst)
    return dict(result)


def _all_downstream(root: str, downstream_map: dict[str, list[str]]) -> list[str]:
    """BFS to collect root + all transitively downstream devices."""
    visited: list[str] = []
    queue = [root]
    seen: set[str] = set()
    while queue:
        node = queue.pop(0)
        if node in seen:
            continue
        seen.add(node)
        visited.append(node)
        queue.extend(downstream_map.get(node, []))
    return visited


def _build_room_map(devices: list[dict]) -> tuple[dict[str, list[str]], dict[str, str]]:
    """Return ({room_id: [device_id,...]}, {device_id: room_id}) from floor.json devices."""
    room_members: dict[str, list[str]] = defaultdict(list)
    device_room: dict[str, str] = {}
    for dev in devices:
        dev_id = dev.get("id")
        room = dev.get("room")
        if dev_id and room:
            room_members[room].append(dev_id)
            device_room[dev_id] = room
    return dict(room_members), device_room


class _PendingDown(NamedTuple):
    """A DOWN event buffered during the correlation hold window."""
    device_id: str
    since: datetime
    detail: str
    received_at: datetime


class Analyzer:
    """Correlates probe/event signals into incidents.

    Args:
        store:              PgStore instance (sync; call via asyncio.to_thread from async).
        floor_data:         Parsed floor.json dict (must pass ``validate_floor`` first).
        moving_devices:     Device IDs currently in a moving/relocating state.
                            T-90 owns the state machine; T-07 owns the analyzer.
        room_down_threshold: Fraction of room devices that must be DOWN to trigger a
                             room-level incident (default 1.0 = all devices).
        correlation_window_sec:
                            Seconds to hold DOWN events before processing them as a
                            batch.  0 (default) = immediate mode (backward-compat).
                            > 0 = hold-window mode; call ``flush()`` to drain.
        clock:              Callable[[], datetime] returning current UTC time.
                            Injectable for tests; defaults to datetime.now(UTC).
    """

    def __init__(
        self,
        store: Any,
        floor_data: dict,
        moving_devices: set[str] | None = None,
        room_down_threshold: float = _DEFAULT_ROOM_THRESHOLD,
        correlation_window_sec: float = 0.0,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._store = store
        self._links: list[dict] = floor_data.get("links", [])
        self._downstream = _build_downstream_map(self._links)
        self._moving: set[str] = set(moving_devices or [])
        self._room_down_threshold = room_down_threshold
        self._correlation_window_sec = correlation_window_sec
        self._clock: Callable[[], datetime] = clock or (lambda: datetime.now(UTC))

        # Build room maps from floor.json devices[].room
        devices: list[dict] = floor_data.get("devices", [])
        self._room_members, self._device_room = _build_room_map(devices)

        # device_id -> open incident_id (in-memory cache; rebuilt from DB on startup).
        # Maps ALL affected devices (including topology-only downstream) for dedup.
        self._device_incident: dict[str, UUID] = {}

        # device_id -> incident_id: devices that ACTUALLY sent a DOWN probe event.
        # Only these devices count toward keeping an incident open (FX-82).
        # Topology-only affected devices are in _device_incident but NOT here.
        self._actually_down: dict[str, UUID] = {}

        # room_id -> open room-level incident_id.
        self._room_incident: dict[str, UUID] = {}

        # Pending DOWN events (hold-window mode only).
        self._pending: list[_PendingDown] = []

    # -- moving device registry -----------------------------------------------

    def mark_moving(self, device_id: str) -> None:
        """Register device as moving; suppress future DOWN alerts until cleared."""
        self._moving.add(device_id)

    def clear_moving(self, device_id: str) -> None:
        """Clear moving state; device is back to normal monitoring."""
        self._moving.discard(device_id)

    # -- cache rebuild (called at startup) ------------------------------------

    def checkpoint(self) -> tuple:
        """Copy of the in-memory state, for restore() when a store call fails."""
        return (dict(self._device_incident), dict(self._actually_down),
                dict(self._room_incident), list(self._pending))

    def restore(self, state: tuple) -> None:
        """Go back to a checkpoint() so the same input can be processed again."""
        self._device_incident, self._actually_down, self._room_incident = (
            dict(state[0]), dict(state[1]), dict(state[2]))
        self._pending = list(state[3])

    def rebuild_cache(self, down_devices: Collection[str] = ()) -> None:
        """Reload device->incident mapping from open incidents in the store.

        *down_devices* are devices last stored as DOWN: inside their open
        incident they count as actually down, so it stays open until they recover.

        FX-82: _device_incident maps ALL affected (topology + actually-DOWN) for
        dedup.  _actually_down maps only devices that actually sent DOWN probes:
        for room incidents that is all affected; for link-based / standalone that
        is only the root_device_id (best-effort — we cannot know which downstream
        actually probed DOWN before the restart).
        """
        self._device_incident.clear()
        self._actually_down.clear()
        self._room_incident.clear()
        active = [i for state in ("open", "acknowledged")
                  for i in self._store.list_incidents(status=state)]
        for inc in active:
            rid = inc.root_device_id
            if rid and rid in self._room_members:
                # Room incident: all affected devices were actually DOWN.
                for dev in inc.affected:
                    self._device_incident[dev] = inc.incident_id
                    self._actually_down[dev] = inc.incident_id
                self._room_incident[rid] = inc.incident_id
            else:
                # Link-based or standalone: map all affected for dedup,
                # but only root is known to have actually probed DOWN.
                for dev in inc.affected:
                    self._device_incident[dev] = inc.incident_id
                if rid:
                    self._actually_down[rid] = inc.incident_id
                for dev in inc.affected:
                    if dev in down_devices:
                        self._actually_down[dev] = inc.incident_id

    def _forget_closed(self) -> None:
        """Drop mappings to incidents closed outside the analyzer (by a person).

        Without this the devices of such an incident would stay "already
        reported" and a later failure would raise no alert.
        """
        ids = set(self._device_incident.values()) | set(self._room_incident.values())
        gone = set()
        for incident_id in ids:
            incident = self._store.get_incident(incident_id)
            if incident is not None and incident.status == "closed":
                gone.add(incident_id)
        if not gone:
            return
        for table in (self._device_incident, self._actually_down, self._room_incident):
            for key in [k for k, v in table.items() if v in gone]:
                del table[key]

    # -- event processing -----------------------------------------------------

    def process_status_changed(self, event: dict) -> list[dict]:
        """Handle a status_changed event (AF §5.4).

        Returns a list of outgoing events to publish to the bus.
        event fields: device_id, room_id, old, new, since, detail

        In hold-window mode (correlation_window_sec > 0) DOWN events are buffered
        and an empty list is returned; call ``flush()`` to drain and get events.
        """
        device_id: str = event["device_id"]
        new_status: str = event.get("new", "")
        since: datetime = event.get("since") or self._clock()
        detail: str = event.get("detail", "")

        if new_status == "DOWN":
            if self._correlation_window_sec > 0:
                # Buffer for batch processing; return nothing until flush().
                self._pending.append(_PendingDown(
                    device_id=device_id,
                    since=since,
                    detail=detail,
                    received_at=self._clock(),
                ))
                return []
            return self._handle_down(device_id, since, detail)
        if new_status in ("OK", "WARN"):
            return self._handle_recovery(device_id, new_status, since)
        return []

    def process_device_lost(self, event: dict) -> list[dict]:
        """Handle a device_lost event (AF §5.4).

        Merge with existing DOWN incident, or open a new one.
        T-90 signals this; T-07 (analyzer) decides the incident (A-84/FX-41).
        """
        device_id: str = event["device_id"]
        since: datetime = event.get("since") or self._clock()
        summary = event.get("summary") or f"Device lost: {device_id}"

        self._forget_closed()
        existing = self._device_incident.get(device_id)
        if existing:
            self._store.update_incident(
                existing, summary=f"{summary} (device confirmed lost)"
            )
            return [{
                "v": 1,
                "kind": "incident_updated",
                "incident_id": str(existing),
                "device_id": device_id,
                "summary": summary,
                "ts": since.isoformat(),
            }]

        return self._open_incident(
            root_device=device_id,
            affected=[device_id],
            summary=summary,
            probable_cause="device_lost",
            since=since,
        )

    # -- hold-window flush ----------------------------------------------------

    def flush(self, *, force: bool = False) -> list[dict]:
        """Process pending DOWN events whose hold window has expired.

        Args:
            force: If True, process ALL pending events regardless of window.
                   Use in tests after advancing the injectable clock past the
                   window, or to drain the buffer immediately.

        Returns list of outgoing events to publish.

        WHY batch topology ordering: upstream devices (those with children in
        floor.json ``links``) are processed first.  By the time a downstream
        device is processed, its upstream is already in ``_device_incident`` →
        it is absorbed into the upstream incident rather than opening a new one.
        This guarantees probe-order independence within a single flush window.
        """
        now = self._clock()
        if force:
            to_process = list(self._pending)
            self._pending.clear()
        else:
            window_delta = timedelta(seconds=self._correlation_window_sec)
            to_process = [
                p for p in self._pending
                if p.received_at + window_delta <= now
            ]
            self._pending = [
                p for p in self._pending
                if p.received_at + window_delta > now
            ]

        if to_process:
            self._forget_closed()

        if not to_process:
            return []

        return self._process_batch(to_process)

    # -- private helpers ------------------------------------------------------

    def _process_batch(self, batch: list[_PendingDown]) -> list[dict]:
        """Process a batch of pending DOWN events in topology order.

        Phase 1: upstream (link-parent) devices — open one incident covering
                 root + all transitively downstream devices.
        Phase 2: remaining devices not absorbed in phase 1 — group by room;
                 if threshold met, open one room incident; else per-device.
        Phase 3: standalone devices with no room affiliation.
        """
        all_events: list[dict] = []

        # Remove devices already covered or suppressed.
        to_process = {
            p.device_id: p
            for p in batch
            if p.device_id not in self._moving
            and p.device_id not in self._device_incident
        }

        if not to_process:
            return []

        # Phase 1: upstream devices (link-parents) first.
        for device_id, p in list(to_process.items()):
            if device_id not in self._downstream:
                continue
            if device_id in self._device_incident:
                continue  # Already absorbed by an earlier upstream in this batch.
            affected = _all_downstream(device_id, self._downstream)
            summary = (
                f"Upstream device {device_id} DOWN — "
                f"{len(affected) - 1} downstream device(s) affected"
            )
            events = self._open_incident(
                root_device=device_id,
                affected=affected,
                summary=summary,
                probable_cause=f"upstream_{device_id}_down",
                since=p.since,
            )
            all_events.extend(events)
            # FX-82: downstream devices that ARE in this batch also actually probed
            # DOWN (they sent their own events).  Mark them so recovery counts them.
            if events:
                batch_inc_id = UUID(events[0]["incident_id"])
                for d in affected:
                    if d in to_process:
                        self._actually_down[d] = batch_inc_id

        # Phase 2 & 3: devices not yet absorbed by upstream incidents.
        remaining = {
            device_id: p
            for device_id, p in to_process.items()
            if device_id not in self._downstream
            and device_id not in self._device_incident
        }

        if not remaining:
            return all_events

        # Group remaining by room.
        by_room: dict[str, list[tuple[str, _PendingDown]]] = defaultdict(list)
        no_room: list[tuple[str, _PendingDown]] = []
        for device_id, p in remaining.items():
            room = self._device_room.get(device_id)
            if room:
                by_room[room].append((device_id, p))
            else:
                no_room.append((device_id, p))

        for room_id, room_pending in by_room.items():
            all_room_members = self._room_members.get(room_id, [])
            if len(all_room_members) <= 1:
                # Single-device room → standalone.
                no_room.extend(room_pending)
                continue

            # Count DOWN in room: existing cache + this batch.
            already_down = [d for d in all_room_members if d in self._device_incident]
            batch_down = [d for d, _ in room_pending]
            # Ordered, deduped: existing first, then batch.
            seen: set[str] = set()
            all_down: list[str] = []
            for d in already_down + batch_down:
                if d not in seen:
                    seen.add(d)
                    all_down.append(d)

            threshold_count = max(1, math.ceil(len(all_room_members) * self._room_down_threshold))

            if len(all_down) < threshold_count:
                # Threshold not met → standalone.
                no_room.extend(room_pending)
                continue

            # Already in a room incident?
            if room_id in self._room_incident:
                for device_id, _p in room_pending:
                    self._device_incident[device_id] = self._room_incident[room_id]
                continue

            # Check if all DOWN members already share one link-based incident.
            existing_ids = {self._device_incident[d] for d in already_down}
            if len(existing_ids) == 1:
                inc_id = next(iter(existing_ids))
                inc = self._store.get_incident(inc_id)
                if inc and inc.root_device_id in self._downstream:
                    # Absorbed by link-based incident.
                    for device_id, _p in room_pending:
                        self._device_incident[device_id] = inc_id
                    continue

            # Open room-level incident using earliest `since` from batch.
            since = min(p.since for _, p in room_pending)

            # FX-74: close any provisional per-device incidents for already_down
            # devices (opened in an earlier flush window) with explicit events.
            seen_prov_ids: set[UUID] = set()
            room_events_local: list[dict] = []
            for dev in already_down:
                old_inc = self._device_incident.get(dev)
                if old_inc is not None and old_inc not in seen_prov_ids:
                    seen_prov_ids.add(old_inc)
                    self._store.update_incident(old_inc, status="closed")
                    room_events_local.append({
                        "v": 1,
                        "kind": "incident_closed",
                        "incident_id": str(old_inc),
                        "ts": since.isoformat(),
                        "reason": f"superseded by room {room_id} incident",
                    })
            # Clear mappings for closed provisionals.
            for dev in list(self._device_incident.keys()):
                if self._device_incident[dev] in seen_prov_ids:
                    del self._device_incident[dev]
            for dev in list(self._actually_down.keys()):
                if self._actually_down[dev] in seen_prov_ids:
                    del self._actually_down[dev]

            summary = f"Room {room_id}: {len(all_down)} of {len(all_room_members)} device(s) DOWN"
            inc_id = self._store.open_incident(
                summary=summary,
                affected=list(all_down),
                root_device_id=room_id,
                probable_cause="room_outage",
            )
            self._room_incident[room_id] = inc_id
            for dev in all_down:
                self._device_incident[dev] = inc_id
                # All batch-room devices actually probed DOWN.
                self._actually_down[dev] = inc_id
            all_events.extend(room_events_local)
            all_events.append({
                "v": 1,
                "kind": "incident_opened",
                "incident_id": str(inc_id),
                "root_device": room_id,
                "affected": list(all_down),
                "status": "open",
                "summary": summary,
                "probable_cause": "room_outage",
                "ts": since.isoformat(),
            })

        # Phase 3: standalone devices (no room or below threshold).
        for device_id, p in no_room:
            if device_id in self._device_incident:
                continue
            summary = f"Device {device_id} is DOWN"
            if p.detail:
                summary += f": {p.detail}"
            events = self._open_incident(
                root_device=device_id,
                affected=[device_id],
                summary=summary,
                probable_cause=p.detail or "probe_failure",
                since=p.since,
            )
            all_events.extend(events)

        return all_events

    def _handle_down(
        self, device_id: str, since: datetime, detail: str
    ) -> list[dict]:
        # 1. Suppress DOWN alert for moving devices (AF §5.32).
        if device_id in self._moving:
            log.debug("analyzer: suppress DOWN for moving device %s", device_id)
            return []

        self._forget_closed()

        # 2. Dedup: already confirmed DOWN (own probe) in an open incident.
        # NOTE: check _actually_down not _device_incident — topology-only devices
        # are in _device_incident but have not yet sent their own DOWN probe, so they
        # must proceed to step 3/4 to be marked as actually DOWN.
        if device_id in self._actually_down:
            return []

        # 3. Link-based grouping: this device is upstream (has children in links).
        children = self._downstream.get(device_id, [])
        if children:
            # 3a. If a parent upstream is already in an open incident (e.g. sw1 → sw2 → pc
            #     where sw1 went DOWN first), absorb this device into that incident instead
            #     of opening a new one.  Mark it as actually DOWN so recovery counts it.
            upstream_root = find_root_device(device_id, self._links)
            if upstream_root and upstream_root in self._device_incident:
                parent_inc_id = self._device_incident[upstream_root]
                parent_inc = self._store.get_incident(parent_inc_id)
                if parent_inc:
                    self._actually_down[device_id] = parent_inc_id
                return []

            # 3b. No parent incident — this is the root upstream. Open new incident.
            affected = _all_downstream(device_id, self._downstream)
            summary = (
                f"Upstream device {device_id} DOWN — "
                f"{len(affected) - 1} downstream device(s) affected"
            )
            return self._open_incident(
                root_device=device_id,
                affected=affected,
                summary=summary,
                probable_cause=f"upstream_{device_id}_down",
                since=since,
            )

        # 4. This device is downstream of an already-DOWN upstream.
        upstream = find_root_device(device_id, self._links)
        if upstream and upstream in self._device_incident:
            inc_id = self._device_incident[upstream]
            inc = self._store.get_incident(inc_id)
            if inc and device_id not in inc.affected:
                new_affected = inc.affected + [device_id]
                self._store.update_incident(
                    inc_id,
                    summary=(
                        f"Upstream device {upstream} DOWN — "
                        f"{len(new_affected) - 1} downstream device(s) affected"
                    ),
                )
                self._device_incident[device_id] = inc_id
                # FX-82: device sent its own DOWN probe, so it actually is DOWN.
                self._actually_down[device_id] = inc_id
                return [{
                    "v": 1,
                    "kind": "incident_updated",
                    "incident_id": str(inc_id),
                    "affected": new_affected,
                    "ts": since.isoformat(),
                }]
            elif inc:
                self._device_incident[device_id] = inc_id
                # FX-82: device sent its own DOWN probe — mark as actually DOWN.
                self._actually_down[device_id] = inc_id
            return []

        # 5. Room-level incident check.
        room_events = self._check_room_incident(device_id, since)
        if room_events is not None:
            return room_events

        # 6. Standalone per-device incident.
        summary = f"Device {device_id} is DOWN"
        if detail:
            summary += f": {detail}"
        return self._open_incident(
            root_device=device_id,
            affected=[device_id],
            summary=summary,
            probable_cause=detail or "probe_failure",
            since=since,
        )

    def _check_room_incident(
        self, device_id: str, since: datetime
    ) -> list[dict] | None:
        """Check if device_id going DOWN triggers a room-level incident.

        Returns:
          list of events if room threshold is reached (may be empty if already grouped).
          None if no room or threshold not reached (caller falls through to per-device).

        WHY None vs []: None = "not applicable; open per-device incident".
                        []   = "threshold reached but already covered; do nothing extra".

        FX-74 fix: provisional per-device incidents superseded by the room incident
        are now closed with an explicit ``incident_closed`` event instead of silently.
        """
        room_id = self._device_room.get(device_id)
        if not room_id:
            return None

        members = self._room_members.get(room_id, [])
        if not members:
            return None

        # A single-device room cannot have a "room outage" — treat as per-device.
        # WHY: "room outage" means multiple devices in one room go DOWN without a
        # shared upstream cause.  With only one member that's just a device failure.
        if len(members) <= 1:
            return None

        # Belt-and-suspenders: upstream (link-root) devices take the link-based
        # path in _handle_down step 3.  If we somehow reach here for one, skip.
        # WHY: rule is "link-based grouping takes STRICT priority" (AF §5.32).
        if device_id in self._downstream:
            return None

        # Count DOWN members including this device (not yet in _device_incident).
        down_members = [d for d in members if d in self._device_incident]
        if device_id not in down_members:
            down_members = down_members + [device_id]

        # Ceiling ensures e.g. threshold=0.5 of 2 devices → 1 device triggers.
        threshold_count = max(1, math.ceil(len(members) * self._room_down_threshold))
        if len(down_members) < threshold_count:
            return None  # Threshold not met; caller opens per-device incident.

        # Already have a room-level incident for this room?
        if room_id in self._room_incident:
            room_inc_id = self._room_incident[room_id]
            self._device_incident[device_id] = room_inc_id
            # Device actually probed DOWN — mark it.
            self._actually_down[device_id] = room_inc_id
            return []

        # Check if all DOWN members already share ONE LINK-BASED incident.
        # WHY: if sw-core DOWN covers all room devices via a single link incident,
        # a room incident would duplicate it.  BUT per-device incidents (root has no
        # children) should be merged into a room incident, so we check the root.
        existing_ids = {
            self._device_incident[d] for d in down_members if d in self._device_incident
        }
        if len(existing_ids) == 1:
            inc_id = next(iter(existing_ids))
            inc = self._store.get_incident(inc_id)
            if inc and inc.root_device_id in self._downstream:
                # Link-based incident covers all — no need for room incident.
                self._device_incident[device_id] = inc_id
                # Device actually probed DOWN — mark it in the link-based incident.
                self._actually_down[device_id] = inc_id
                return []
            # Else: existing incident is per-device; fall through to room merge.

        # Threshold met, devices not already grouped → open room-level incident.
        # FX-74 fix: close any provisional per-device incidents with explicit events.
        events: list[dict] = []
        seen_inc_ids: set[UUID] = set()
        for dev in down_members:
            old_inc = self._device_incident.get(dev)
            if old_inc is not None and old_inc not in seen_inc_ids:
                seen_inc_ids.add(old_inc)
                self._store.update_incident(old_inc, status="closed")
                # Emit explicit incident_closed for every superseded provisional.
                events.append({
                    "v": 1,
                    "kind": "incident_closed",
                    "incident_id": str(old_inc),
                    "ts": since.isoformat(),
                    "reason": f"superseded by room {room_id} incident",
                })

        # Clear device_incident and actually_down mappings for closed provisionals.
        for dev in list(self._device_incident.keys()):
            if self._device_incident[dev] in seen_inc_ids:
                del self._device_incident[dev]
        for dev in list(self._actually_down.keys()):
            if self._actually_down[dev] in seen_inc_ids:
                del self._actually_down[dev]

        summary = f"Room {room_id}: {len(down_members)} of {len(members)} device(s) DOWN"
        inc_id = self._store.open_incident(
            summary=summary,
            affected=list(down_members),
            root_device_id=room_id,
            probable_cause="room_outage",
        )
        self._room_incident[room_id] = inc_id
        for dev in down_members:
            self._device_incident[dev] = inc_id
            # All devices in a room incident actually probed DOWN.
            self._actually_down[dev] = inc_id

        events.append({
            "v": 1,
            "kind": "incident_opened",
            "incident_id": str(inc_id),
            "root_device": room_id,
            "affected": list(down_members),
            "status": "open",
            "summary": summary,
            "probable_cause": "room_outage",
            "ts": since.isoformat(),
        })
        return events

    def _handle_recovery(
        self, device_id: str, new_status: str, since: datetime
    ) -> list[dict]:
        inc_id = self._device_incident.pop(device_id, None)
        if inc_id is None:
            return []

        # Remove from actually_down (device no longer down in this incident).
        self._actually_down.pop(device_id, None)

        inc = self._store.get_incident(inc_id)
        if inc is None:
            return []

        # Guard: incident already closed by an earlier recovery call.
        # (Topology-only devices mapped to _device_incident may recover after close.)
        if inc.status == "closed":
            return []

        # FX-82: incident closes only when no device that ACTUALLY probed DOWN
        # still remains down.  Topology-only downstream devices (in _device_incident
        # but not in _actually_down) do NOT block closure.
        still_down = [
            d for d in inc.affected
            if self._actually_down.get(d) == inc_id
        ]
        if still_down:
            return []

        self._store.update_incident(inc_id, status="closed")

        # Clean up _device_incident for all remaining devices in this incident
        # (topology-only devices that were never added to _actually_down).
        for d in list(self._device_incident.keys()):
            if self._device_incident[d] == inc_id:
                del self._device_incident[d]

        # Clean up _actually_down for any remaining entries (defensive).
        for d in list(self._actually_down.keys()):
            if self._actually_down[d] == inc_id:
                del self._actually_down[d]

        # Clear room incident cache if this incident was the room-level one.
        room_id = self._device_room.get(device_id)
        if room_id and self._room_incident.get(room_id) == inc_id:
            del self._room_incident[room_id]

        return [{
            "v": 1,
            "kind": "incident_closed",
            "incident_id": str(inc_id),
            "ts": since.isoformat(),
        }]

    def _open_incident(
        self,
        root_device: str,
        affected: list[str],
        summary: str,
        probable_cause: str,
        since: datetime,
    ) -> list[dict]:
        inc_id = self._store.open_incident(
            summary=summary,
            affected=affected,
            root_device_id=root_device,
            probable_cause=probable_cause,
        )
        # Map ALL affected to _device_incident so dedup checks (step 2, batch phase 2/3)
        # correctly skip devices already covered by this incident.
        for dev in affected:
            self._device_incident[dev] = inc_id
        # FX-82: only the root_device actually probed DOWN via its own probe event.
        # Topology-only downstream devices are NOT added to _actually_down here;
        # they are added only when they send their own DOWN probe (_handle_down step 4).
        # _handle_recovery uses _actually_down — not _device_incident — to decide closure.
        self._actually_down[root_device] = inc_id

        return [{
            "v": 1,
            "kind": "incident_opened",
            "incident_id": str(inc_id),
            "root_device": root_device,
            "affected": affected,
            "status": "open",
            "summary": summary,
            "probable_cause": probable_cause,
            "ts": since.isoformat(),
        }]
