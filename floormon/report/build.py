"""The report for the owner: health, risk, cost, in one page.

Every number comes from a part of the system that already counts it (health checks, tickets and incidents,
changes, problems, inventory, backups); nothing is estimated by a language model and nothing is made up.
A part that cannot answer shows as "unknown" and is never left out, so a blank is never read as "fine".
The traffic light of each line comes from RULES below, written in code; the cost section is the only
estimate, and it is built from unit costs the owner typed in, shown as such.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable

RULES = {"version": 1,
         "failure_rate_warn": 0.10, "failure_rate_bad": 0.25,     # share of finished changes that failed or were rolled back
         "overdue_warn": 1, "overdue_bad": 5,                      # tickets past their deadline
         "unplanned_warn": 1, "unplanned_bad": 5,                  # configuration changes no change request covers (7 days)
         "forecast_months": 12}
STATES = ("ok", "warn", "bad", "unknown")
RANK = {"ok": 0, "unknown": 1, "warn": 2, "bad": 3}


def _line(key: str, state: str, value: Any = None, **detail: Any) -> dict:
    return {"key": key, "state": state, "value": value, "detail": detail}


def _step(value: float | int | None, warn: float, bad: float) -> str:
    if value is None:
        return "unknown"
    return "bad" if value >= bad else ("warn" if value >= warn else "ok")


def _safe(call: Callable[[], Any] | None) -> Any:
    """A part that is missing or fails gives None; the report says so."""
    if call is None:
        return None
    try:
        return call()
    except Exception:  # noqa: BLE001 - which part failed is shown as 'unknown', never what it said
        return None


def build(*, now: datetime, days: int, health: Callable | None = None, insight: Callable | None = None,
          changes: Callable | None = None, problems: Callable | None = None, inventory: Callable | None = None,
          backup: Callable | None = None, costs: dict | None = None) -> dict:
    """Each source is a function that gives that part's numbers (or is None / fails: shown as unknown)."""
    sections = {"health": _health(_safe(health)), "work": _work(_safe(insight), days),
                "risk": _risk(_safe(changes), _safe(problems), _safe(inventory), _safe(backup)),
                "cost": _cost(_safe(inventory), costs or {}, now)}
    worst = max((line["state"] for section in sections.values() for line in section), key=lambda s: RANK[s])
    return {"at": now.astimezone(timezone.utc).isoformat(timespec="seconds"), "days": days, "overall": worst,
            "sections": sections, "rules": RULES}


def _health(report: dict | None) -> list[dict]:
    if not report:
        return [_line("health", "unknown")]
    lines = [_line("health_overall", report["overall"], report["overall"])]
    for check in report["checks"]:
        lines.append(_line(f"check_{check['id']}", check["state"], check.get("code") or check["state"]))
    return lines


def _work(view: dict | None, days: int) -> list[dict]:
    if not view:
        return [_line("work", "unknown")]
    digest, signals, period = view["digest"], view["signals"], view["report"]
    overdue = digest["overdue"]
    met, missed = period["met"], period["missed"]
    enough = not period["few"] and (met + missed) > 0
    lines = [_line("tickets_open", "ok", digest["open"]),
             _line("tickets_overdue", _step(overdue, RULES["overdue_warn"], RULES["overdue_bad"]), overdue),
             _line("incidents_open", "ok", digest["incidents_open"]),
             _line("period_opened", "ok", period["opened"], days=days),
             _line("period_closed", "ok", period["closed"], days=days),
             # the share of closed tickets that met their deadline, only when there are enough to say anything
             _line("sla_met_share", "ok" if enough else "unknown", round(met / (met + missed), 2) if enough else None, met=met, missed=missed, few=period["few"]),
             _line("period_incidents", "ok", period["incidents"], days=days),
             _line("repeated_patterns", "warn" if signals else "ok", len(signals),
                   top=[{"kind": s["kind"], "subject": s["subject"], "count": s["count"]} for s in signals[:3]])]
    return lines


def _risk(changes: dict | None, problems: dict | None, inventory: dict | None, backup: dict | None) -> list[dict]:
    lines: list[dict] = []
    if changes is None:
        lines.append(_line("changes", "unknown"))
    else:
        rate = changes.get("failure_rate")
        lines.append(_line("change_failure_rate", _step(rate, RULES["failure_rate_warn"], RULES["failure_rate_bad"]) if rate is not None else "ok",
                           rate, finished=changes.get("finished", 0), failed=changes.get("failed", 0)))
        lines.append(_line("emergency_changes", "warn" if changes.get("emergency") else "ok", changes.get("emergency", 0)))
    if problems is None:
        lines.append(_line("problems", "unknown"))
    else:
        lines.append(_line("known_errors_unconfirmed", "warn" if problems.get("unconfirmed_known_errors") else "ok", problems.get("unconfirmed_known_errors", 0)))
        lines.append(_line("problems_reopened", "warn" if problems.get("reopened") else "ok", problems.get("reopened", 0)))
    if inventory is None:
        lines.append(_line("inventory", "unknown"))
    else:
        devices = inventory.get("devices", [])
        reported = [d for d in devices if d["config_reported"] or d["software_reported"]]
        unplanned = sum(d["unplanned_recent"] for d in devices)
        lines.append(_line("unplanned_config_changes", _step(unplanned, RULES["unplanned_warn"], RULES["unplanned_bad"]), unplanned))
        lines.append(_line("config_drift", "warn" if any(d["drift"] for d in devices) else "ok", sum(d["drift"] for d in devices)))
        lines.append(_line("software_flags", "warn" if any(d["software_flags"] for d in devices) else "ok", sum(d["software_flags"] for d in devices)))
        past = sum("end_of_life_passed" in d["lifecycle_flags"] for d in devices)
        lines.append(_line("past_end_of_life", "bad" if past else "ok", past))
        lines.append(_line("devices_reporting", "ok" if devices and len(reported) == len(devices) else ("warn" if devices else "unknown"),
                           len(reported), of=len(devices)))
    if backup is None:
        lines.append(_line("backup", "unknown"))
    else:
        lines.append(_line("backup", backup.get("state", "unknown"), (backup.get("problems") or ["ok"])[0],
                           last_backup_hours=backup.get("last_backup_age_hours"), restore_test_days=backup.get("last_restore_test_age_days"),
                           measured_rto_minutes=backup.get("measured_rto_minutes")))
    return lines


def _cost(inventory: dict | None, costs: dict, now: datetime) -> list[dict]:
    """The only estimate: devices that reach their end of life in the next months, times the unit cost the owner typed in."""
    unit = costs.get("unit_costs") or {}
    currency = costs.get("currency") or ""
    if inventory is None:
        return [_line("replacement_forecast", "unknown")]
    horizon = now.astimezone().date() + timedelta(days=int(RULES["forecast_months"] * 30.4))
    due, missing = {}, 0
    for row in inventory.get("devices", []):
        eol = row.get("end_of_life", "")
        if not eol or row.get("stage") not in ("active", "spare"):
            continue
        if date.fromisoformat(eol) <= horizon:
            due[row["kind"]] = due.get(row["kind"], 0) + 1
    total = 0
    for kind, count in due.items():
        if kind in unit:
            total += count * unit[kind]
        else:
            missing += count
    lines = [_line("replacement_forecast", "warn" if due else "ok", total if unit else None, currency=currency, months=RULES["forecast_months"],
                   by_kind=due, devices=sum(due.values()), without_unit_cost=missing, estimate=True)]
    if due and not unit:
        lines[0]["state"] = "warn"
    return lines
