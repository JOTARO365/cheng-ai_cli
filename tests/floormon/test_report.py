"""
tests/floormon/test_report.py
-----------------------------
T-102: the executive report.  Every number comes from a part that counts it; a part that cannot answer is
shown as unknown (never as fine); the cost line is an estimate from the owner's unit costs and says so;
the page escapes everything and runs no script; a scheduled report goes out once and a copy is kept.

Run:
    .venv/Scripts/python.exe -m pytest tests/floormon/test_report.py -q
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from floormon.change.repo import MemoryRepo as ChangeRepo
from floormon.change.service import Changes
from floormon.insight import facts
from floormon.inventory.book import Inventory
from floormon.problem.repo import MemoryRepo as ProblemRepo
from floormon.problem.service import Problems
from floormon.report import build, render
from floormon.report.service import Reports, ReportError, watch_report
from floormon.work import notices

NOW = datetime(2026, 12, 7, 9, 0, tzinfo=timezone.utc)                    # a Monday, 16:00 local


def lines(report, section):
    return {line["key"]: line for line in report["sections"][section]}


def healthy():
    return {"overall": "ok", "checks": [{"id": "disk", "state": "ok", "code": ""}, {"id": "memory", "state": "ok", "code": ""}]}


def fleet(devices=(), **extra):
    return {"devices": list(devices), "baselines": {}, "policy": {}, **extra}


def device(kind="pc", **over):
    return {"device_id": "d", "name": "d", "kind": kind, "stage": "active", "lifecycle_flags": [], "end_of_life": "", "software_reported": True,
            "config_reported": True, "software_flags": 0, "drift": 0, "unplanned_recent": 0, **over}


# ── nothing is left out, nothing unknown is shown as fine ───────────────────

def test_with_no_source_every_section_is_unknown_and_nothing_is_ok():
    report = build.build(now=NOW, days=30)
    assert report["overall"] == "unknown"
    for name in ("health", "work", "risk", "cost"):
        assert report["sections"][name], name
    assert all(line["state"] == "unknown" for line in lines(report, "health").values())
    assert {l["state"] for l in report["sections"]["risk"]} == {"unknown"}


def test_a_source_that_fails_is_unknown_and_the_others_still_count():
    def broken():
        raise RuntimeError("secret detail that must not leak")

    report = build.build(now=NOW, days=30, health=broken, backup=lambda: {"state": "ok", "problems": []})
    assert lines(report, "health")["health"]["state"] == "unknown"
    assert lines(report, "risk")["backup"]["state"] == "ok"
    assert "secret detail" not in str(report)


def test_the_overall_state_is_the_worst_line():
    report = build.build(now=NOW, days=30, health=lambda: {"overall": "ok", "checks": [{"id": "disk", "state": "bad", "code": "full"}]})
    assert report["overall"] == "bad"


# ── the lines and their thresholds ──────────────────────────────────────────

@pytest.mark.parametrize("rate,state", [(0.0, "ok"), (0.09, "ok"), (0.10, "warn"), (0.24, "warn"), (0.25, "bad"), (1.0, "bad")])
def test_the_change_failure_rate_has_its_thresholds(rate, state):
    report = build.build(now=NOW, days=30, changes=lambda: {"failure_rate": rate, "finished": 10, "failed": 1, "emergency": 0})
    assert lines(report, "risk")["change_failure_rate"]["state"] == state


def test_no_finished_change_yet_is_not_a_failure():
    report = build.build(now=NOW, days=30, changes=lambda: {"failure_rate": None, "finished": 0, "failed": 0, "emergency": 0})
    assert lines(report, "risk")["change_failure_rate"]["state"] == "ok"


def test_unplanned_changes_past_end_of_life_and_the_backup_come_from_the_parts():
    inv = fleet([device(unplanned_recent=2), device(lifecycle_flags=["end_of_life_passed"]), device(config_reported=False, software_reported=False)])
    report = build.build(now=NOW, days=30, inventory=lambda: inv, backup=lambda: {"state": "bad", "problems": ["rpo_exceeded"], "last_backup_age_hours": 30})
    risk = lines(report, "risk")
    assert risk["unplanned_config_changes"]["state"] == "warn" and risk["unplanned_config_changes"]["value"] == 2
    assert risk["past_end_of_life"]["state"] == "bad"
    assert risk["devices_reporting"]["value"] == 2 and risk["devices_reporting"]["detail"]["of"] == 3 and risk["devices_reporting"]["state"] == "warn"
    assert risk["backup"]["state"] == "bad" and risk["backup"]["value"] == "rpo_exceeded"


def test_the_work_section_reads_the_numbers_the_insight_really_produces():
    day = timedelta(days=1)
    tickets = [{"ticket_id": i, "status": "done", "priority": "normal", "created_at": NOW - 3 * day, "closed_at": NOW - 2 * day,
                "due_at": NOW - 2 * day + timedelta(hours=1 if i <= 5 else -1), "created_by": "u1", "title": "t", "device_id": ""} for i in range(1, 9)]
    view = {"digest": facts.digest(tickets, [], {"u1": "accounting"}, NOW), "signals": [],
            "report": facts.report(tickets, [], {"u1": "accounting"}, [], set(), NOW, 30)}
    report = build.build(now=NOW, days=30, insight=lambda: view)
    work = lines(report, "work")
    assert work["period_opened"]["value"] == 8 and work["period_closed"]["value"] == 8
    assert work["sla_met_share"]["value"] == 0.62 and work["sla_met_share"]["state"] == "ok" and work["tickets_overdue"]["value"] == 0


def test_the_share_on_time_is_unknown_when_there_are_too_few_closed_tickets_to_say():
    view = {"digest": facts.digest([], [], {}, NOW), "signals": [], "report": facts.report([], [], {}, [], set(), NOW, 30)}
    sla = lines(build.build(now=NOW, days=30, insight=lambda: view), "work")["sla_met_share"]
    assert sla["state"] == "unknown" and sla["value"] is None


# ── the cost line is an estimate and says so ────────────────────────────────

def test_the_forecast_counts_devices_reaching_end_of_life_within_a_year_times_the_unit_cost():
    inv = fleet([device("laptop", end_of_life="2027-03-01"), device("laptop", end_of_life="2027-05-01"), device("pc", end_of_life="2030-01-01"),
                 device("laptop", end_of_life="2027-02-01", stage="retired"), device("server", end_of_life="2027-06-01"), device("phone", end_of_life="2027-06-01")])
    report = build.build(now=NOW, days=30, inventory=lambda: inv, costs={"unit_costs": {"laptop": 30000, "server": 120000}, "currency": "THB"})
    line = lines(report, "cost")["replacement_forecast"]
    assert line["value"] == 2 * 30000 + 120000 and line["detail"]["by_kind"] == {"laptop": 2, "server": 1, "phone": 1}
    assert line["detail"]["without_unit_cost"] == 1 and line["detail"]["estimate"] is True and line["detail"]["currency"] == "THB"
    assert line["state"] == "warn"                                           # retired and far-off ones are not counted


def test_with_no_unit_costs_the_forecast_has_no_amount_instead_of_zero():
    inv = fleet([device("laptop", end_of_life="2027-03-01")])
    line = lines(build.build(now=NOW, days=30, inventory=lambda: inv), "cost")["replacement_forecast"]
    assert line["value"] is None and line["detail"]["devices"] == 1


# ── the page, the spreadsheet, the message ──────────────────────────────────

def sample():
    inv = fleet([device("laptop", end_of_life="2027-03-01")])
    return build.build(now=NOW, days=30, health=healthy, inventory=lambda: inv, costs={"unit_costs": {"laptop": 30000}, "currency": "THB"},
                       backup=lambda: {"state": "warn", "problems": ["never_restore_tested"]})


def test_the_page_is_self_contained_escapes_everything_and_has_no_script():
    report = sample()
    report["sections"]["health"].append({"key": "check_x<img onerror=alert(1)>", "state": "warn", "value": "<script>alert(1)</script>", "detail": {}})
    page = render.to_html(report, "en")
    assert "<script" not in page.lower() and "<img" not in page.lower()           # what came from data is text, not markup
    assert "&lt;script&gt;" in page and "&lt;img onerror=alert(1)&gt;" in page
    assert "http://" not in page and "https://" not in page and " src=" not in page and "<link" not in page
    assert "<!doctype html>" in page and "VISSANIX" in page and "Executive report" in page


def test_the_page_names_the_cost_as_an_estimate_in_both_languages():
    assert "ประมาณการ" in render.to_html(sample(), "th") and "estimate" in render.to_html(sample(), "en").lower()


def test_the_spreadsheet_guards_against_formulas_and_reads_in_excel():
    report = sample()
    report["sections"]["health"].append({"key": "=cmd", "state": "warn", "value": "=HYPERLINK(1)", "detail": {}})
    text = render.to_csv(report, "en")
    assert "'=cmd" in text and "'=HYPERLINK(1)" in text and text.splitlines()[0] == "section,item,state,value"


def test_the_short_message_lists_only_what_needs_a_look():
    text = render.to_text(sample(), "en")
    assert "Overall" in text and "Backups" in text and "Disk" not in text


# ── schedule, copies, settings ──────────────────────────────────────────────

class Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now


def make_reports(tmp_path, clock, **settings):
    reports = Reports(tmp_path / "settings.json", tmp_path / "saved", {"health": lambda days: healthy()}, clock=clock)
    if settings:
        reports.change(settings)
    return reports


def local(day, hour):
    return datetime(2026, 12, day, hour, 0).astimezone()


def test_a_weekly_report_goes_out_once_on_its_day_after_its_hour_and_a_copy_is_kept(tmp_path):
    clock = Clock(local(7, 7))                                               # Monday 07:00
    reports = make_reports(tmp_path, clock, schedule="weekly", weekday=clock.now.weekday(), hour=8)
    assert reports.due() is None                                             # too early
    clock.now = local(7, 9)
    kind, params = reports.due()
    assert kind == "exec_report" and params["days"] == 30 and params["overall"] in ("ok", "warn", "bad", "unknown")
    assert reports.due() is None                                             # once a day
    assert reports.saved() == [f"{clock.now.date().isoformat()}.html", f"{clock.now.date().isoformat()}.csv"]
    assert "VISSANIX" in reports.read_saved(reports.saved()[0])
    clock.now = local(8, 9)
    assert reports.due() is None                                             # not that weekday
    clock.now = local(14, 9)
    assert reports.due() is not None                                         # the next one


def test_a_monthly_report_goes_out_on_the_first_and_off_means_never(tmp_path):
    clock = Clock(local(1, 9))
    reports = make_reports(tmp_path, clock, schedule="monthly")
    assert reports.due() is not None
    clock.now = local(2, 9)
    assert reports.due() is None
    assert make_reports(tmp_path / "other", Clock(local(1, 9)), schedule="off").due() is None


def test_it_is_marked_as_sent_before_it_is_sent_and_survives_a_restart(tmp_path):
    clock = Clock(local(7, 9))
    first = make_reports(tmp_path, clock, schedule="weekly", weekday=clock.now.weekday(), hour=8)
    assert first.due() is not None
    second = Reports(tmp_path / "settings.json", tmp_path / "saved", {}, clock=clock)
    assert second.due() is None and second.settings()["last_sent"] == clock.now.date().isoformat()


def test_old_copies_are_pruned(tmp_path):
    clock = Clock(local(1, 9))
    reports = make_reports(tmp_path, clock, schedule="weekly", weekday=0, hour=0)
    for i in range(30):
        reports._keep(f"2026-01-{i + 1:02d}", reports.make(), "th")
    assert len(reports.saved()) == 48


@pytest.mark.parametrize("bad", [{"schedule": "daily"}, {"days": 14}, {"lang": "fr"}, {"weekday": 7}, {"hour": 24}, {"hour": True}, {"currency": "x" * 9},
                                 {"currency": "<b>"}, {"unit_costs": {"Laptop": 1}}, {"unit_costs": {"laptop": -1}}, {"unit_costs": {"laptop": "5"}},
                                 {"unit_costs": [1]}, {"unit_costs": {"laptop": 10 ** 9}}])
def test_bad_settings_are_refused_and_change_nothing(tmp_path, bad):
    reports = make_reports(tmp_path, Clock(NOW))
    with pytest.raises(ReportError):
        reports.change(bad)
    assert reports.settings()["schedule"] == "off" and reports.settings()["days"] == 30


def test_the_owner_cannot_overwrite_the_last_sent_day_and_a_damaged_file_gives_defaults(tmp_path):
    reports = make_reports(tmp_path, Clock(NOW))
    reports.change({"last_sent": "2099-01-01", "schedule": "weekly"})
    assert reports.settings()["last_sent"] == "" and reports.settings()["schedule"] == "weekly"
    (tmp_path / "settings.json").write_text("{ nope", encoding="utf-8")
    assert Reports(tmp_path / "settings.json", None, {}, clock=Clock(NOW)).settings()["schedule"] == "off"


@pytest.mark.parametrize("name", ["../settings.json", "..\\x.html", "2026-12-07.html/../../x", "x.html", "2026-12-07.exe", "", None, 5, "2026-12-07.html\x00"])
def test_a_saved_copy_is_read_only_by_the_name_this_class_made(tmp_path, name):
    reports = make_reports(tmp_path, Clock(NOW))
    with pytest.raises(ReportError, match="not_found"):
        reports.read_saved(name)


def test_nothing_is_marked_while_nobody_can_be_told(tmp_path):
    clock = Clock(local(7, 9))
    reports = make_reports(tmp_path, clock, schedule="weekly", weekday=clock.now.weekday(), hour=8)
    told = []

    async def run():
        task = asyncio.create_task(watch_report(reports, lambda: False, lambda *a: told.append(a), every=0.01))
        await asyncio.sleep(0.1)
        task.cancel()

    asyncio.run(run())
    assert told == [] and reports.settings()["last_sent"] == ""
    sent = []

    async def run2():
        async def tell(kind, params):
            sent.append(kind)
        task = asyncio.create_task(watch_report(reports, lambda: True, tell, every=0.01))
        await asyncio.sleep(0.1)
        task.cancel()

    asyncio.run(run2())
    assert sent == ["exec_report"]


def test_the_notice_reads_well_in_both_languages_and_names_the_state_in_words():
    params = {"days": 30, "overall": "warn", "attention": 4, "date": "07/12"}
    assert notices.render("exec_report", params, "th") == ("รายงานผู้บริหาร 07/12", "สถานะรวม: ควรดู · ต้องดู 4 เรื่อง (30 วัน) · เปิดดูที่หน้ารายงาน")
    assert notices.render("exec_report", params, "en")[1].startswith("overall: look at · 4 item(s)")


# ── the real parts together ─────────────────────────────────────────────────

def test_the_report_from_the_real_services(tmp_path):
    clock = Clock(NOW)
    rows = [{"device_id": "lap-1", "name": "Laptop 1", "kind": "laptop", "warranty_until": ""}]
    inventory = Inventory(tmp_path / "i.json", lambda: rows, clock=clock)
    inventory.set_lifecycle("lap-1", {"purchased": "2023-06-01"}, by="it1")
    inventory.report_config("lap-1", {"firewall": "on"}, by="it1")
    clock.now = NOW + timedelta(hours=1)
    inventory.report_config("lap-1", {"firewall": "off"}, by="it1")                  # an unplanned change
    changes = Changes(ChangeRepo(), clock=clock)
    problems = Problems(ProblemRepo(), clock=clock)
    reports = Reports(None, None, {"health": lambda d: healthy(), "changes": lambda d: changes.statistics(), "problems": lambda d: problems.statistics(),
                                   "inventory": lambda d: inventory.fleet()}, clock=clock)
    reports.change({"unit_costs": {"laptop": 32000}})
    report = reports.make(7)
    risk = lines(report, "risk")
    assert risk["unplanned_config_changes"]["value"] == 1 and risk["backup"]["state"] == "unknown"
    forecast = lines(report, "cost")["replacement_forecast"]
    assert forecast["value"] == 32000 and forecast["detail"]["by_kind"] == {"laptop": 1}
    assert report["days"] == 7 and report["overall"] != "ok"                         # backup and work could not be read: never "ok"


# ── the web side ────────────────────────────────────────────────────────────

def test_the_router_roles_headers_and_input(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import floormon.server.report_api as module

    class Verifier:
        who = {"user_id": "owner1", "role": "owner"}

        def verify(self, request):
            return self.who

    module._is_direct_local_browser = lambda request: True
    clock = Clock(local(7, 9))
    reports = make_reports(tmp_path, clock)
    app = FastAPI()
    app.include_router(module.create_router(reports=reports, verifier=Verifier(), allowed_origins=frozenset({"http://127.0.0.1:8785"})))
    client = TestClient(app, base_url="http://127.0.0.1:8785")
    headers = {"Origin": "http://127.0.0.1:8785"}
    data = client.get("/api/v1/report?days=7").json()["data"]
    assert data["report"]["days"] == 7 and data["periods"] == [7, 30, 90] and data["settings"]["schedule"] == "off"
    assert client.get("/api/v1/report?days=14").status_code == 400 and client.get("/api/v1/report?days=abc").status_code == 400
    page = client.get("/api/v1/report/view?lang=en")
    assert page.status_code == 200 and "script" not in page.text.lower().replace("no script", "") and "default-src 'none'" in page.headers["content-security-policy"]
    csv = client.get("/api/v1/report/export.csv")
    assert csv.content.startswith(b"\xef\xbb\xbf") and "attachment" in csv.headers["content-disposition"]
    assert client.post("/api/v1/report/settings", json={"schedule": "weekly"}).status_code == 403                    # no Origin
    assert client.post("/api/v1/report/settings", json={"schedule": "weekly", "hour": 7}, headers=headers).json()["data"]["hour"] == 7
    assert client.post("/api/v1/report/settings", json={"schedule": "hourly"}, headers=headers).status_code == 400
    assert client.get("/api/v1/report/saved/..%2Fsettings.json").status_code in (404, 422)
    assert client.get("/api/v1/report/saved/nothing.html").status_code == 404
    Verifier.who = {"user_id": "it1", "role": "it_staff"}
    assert client.get("/api/v1/report").status_code == 403 and client.get("/api/v1/report/view").status_code == 403
    Verifier.who = {"user_id": "admin1", "role": "it_admin"}
    assert client.get("/api/v1/report").status_code == 200


def test_a_disk_line_is_named_by_its_drive_in_the_page_and_the_spreadsheet():
    report = build.build(now=NOW, days=30, health=lambda: {"overall": "warn", "checks": [{"id": "disk:C:\\", "state": "warn", "code": "disk_low"}]})
    assert "check_disk:C:\\" in lines(report, "health")
    assert "พื้นที่ดิสก์ C:\\" in render.to_html(report, "th") and "Disk space C:\\" in render.to_csv(report, "en")
