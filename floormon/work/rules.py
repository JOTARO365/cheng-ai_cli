"""What a ticket and a work order are: allowed values, SLA times and checklists.

Checklist steps and tools are stored as keys; the page translates them.  The
checklists are first drafts that no IT person has reviewed yet, and say so.
"""
from __future__ import annotations

from datetime import datetime, timedelta

# Hours to finish, around the clock (no working-hours calendar yet).
SLA_HOURS = {"P1": 1, "P2": 4, "P3": 8, "P4": 24}
DUE_SOON_FRACTION = 0.25

TICKET_STATUSES = ("open", "in_progress", "done", "cancelled")
TICKET_ENDED = ("done", "cancelled")
ORDER_STATUSES = ("open", "en_route", "on_site", "verifying", "done", "escalated", "cancelled")
ORDER_ENDED = ("done", "cancelled")

TITLE_MAX, DETAIL_MAX, REPORTER_MAX = 200, 2000, 100
REPORT_MAX, STEP_TEXT_MAX, STEPS_MAX = 4000, 200, 40
IMPACT_MAX = 100

# Approval of a step that interrupts service (AF 5.25: R2).
APPROVER_ROLES = ("admin", "owner", "it_admin")
REQUEST_HOURS = 24            # a request nobody answers lapses
APPROVAL_HOURS = 4            # an approval must be used soon after it is given
FRESH_SIGN_IN_MIN = 15        # approving one's own request needs a sign-in this recent
REASON_MAX = 500

# Tickets a staff member reports alone.
PLACE_MAX = 100
MEMBER_DETAIL_MAX = 1500
MEMBER_OPEN_MAX = 10
MEMBER_PER_HOUR = 5
SLA_RANK = {"": 0, "due_soon": 1, "overdue": 2}

# kind → (steps, tools).  A step ending in "!" can interrupt service.
_CHECKLISTS = {
    "switch": ("confirm power_lights uplink_cable upstream port_lights restart! verify",
               "laptop console_cable lan_cable cable_tester"),
    "router": ("confirm power_lights isp_link cables upstream restart! verify",
               "laptop console_cable lan_cable"),
    "ap": ("confirm power_poe lights cable_to_switch client_test restart! verify",
           "ladder lan_cable cable_tester phone"),
    "pc": ("confirm power_lights network_link ip_address ping_gateway verify",
           "lan_cable usb_drive"),
    "printer": ("confirm power_lights paper_toner network_link test_print verify",
                "paper toner lan_cable"),
    "server": ("confirm power_lights cables console services restart! verify",
               "laptop console_cable usb_drive"),
    "camera": ("confirm power_poe cable_to_switch view_image verify",
               "ladder lan_cable cable_tester"),
    "other": ("confirm power_lights network_link verify", "lan_cable"),
}
_SAME_AS = {"laptop": "pc", "tablet": "pc", "phone": "pc"}
_BY_PREFIX = {"sw": "switch", "rt": "router", "router": "router", "ap": "ap", "pc": "pc",
              "prn": "printer", "srv": "server", "cam": "camera"}


class WorkError(Exception):
    def __init__(self, code: str, status: int = 400) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


def text_of(value: object, limit: int, *, required: bool = False) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise WorkError("bad_request")
    value = value.strip()
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise WorkError("bad_request") from None
    if "\x00" in value:
        raise WorkError("bad_request")
    if len(value) > limit:
        raise WorkError("too_long")
    if required and not value:
        raise WorkError("title_required")
    return value


def due_at(priority: str, created: datetime) -> datetime:
    return created + timedelta(hours=SLA_HOURS[priority])


def sla_state(ticket: dict, now: datetime) -> str:
    """on_time | due_soon | overdue while open; met | missed when done; none if cancelled."""
    if ticket["status"] == "cancelled":
        return "none"
    if ticket["status"] == "done":
        return "met" if (ticket["closed_at"] or now) <= ticket["due_at"] else "missed"
    left = ticket["due_at"] - now
    if left.total_seconds() < 0:
        return "overdue"
    window = timedelta(hours=SLA_HOURS[ticket["priority"]])
    return "due_soon" if left <= window * DUE_SOON_FRACTION else "on_time"


def device_kind(device_id: str, kind: str = "") -> str:
    kind = _SAME_AS.get(kind, kind)
    if kind in _CHECKLISTS:
        return kind
    prefix = device_id.split("-", 1)[0].lower()
    return _BY_PREFIX.get(prefix, "other")


def checklist(kind: str) -> tuple[list[dict], list[str]]:
    steps, tools = _CHECKLISTS.get(kind, _CHECKLISTS["other"])
    return ([{"key": s.rstrip("!"), "text": "", "risk": s.endswith("!"), "done": False,
              "by": "", "at": ""} for s in steps.split()], tools.split())


def impact(links: list[dict], device_id: str) -> list[str]:
    """Every device fed through *device_id* according to the recorded links."""
    below: dict[str, list[str]] = {}
    for link in links:
        below.setdefault(link.get("from"), []).append(link.get("to"))
    found: list[str] = []
    seen = {device_id}
    queue = [device_id]
    while queue and len(found) < IMPACT_MAX:
        for child in below.get(queue.pop(0), []):
            if child and child not in seen:
                seen.add(child)
                found.append(child)
                queue.append(child)
    return found[:IMPACT_MAX]
