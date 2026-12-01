"""Counting what happened.  Plain functions over tickets and incidents; no AI.

Every repeated pattern names the tickets or incidents it was counted from, and
none is shown below its minimum count.  These describe what already happened:
no accuracy is claimed about anything later.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from floormon.kb.book import runs
from floormon.work import rules

# Changed only here; the version travels with every result.
RULES = {
    "version": 1,
    "incident_days": 7, "incident_min": 3,        # the same device keeps failing
    "ticket_days": 30, "ticket_min": 3,           # tickets about the same device
    "similar_min": 3, "similar_share": 0.6,       # alike titles from one department
    "sla_days": 7, "sla_min": 3,                  # missed deadlines, and more than before
}
FEW_CASES = 5                                     # fewer closed than this: too few to compare
SHOWN = 5
SOURCES_SHOWN = 20


def _local_date(moment: datetime):
    return moment.astimezone().date()


def _within(moment: datetime | None, now: datetime, days: int, back: int = 0) -> bool:
    """In the *days* ending *back* periods ago."""
    if moment is None:
        return False
    age = now - moment
    return timedelta(days=days * back) <= age < timedelta(days=days * (back + 1))


def _minutes(ticket: dict) -> float:
    return max(0.0, (ticket["closed_at"] - ticket["created_at"]).total_seconds() / 60)


def _done(ticket: dict) -> bool:
    return ticket["status"] == "done" and ticket.get("closed_at") is not None


def digest(tickets: list[dict], incidents: list, departments: dict[str, str], now: datetime) -> dict:
    """Today, by the clock of this computer."""
    today = _local_date(now)
    opened = [t for t in tickets if _local_date(t["created_at"]) == today]
    closed = [t for t in tickets if _done(t) and _local_date(t["closed_at"]) == today]
    waiting = [t for t in tickets if t["status"] not in rules.TICKET_ENDED]
    overdue = [t for t in waiting if rules.sla_state(t, now) == "overdue"]
    by_priority: dict[str, int] = {}
    for ticket in waiting:
        by_priority[ticket["priority"]] = by_priority.get(ticket["priority"], 0) + 1
    by_dept: dict[str, int] = {}
    for ticket in opened:
        dept = departments.get(ticket.get("created_by", ""), "")
        by_dept[dept] = by_dept.get(dept, 0) + 1
    new_incidents = [i for i in incidents if i.opened_at and _local_date(i.opened_at) == today]
    return {
        "date": today.isoformat(), "opened": len(opened), "closed": len(closed),
        "open": len(waiting), "open_by_priority": dict(sorted(by_priority.items())),
        "overdue": len(overdue), "overdue_tickets": sorted(t["ticket_id"] for t in overdue)[:SOURCES_SHOWN],
        "met": sum(rules.sla_state(t, now) == "met" for t in closed),
        "missed": sum(rules.sla_state(t, now) == "missed" for t in closed),
        "average_minutes": round(sum(map(_minutes, closed)) / len(closed)) if closed else None,
        "by_dept": dict(sorted(by_dept.items())),
        "incidents_opened": len(new_incidents),
        "incidents_open": sum(i.status != "closed" for i in incidents),
        "quiet": not (opened or closed or new_incidents),
    }


def similar_groups(tickets: list[dict], departments: dict[str, str], minimum: int,
                   share: float) -> list[dict]:
    """Tickets of one department whose titles share most of their letters."""
    groups: list[dict] = []
    for ticket in sorted(tickets, key=lambda t: t["ticket_id"]):
        letters = runs(ticket["title"])
        if len(letters) < 4:
            continue                              # too short to compare
        dept = departments.get(ticket.get("created_by", ""), "")
        for group in groups:
            if group["dept"] == dept and len(letters & group["letters"]) >= share * min(
                    len(letters), len(group["letters"])):
                group["tickets"].append(ticket["ticket_id"])
                break
        else:
            groups.append({"dept": dept, "title": ticket["title"], "letters": letters,
                           "tickets": [ticket["ticket_id"]]})
    found = [{"dept": g["dept"], "title": g["title"], "tickets": g["tickets"]}
             for g in groups if len(g["tickets"]) >= minimum]
    return sorted(found, key=lambda g: (-len(g["tickets"]), g["tickets"][0]))


def signals(tickets: list[dict], incidents: list, departments: dict[str, str], now: datetime) -> list[dict]:
    live = [t for t in tickets if t["status"] != "cancelled"]
    found: list[dict] = []

    days, least = RULES["incident_days"], RULES["incident_min"]
    failing: dict[str, list] = {}
    before: dict[str, int] = {}
    for incident in incidents:
        device = incident.root_device_id
        if not device:
            continue
        if _within(incident.opened_at, now, days):
            failing.setdefault(device, []).append(str(incident.incident_id))
        elif _within(incident.opened_at, now, days, 1):
            before[device] = before.get(device, 0) + 1
    for device, ids in failing.items():
        if len(ids) >= least:
            found.append({"kind": "device_incidents", "subject": device, "count": len(ids),
                          "previous": before.get(device, 0), "days": days,
                          "level": "medium" if len(ids) > before.get(device, 0) else "low",
                          "incidents": ids[:SOURCES_SHOWN], "tickets": []})

    days, least = RULES["ticket_days"], RULES["ticket_min"]
    recent = [t for t in live if _within(t["created_at"], now, days)]
    per_device: dict[str, list[int]] = {}
    for ticket in recent:
        if ticket.get("device_id"):
            per_device.setdefault(ticket["device_id"], []).append(ticket["ticket_id"])
    for device, ids in per_device.items():
        if len(ids) >= least:
            earlier = sum(t.get("device_id") == device and _within(t["created_at"], now, days, 1)
                          for t in live)
            found.append({"kind": "device_tickets", "subject": device, "count": len(ids),
                          "previous": earlier, "days": days, "level": "low",
                          "tickets": sorted(ids)[:SOURCES_SHOWN], "incidents": []})

    for group in similar_groups(recent, departments, RULES["similar_min"], RULES["similar_share"]):
        found.append({"kind": "similar_tickets", "subject": group["title"], "dept": group["dept"],
                      "count": len(group["tickets"]), "previous": None, "days": days, "level": "info",
                      "tickets": group["tickets"][:SOURCES_SHOWN], "incidents": []})

    days, least = RULES["sla_days"], RULES["sla_min"]

    def missed(back: int) -> tuple[list[int], int]:
        closed = [t for t in live if _done(t) and _within(t["closed_at"], now, days, back)]
        return sorted(t["ticket_id"] for t in closed if t["closed_at"] > t["due_at"]), len(closed)

    now_missed, now_closed = missed(0)
    old_missed, old_closed = missed(1)
    if len(now_missed) >= least and len(now_missed) / now_closed > (
            len(old_missed) / old_closed if old_closed else 0):
        found.append({"kind": "sla_misses", "subject": "", "count": len(now_missed),
                      "previous": len(old_missed), "days": days, "level": "medium",
                      "tickets": now_missed[:SOURCES_SHOWN], "incidents": []})

    order = {"medium": 0, "low": 1, "info": 2}
    return sorted(found, key=lambda s: (order[s["level"]], -s["count"], s["kind"], s["subject"]))


def report(tickets: list[dict], incidents: list, departments: dict[str, str], jobs: list[dict],
           noted: set[int], now: datetime, days: int) -> dict:
    created = [t for t in tickets if _within(t["created_at"], now, days)]
    live = [t for t in created if t["status"] != "cancelled"]
    closed = [t for t in tickets if _done(t) and _within(t["closed_at"], now, days)]
    times: dict[str, list[float]] = {}
    for ticket in closed:
        times.setdefault(ticket["priority"], []).append(_minutes(ticket))
    devices: dict[str, dict] = {}

    def device(name: str) -> dict:
        return devices.setdefault(name, {"device": name, "tickets": 0, "incidents": 0, "ticket_ids": []})

    for ticket in live:
        if ticket.get("device_id"):
            row = device(ticket["device_id"])
            row["tickets"] += 1
            row["ticket_ids"] = (row["ticket_ids"] + [ticket["ticket_id"]])[:SOURCES_SHOWN]
    recent_incidents = [i for i in incidents if _within(i.opened_at, now, days)]
    for incident in recent_incidents:
        if incident.root_device_id:
            device(incident.root_device_id)["incidents"] += 1
    by_dept: dict[str, int] = {}
    for ticket in live:
        dept = departments.get(ticket.get("created_by", ""), "")
        by_dept[dept] = by_dept.get(dept, 0) + 1
    work: dict[str, dict] = {}
    for job in jobs:
        if job["status"] in ("done", "failed", "unknown") and _within(job["created_at"], now, days):
            row = work.setdefault(job["runbook"], {"runbook": job["runbook"], "done": 0, "failed": 0,
                                                   "unknown": 0})
            row[job["status"]] += 1
    return {
        "days": days, "opened": len(created), "cancelled": len(created) - len(live),
        "closed": len(closed), "few": len(closed) < FEW_CASES,
        "met": sum(t["closed_at"] <= t["due_at"] for t in closed),
        "missed": sum(t["closed_at"] > t["due_at"] for t in closed),
        "close_times": [{"priority": p, "count": len(v), "average_minutes": round(sum(v) / len(v))}
                        for p, v in sorted(times.items())],
        "devices": sorted(devices.values(),
                          key=lambda d: (-(d["tickets"] + d["incidents"]), d["device"]))[:SHOWN],
        "by_dept": dict(sorted(by_dept.items())),
        "groups": similar_groups(live, departments, 2, RULES["similar_share"])[:SHOWN],
        "jobs": sorted(work.values(), key=lambda r: r["runbook"]),
        "incidents": len(recent_incidents),
        "without_note": sum(t["ticket_id"] not in noted for t in closed),
    }


def without_free_text(found: Any) -> Any:
    """The same numbers with every sentence a person typed removed (ticket titles)."""
    if isinstance(found, list):
        return [without_free_text(item) for item in found]
    if isinstance(found, dict):
        similar = found.get("kind") == "similar_tickets"
        return {k: without_free_text(v) for k, v in found.items()
                if k != "title" and not (similar and k == "subject")}
    return found
