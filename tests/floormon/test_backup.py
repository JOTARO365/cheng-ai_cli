"""
tests/floormon/test_backup.py
-----------------------------
T-100: backups, restore tests, and RPO/RTO judged against what really happened.

Part 1 needs nothing (a pretend pg_dump).  Part 2 runs the real pg_dump / pg_restore against a database on
127.0.0.1:5434 (the separate cluster made for the move to Windows) and is skipped when that is not running.

Run:
    .venv/Scripts/python.exe -m pytest tests/floormon/test_backup.py -q
"""
from __future__ import annotations

import json
import socket
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from floormon.backup.core import POLICY_DEFAULT, Backups, BackupError, copy_off_machine
from floormon.health import checks

NOW = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)


class Result:
    def __init__(self, code=0, out=""):
        self.returncode, self.stdout, self.stderr = code, out, ""


def fake_backups(tmp_path, *, clock=lambda: NOW, counts=None, dump_ok=True, restore_ok=True, restored=None):
    """A Backups whose database tools are pretend.  *counts* is what the live tables hold."""
    counts = counts if counts is not None else {"a": 3, "b": 5}
    seen = []
    bindir = tmp_path / "bin"
    bindir.mkdir(parents=True, exist_ok=True)
    for tool in ("psql", "pg_dump", "pg_restore"):
        (bindir / f"{tool}.exe").write_text("x")
    secret = tmp_path / "pw"
    secret.write_text("S3cretPassw0rd\n")

    def run(command, env=None, **kw):
        seen.append((command, dict(env or {})))
        tool = Path(command[0]).stem
        if tool == "pg_dump":
            if not dump_ok:
                return Result(1)
            Path(command[command.index("-f") + 1]).write_bytes(b"PGDMP-fake-contents")
            return Result(0)
        if tool == "pg_restore":
            return Result(0 if restore_ok else 1)
        sql = command[command.index("-c") if "-c" in command else command.index("-Atc") + 1]
        sql = command[-1]
        if "from pg_tables" in sql:
            return Result(0, "\n".join(counts))
        if sql.startswith("select count(*) from public."):
            name = sql.split('"')[1]
            db = command[command.index("-d") + 1]
            source = counts if db == "vissanix_uat" else (restored if restored is not None else counts)
            return Result(0, str(source[name]))
        return Result(0, "")

    return Backups(tmp_path / "backups", user="fm_backup", password_file=secret, bin_dir=bindir, clock=clock, run=run,
                   config_dir=None), seen


# ── backup ──────────────────────────────────────────────────────────────────

def test_a_backup_is_written_logged_and_hashed(tmp_path):
    backups, seen = fake_backups(tmp_path)
    entry = backups.backup()
    assert entry["ok"] and entry["sha256"] and entry["size"] > 0 and entry["tables"] == 2
    assert (backups.dir / entry["file"]).is_file() and backups.entries()[-1]["file"] == entry["file"]


def test_the_password_is_only_in_the_environment_of_the_tool_never_in_a_command_or_the_log(tmp_path):
    backups, seen = fake_backups(tmp_path)
    backups.backup()
    for command, env in seen:
        assert not any("S3cretPassw0rd" in part for part in command)
        assert env.get("PGPASSWORD") == "S3cretPassw0rd"
    assert "S3cretPassw0rd" not in backups.log_path.read_text()


def test_a_failed_dump_leaves_no_file_and_is_logged_as_failed(tmp_path):
    backups, _ = fake_backups(tmp_path, dump_ok=False)
    with pytest.raises(BackupError, match="dump_failed"):
        backups.backup()
    assert list(backups.dir.glob("*.dump")) == [] and backups.entries()[-1]["ok"] is False


def test_a_missing_tool_or_password_file_is_a_short_code(tmp_path):
    backups, _ = fake_backups(tmp_path)
    (backups.bin / "pg_dump.exe").unlink()
    with pytest.raises(BackupError, match="tool_missing"):
        backups.backup()
    backups, _ = fake_backups(tmp_path / "x")
    backups.password_file = tmp_path / "nope"
    with pytest.raises(BackupError, match="password_file_unreadable"):
        backups.backup()


def test_only_the_newest_few_backups_are_kept(tmp_path):
    times = iter(NOW + timedelta(minutes=i) for i in range(40))
    backups, _ = fake_backups(tmp_path, clock=lambda: next(times))
    (backups.dir).mkdir(parents=True)
    (backups.dir / "policy.json").write_text(json.dumps({"keep": 3}))
    for _ in range(5):
        backups.backup()
    assert len(list(backups.dir.glob("*.dump"))) == 3


def test_policy_ignores_nonsense_and_keeps_defaults(tmp_path):
    backups, _ = fake_backups(tmp_path)
    backups.dir.mkdir(parents=True)
    (backups.dir / "policy.json").write_text(json.dumps({"rpo_hours": -5, "rto_minutes": "x", "keep": True, "restore_test_days": 7}))
    assert backups.policy() == {**POLICY_DEFAULT, "restore_test_days": 7}


# ── restore test ────────────────────────────────────────────────────────────

def test_a_restore_that_matches_passes_and_records_how_long_it_took(tmp_path):
    backups, _ = fake_backups(tmp_path)
    backups.backup()
    result = backups.restore_test()
    assert result["ok"] and result["mismatch"] == [] and result["tables_checked"] == 2 and "rto_seconds" in result


def test_a_restore_with_missing_rows_fails(tmp_path):
    backups, _ = fake_backups(tmp_path, restored={"a": 3, "b": 4})
    backups.backup()
    result = backups.restore_test()
    assert not result["ok"] and result["mismatch"] == ["b"] and result["error"] == "counts_differ"


