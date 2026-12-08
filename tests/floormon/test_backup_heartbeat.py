"""T-45: the heartbeat says what is wrong and never calls silence "fine"."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from floormon.backup.heartbeat import Heartbeats, HeartbeatError, Job

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
DAY = timedelta(days=1)


def kinds(hb, now=NOW):
    return sorted((f["job"], f["kind"]) for f in hb.findings(now))


def fresh():
    hb = Heartbeats([Job("db", DAY)], clock=lambda: NOW)
    hb.restore_test(NOW - 10 * DAY, True)
    return hb


def test_a_job_that_never_reported_is_silent_not_fine():
    assert ("db", "silent") in kinds(fresh())


def test_on_time_and_normal_size_gives_no_finding():
    hb = fresh()
    for i in range(5, 0, -1):
        hb.report("db", NOW - i * DAY + timedelta(hours=-1), 1000, True)
    assert kinds(hb) == []


def test_late_failed_and_odd_size_are_each_named():
    hb = fresh()
    for i in range(6, 2, -1):
        hb.report("db", NOW - i * DAY, 1000, True)
    assert ("db", "late") in kinds(hb)                                         # last run was 3 days ago
    hb.report("db", NOW - timedelta(hours=1), 100, True)
    assert ("db", "size_odd") in kinds(hb) and ("db", "late") not in kinds(hb)
    hb.report("db", NOW - timedelta(minutes=5), 1000, False)
    assert ("db", "failed") in kinds(hb)


def test_the_restore_test_is_overdue_when_nobody_proved_a_restore_lately():
    hb = Heartbeats([Job("db", DAY)], restore_test_every=timedelta(days=30), clock=lambda: NOW)
    hb.report("db", NOW - timedelta(hours=1), 10, True)
    assert ("(all)", "restore_test_overdue") in kinds(hb)
    hb.restore_test(NOW - 40 * DAY, True)
    assert ("(all)", "restore_test_overdue") in kinds(hb)
    hb.restore_test(NOW - 2 * DAY, False)                                      # a failed test is not proof
    assert ("(all)", "restore_test_overdue") in kinds(hb)
    hb.restore_test(NOW - 2 * DAY + timedelta(minutes=5), True)
    assert ("(all)", "restore_test_overdue") not in kinds(hb)


def test_bad_reports_are_refused():
    hb = fresh()
    for args in (("other", NOW, 1, True), ("db", NOW.replace(tzinfo=None), 1, True), ("db", NOW, -1, True), ("db", NOW, True, True), ("db", NOW, 1, "yes"), ("db", "now", 1, True)):
        with pytest.raises(HeartbeatError):
            hb.report(*args)
    with pytest.raises(HeartbeatError):
        Heartbeats([])
    with pytest.raises(HeartbeatError):
        Heartbeats([Job("a", DAY), Job("a", DAY)])


def test_defects_found_by_the_checker_stay_fixed():                                                   # second check
    hb = fresh()
    for args in (("db", NOW + timedelta(days=3650), 1, True), ("db", NOW + timedelta(hours=1), 1, True)):
        with pytest.raises(HeartbeatError):
            hb.report(*args)                                                    # a report from the future cannot hide a backup that stopped
    with pytest.raises(HeartbeatError):
        hb.restore_test(NOW + timedelta(days=3650), True)
    with pytest.raises(HeartbeatError):
        hb.report(["db"], NOW, 1, True)
    for bad in (dict(jobs=[Job("a", timedelta(0))]), dict(jobs=[Job("a", DAY, timedelta(hours=-1))])):
        with pytest.raises(HeartbeatError):
            Heartbeats(**bad)
    with pytest.raises(HeartbeatError):
        hb.findings("x")
    hb.restore_test(NOW - 10 * DAY, True)
    hb.restore_test(NOW - 1 * DAY, False)
    assert ("(all)", "restore_test_failed") in kinds(hb)


def test_old_reports_arriving_late_do_not_push_out_the_newest_and_an_always_empty_backup_is_said():      # third check
    hb = fresh()
    hb.report("db", NOW - timedelta(hours=1), 1000, True)
    for i in range(60):
        hb.report("db", NOW - timedelta(days=100 + i), 1000, True)
    assert ("db", "late") not in kinds(hb)
    empty = Heartbeats([Job("db", DAY)], clock=lambda: NOW)
    empty.restore_test(NOW - DAY, True)
    for i in range(5, 0, -1):
        empty.report("db", NOW - timedelta(hours=i), 0, True)
    assert ("db", "always_empty") in kinds(empty)


def test_late_reports_from_the_past_cannot_push_out_the_newest_restore_proof_and_a_repeat_counts_once():       # T-45 checker round 1
    from datetime import datetime, timedelta, timezone
    from floormon.backup.heartbeat import Heartbeats, Job
    now = datetime(2026, 12, 8, tzinfo=timezone.utc)
    hb = Heartbeats([Job("files", timedelta(days=1), timedelta(hours=2))], restore_test_every=timedelta(days=90), clock=lambda: now)
    hb.restore_test(now - timedelta(hours=1), True)
    for n in range(60):
        hb.restore_test(now - timedelta(days=200 + n), False)                                            # 60 old failures arrive afterwards
    kinds = {f["kind"] for f in hb.findings(now)}
    assert "restore_test_overdue" not in kinds and "restore_test_failed" not in kinds
    for _ in range(5):
        hb.report("files", now - timedelta(hours=3), 1000, True)                                          # the same report five times
    assert len(hb._runs["files"]) == 1


def test_the_same_moment_with_other_numbers_is_refused_and_the_first_stands():                         # T-45 checker round 2
    from datetime import datetime, timedelta, timezone
    from floormon.backup.heartbeat import HeartbeatError, Heartbeats, Job
    now = datetime(2026, 12, 8, 12, tzinfo=timezone.utc)
    hb = Heartbeats([Job("j", timedelta(days=1))], clock=lambda: now)
    at = now - timedelta(hours=1)
    hb.report("j", at, 1000, True)
    hb.report("j", at, 1000, True)
    with pytest.raises(HeartbeatError):
        hb.report("j", at, 5, False)
    hb.restore_test(at, True)
    hb.restore_test(at, True)
    with pytest.raises(HeartbeatError):
        hb.restore_test(at, False)
    assert hb._runs["j"] == [(at, 1000, True)] and hb._restore_tests == [(at, True)]
