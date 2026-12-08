"""Take a backup, prove it can be restored, and say whether that meets what the owner asked for.

    backup     pg_dump (custom format) of the database as the dedicated role ``fm_backup`` + a copy of the
               versioned configuration, a sha256 beside each, one line in data/backups/log.jsonl, old ones
               pruned.  The file holds business data: its folder is for the owner and the service account only.
    restore    restore that file into a scratch database (never into the live one), compare row counts,
               record how long it took, drop the scratch database.
    judge      the last good backup against RPO (how much data may be lost) and the last restore test
               against RTO (how long being down may take) and against how recent the test is.

The database password is read from a file and put in the child's environment only; it is never in a
command line, a log line or the report.  Errors are reported as short codes.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import time
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

DEFAULT_BIN = Path(r"C:\Program Files\PostgreSQL\15\bin")
POLICY_DEFAULT = {"rpo_hours": 24, "rto_minutes": 60, "restore_test_days": 30, "keep": 14}
SCRATCH = "cheng_restore_check"
SCRATCH_OK = re.compile(r"^[a-z][a-z0-9_]{0,40}$")
TABLE_OK = re.compile(r"^[a-z_][a-z0-9_]{0,60}$")
TIMEOUT = 1800


class BackupError(Exception):
    """A short code, never database output."""


class Backups:
    def __init__(self, folder: Path, *, host: str = "127.0.0.1", port: int = 5432, dbname: str = "vissanix_uat",
                 user: str = "fm_backup", password_file: Path | None = None, bin_dir: Path = DEFAULT_BIN,
                 config_dir: Path | None = None, clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                 run: Callable[..., Any] = subprocess.run) -> None:
        self.dir = Path(folder)
        self.host, self.port, self.dbname, self.user = host, port, dbname, user
        self.password_file = password_file
        self.bin = Path(bin_dir)
        self.config_dir = Path(config_dir) if config_dir else None
        self._now = clock
        self._run = run

    # ── plumbing ───────────────────────────────────────────────────────────
    @property
    def log_path(self) -> Path:
        return self.dir / "log.jsonl"

    def policy(self) -> dict:
        try:
            data = json.loads((self.dir / "policy.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        out = dict(POLICY_DEFAULT)
        for key, default in POLICY_DEFAULT.items():
            value = data.get(key) if isinstance(data, dict) else None
            if isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= 3650:
                out[key] = value
        return out

    def _env(self) -> dict:
        try:
            password = Path(self.password_file).read_text(encoding="utf-8").strip() if self.password_file else ""
        except OSError:
            raise BackupError("password_file_unreadable") from None
        keep = {k: v for k, v in os.environ.items() if k.upper() in ("SYSTEMROOT", "PATH", "TEMP", "TMP", "WINDIR")}
        return {**keep, "PGPASSWORD": password, "PGCONNECT_TIMEOUT": "10"}

    def _tool(self, name: str, *args: str, capture: bool = False) -> Any:
        exe = self.bin / f"{name}.exe"
        if not exe.is_file():
            raise BackupError("tool_missing")
        command = [str(exe), "-h", self.host, "-p", str(self.port), "-U", self.user, *args]
        try:
            return self._run(command, env=self._env(), capture_output=True, text=True, timeout=TIMEOUT, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            raise BackupError("timed_out") from None
        except OSError:
            raise BackupError("tool_failed") from None

    def _sql(self, db: str, sql: str) -> list[str]:
        done = self._tool("psql", "-d", db, "-Atc", sql)
        if done.returncode != 0:
            raise BackupError("query_failed")
        return [line for line in done.stdout.splitlines() if line != ""]

    def _log(self, entry: dict) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        with open(self.log_path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, sort_keys=True) + "\n")

    def entries(self) -> list[dict]:
        try:
            lines = self.log_path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        out = []
        for line in lines:
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
        return out

    @staticmethod
    def _sha(path: Path) -> str:
        digest = hashlib.sha256()
        with open(path, "rb") as handle:
            for block in iter(lambda: handle.read(1 << 20), b""):
                digest.update(block)
        return digest.hexdigest()

    def _tables(self) -> list[str]:
        names = self._sql(self.dbname, "select tablename from pg_tables where schemaname='public' order by 1")
        return [n for n in names if TABLE_OK.match(n)]

    def _counts(self, db: str, tables: list[str]) -> dict[str, int]:
        out = {}
        for table in tables:
            rows = self._sql(db, f'select count(*) from public."{table}"')  # the table name is checked against TABLE_OK (letters, digits, underscore) before it is used  # nosec B608
            out[table] = int(rows[0]) if rows else -1
        return out

    # ── backup ─────────────────────────────────────────────────────────────
    def backup(self) -> dict:
        started = time.monotonic()
        stamp = self._now().strftime("%Y%m%d_%H%M%S")
        self.dir.mkdir(parents=True, exist_ok=True)
        target = self.dir / f"cheng_{stamp}.dump"
        entry: dict = {"kind": "backup", "at": self._now().isoformat(timespec="seconds"), "file": target.name, "ok": False}
        try:
            tables = self._tables()
            before = self._counts(self.dbname, tables)
            done = self._tool("pg_dump", "-d", self.dbname, "-Fc", "-f", str(target))
            if done.returncode != 0 or not target.is_file() or target.stat().st_size == 0:
                target.unlink(missing_ok=True)
                raise BackupError("dump_failed")
            after = self._counts(self.dbname, tables)
            entry.update(sha256=self._sha(target), size=target.stat().st_size, tables=len(tables), counts_before=before, counts_after=after)
            if self.config_dir and self.config_dir.is_dir():
                entry["config"] = self._config_zip(stamp)
            entry["ok"] = True
        except BackupError as exc:
            entry["error"] = str(exc)
        entry["seconds"] = round(time.monotonic() - started, 1)
        self._log(entry)
        if entry["ok"]:
            self._prune()
        else:
            raise BackupError(entry["error"])
        return entry

    def _config_zip(self, stamp: str) -> str:
        path = self.dir / f"config_{stamp}.zip"
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
            for file in sorted(self.config_dir.rglob("*.json")):
                if file.is_file():
                    archive.write(file, file.relative_to(self.config_dir).as_posix())
        return path.name

    def _prune(self) -> None:
        keep = self.policy()["keep"]
        good = [e for e in self.entries() if e.get("kind") == "backup" and e.get("ok")]
        for old in good[:-keep]:
            for name in (old.get("file"), old.get("config")):
                if name and "/" not in name and "\\" not in name:
                    (self.dir / name).unlink(missing_ok=True)

    # ── restore test ───────────────────────────────────────────────────────
    def restore_test(self, file: str | None = None, scratch: str = SCRATCH) -> dict:
        if not SCRATCH_OK.match(scratch) or scratch == self.dbname:
            raise BackupError("scratch_name_bad")
        good = [e for e in self.entries() if e.get("kind") == "backup" and e.get("ok")]
        if not good:
            raise BackupError("no_backup")
        chosen = next((e for e in reversed(good) if file in (None, e["file"])), None)
        if not chosen:
            raise BackupError("no_such_backup")
        path = self.dir / chosen["file"]
        entry: dict = {"kind": "restore_test", "at": self._now().isoformat(timespec="seconds"), "file": chosen["file"], "ok": False}
        started = time.monotonic()
        try:
            if not path.is_file() or self._sha(path) != chosen["sha256"]:
                raise BackupError("backup_file_changed")
            self._sql("postgres", f'drop database if exists "{scratch}"')
            self._sql("postgres", f'create database "{scratch}" encoding \'UTF8\' template template0 lc_collate \'C\' lc_ctype \'C\'')
            try:
                done = self._tool("pg_restore", "-d", scratch, "--no-owner", "--no-acl", "--exit-on-error", str(path))
                if done.returncode != 0:
                    raise BackupError("restore_failed")
                restored = self._counts(scratch, list(chosen["counts_after"]))
            finally:
                try:
                    self._sql("postgres", f'drop database if exists "{scratch}"')
                except BackupError:
                    entry["scratch_left_behind"] = scratch
            entry["rto_seconds"] = round(time.monotonic() - started, 1)
            entry.update(self._compare(chosen, restored))
            entry["ok"] = not entry["mismatch"]
            if entry["mismatch"]:
                entry["error"] = "counts_differ"
        except BackupError as exc:
            entry["error"] = str(exc)
            entry["rto_seconds"] = round(time.monotonic() - started, 1)
        self._log(entry)
        return entry

    @staticmethod
    def _compare(backup: dict, restored: dict[str, int]) -> dict:
        """A table whose count did not change while the dump ran must be restored exactly; a table that was
        growing must come back with a count between what it had before and after."""
        mismatch, moving = [], []
        for table, after in backup["counts_after"].items():
            before = backup["counts_before"].get(table, after)
            got = restored.get(table, -1)
            if before == after:
                if got != after:
                    mismatch.append(table)
            else:
                moving.append(table)
                if not (min(before, after) <= got <= max(before, after)):
                    mismatch.append(table)
        return {"tables_checked": len(backup["counts_after"]), "moving": sorted(moving), "mismatch": sorted(mismatch)}

    # ── judging ────────────────────────────────────────────────────────────
    def judge(self) -> dict:
        """Every number the owner set against what really happened.  state: ok / warn / bad / unknown."""
        policy = self.policy()
        now = self._now()
        entries = self.entries()
        last_backup = next((e for e in reversed(entries) if e.get("kind") == "backup" and e.get("ok")), None)
        last_test = next((e for e in reversed(entries) if e.get("kind") == "restore_test"), None)
        last_good_test = next((e for e in reversed(entries) if e.get("kind") == "restore_test" and e.get("ok")), None)
        problems: list[str] = []
        out: dict = {"policy": policy, "backups_kept": sum(1 for e in entries if e.get("kind") == "backup" and e.get("ok"))}
        if not last_backup:
            return {**out, "state": "bad", "problems": ["no_backup"]}
        age = now - datetime.fromisoformat(last_backup["at"])
        out["last_backup_age_hours"] = round(age.total_seconds() / 3600, 1)
        if age > timedelta(hours=policy["rpo_hours"]):
            problems.append("rpo_exceeded")
        if not last_good_test:
            problems.append("never_restore_tested")
        else:
            out["last_restore_test_age_days"] = round((now - datetime.fromisoformat(last_good_test["at"])).total_seconds() / 86400, 1)
            out["measured_rto_minutes"] = round(last_good_test["rto_seconds"] / 60, 1)
            if now - datetime.fromisoformat(last_good_test["at"]) > timedelta(days=policy["restore_test_days"]):
                problems.append("restore_test_old")
            if last_good_test["rto_seconds"] > policy["rto_minutes"] * 60:
                problems.append("rto_exceeded")
        if last_test and not last_test.get("ok"):
            problems.append("last_restore_test_failed")
        bad = {"rpo_exceeded", "last_restore_test_failed", "rto_exceeded"}
        state = "bad" if bad & set(problems) else ("warn" if problems else "ok")
        return {**out, "state": state, "problems": problems}

    def newest_file(self) -> Path | None:
        entry = next((e for e in reversed(self.entries()) if e.get("kind") == "backup" and e.get("ok")), None)
        return self.dir / entry["file"] if entry else None


def copy_off_machine(source: Path, destination: Path) -> Path:
    """Copy a backup to another drive or a network share.  The caller picks the place; nothing is guessed.
    A backup that lives only on the computer it protects is not a backup."""
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    out = destination / source.name
    shutil.copy2(source, out)
    if hashlib.sha256(out.read_bytes()).hexdigest() != hashlib.sha256(Path(source).read_bytes()).hexdigest():
        out.unlink(missing_ok=True)
        raise BackupError("copy_differs")
    return out