def test_a_table_that_grew_during_the_dump_may_come_back_anywhere_between(tmp_path):
    entry = {"counts_before": {"a": 10, "b": 5}, "counts_after": {"a": 14, "b": 5}}
    assert Backups._compare(entry, {"a": 12, "b": 5})["mismatch"] == []
    assert Backups._compare(entry, {"a": 9, "b": 5})["mismatch"] == ["a"]
    assert Backups._compare(entry, {"a": 12, "b": 4})["mismatch"] == ["b"]


def test_a_backup_file_changed_after_it_was_taken_is_not_restored(tmp_path):
    backups, _ = fake_backups(tmp_path)
    entry = backups.backup()
    (backups.dir / entry["file"]).write_bytes(b"tampered")
    result = backups.restore_test()
    assert not result["ok"] and result["error"] == "backup_file_changed"


def test_the_scratch_database_can_never_be_the_live_one(tmp_path):
    backups, _ = fake_backups(tmp_path)
    backups.backup()
    for name in ("vissanix_uat", "x; drop database vissanix_uat", "VISSANIX_UAT", ""):
        with pytest.raises(BackupError, match="scratch_name_bad"):
            backups.restore_test(scratch=name)


def test_no_backup_means_no_restore_test(tmp_path):
    backups, _ = fake_backups(tmp_path)
    with pytest.raises(BackupError, match="no_backup"):
        backups.restore_test()


# ── RPO / RTO ───────────────────────────────────────────────────────────────

def at(tmp_path, when, **kw):
    return fake_backups(tmp_path, clock=lambda: when, **kw)[0]


def test_judging_a_fresh_backup_with_a_fresh_passing_restore_test_is_ok(tmp_path):
    backups = at(tmp_path, NOW)
    backups.backup()
    backups.restore_test()
    verdict = backups.judge()
    assert verdict["state"] == "ok" and verdict["problems"] == [] and "measured_rto_minutes" in verdict


def test_nothing_taken_yet_is_bad_here_and_unknown_in_health(tmp_path):
    backups = at(tmp_path, NOW)
    assert backups.judge() == {"policy": POLICY_DEFAULT, "backups_kept": 0, "state": "bad", "problems": ["no_backup"]}
    assert checks.backups(backups.judge)["state"] == "unknown"                  # setup not done is not "fine", and not an incident
    assert checks.backups(None)["state"] == "unknown"


def test_a_backup_older_than_the_rpo_is_bad(tmp_path):
    backups = at(tmp_path, NOW)
    backups.backup()
    backups.restore_test()
    later = at(tmp_path, NOW + timedelta(hours=25))
    verdict = later.judge()
    assert verdict["state"] == "bad" and "rpo_exceeded" in verdict["problems"]
    assert checks.backups(later.judge)["state"] == "bad"


def test_a_backup_never_restore_tested_is_a_warning(tmp_path):
    backups = at(tmp_path, NOW)
    backups.backup()
    assert backups.judge()["state"] == "warn" and backups.judge()["problems"] == ["never_restore_tested"]


def test_an_old_restore_test_is_a_warning_and_a_failed_one_is_bad(tmp_path):
    backups = at(tmp_path, NOW)
    backups.backup()
    backups.restore_test()
    assert at(tmp_path, NOW + timedelta(days=31)).judge()["problems"].count("restore_test_old") == 1
    bad = fake_backups(tmp_path / "f", restored={"a": 0, "b": 0})[0]
    bad.backup()
    bad.restore_test()
    assert bad.judge()["state"] == "bad" and "last_restore_test_failed" in bad.judge()["problems"]


def test_a_restore_slower_than_the_rto_is_bad(tmp_path):
    backups = at(tmp_path, NOW)
    backups.backup()
    backups.restore_test()
    lines = backups.log_path.read_text().splitlines()
    last = json.loads(lines[-1])
    last["rto_seconds"] = 61 * 60
    backups.log_path.write_text("\n".join([*lines[:-1], json.dumps(last)]) + "\n")
    verdict = backups.judge()
    assert verdict["state"] == "bad" and "rto_exceeded" in verdict["problems"]


def test_a_log_with_a_broken_line_still_reads(tmp_path):
    backups = at(tmp_path, NOW)
    backups.backup()
    with open(backups.log_path, "a") as handle:
        handle.write("{not json\n")
    assert len(backups.entries()) == 1


def test_copying_off_the_machine_checks_the_copy(tmp_path):
    backups = at(tmp_path, NOW)
    entry = backups.backup()
    out = copy_off_machine(backups.dir / entry["file"], tmp_path / "other_drive")
    assert out.read_bytes() == (backups.dir / entry["file"]).read_bytes()


# ── the real thing: pg_dump / pg_restore against the separate cluster ──────

def _cluster_up() -> bool:
    try:
        with socket.create_connection(("127.0.0.1", 5434), timeout=1):
            return True
    except OSError:
        return False


ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.skipif(not _cluster_up() or not (ROOT / "deploy/db/secrets/pg_superuser_password").is_file(),
                    reason="the database on 127.0.0.1:5434 is not running")
def test_a_real_backup_restores_into_a_scratch_database_and_matches(tmp_path):
    backups = Backups(tmp_path / "b", port=5434, user="postgres", password_file=ROOT / "deploy/db/secrets/pg_superuser_password",
                      run=subprocess.run)
    entry = backups.backup()
    assert entry["ok"] and entry["tables"] >= 20
    result = backups.restore_test()
    assert result["ok"], result
    assert result["tables_checked"] == entry["tables"] and result["rto_seconds"] < 120
    assert backups.judge()["state"] == "ok"
    names = backups._sql("postgres", "select datname from pg_database where datname like 'cheng_restore%'")
    assert names == []                                                          # the scratch database is gone
