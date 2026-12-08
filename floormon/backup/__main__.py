"""    python -m floormon.backup backup                 take a backup now (database + configuration)
    python -m floormon.backup restore-test           restore the newest backup into a scratch database, compare, time it
    python -m floormon.backup status                 the last backup / restore test against RPO and RTO
    python -m floormon.backup copy --to D:\somewhere  copy the newest backup to another drive or share

Settings: FM_PG_HOST, FM_PG_PORT, FM_PG_DB, FM_PG_BACKUP_USER (default fm_backup), FM_PG_BACKUP_PASS_FILE
(default deploy\db\secrets\fm_backup_password), FM_PG_BIN (folder of pg_dump.exe).  The policy (RPO/RTO) is
data\backups\policy.json: {"rpo_hours":24,"rto_minutes":60,"restore_test_days":30,"keep":14}.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from floormon.backup.core import DEFAULT_BIN, Backups, BackupError, copy_off_machine

ROOT = Path(__file__).resolve().parents[2]


def make() -> Backups:
    from floormon.store.target import from_env
    user = os.getenv("FM_PG_BACKUP_USER", "fm_backup")
    target = from_env()
    return Backups(ROOT / "data" / "backups", host=target.host, port=target.port,
                   dbname=os.getenv("FM_PG_DB", "vissanix_uat"), user=user,
                   password_file=Path(os.getenv("FM_PG_BACKUP_PASS_FILE") or ROOT / "deploy" / "db" / "secrets" / f"{user}_password"),
                   bin_dir=Path(os.getenv("FM_PG_BIN") or DEFAULT_BIN), config_dir=ROOT / "data" / "setup" / "config")


def main(argv: list[str] | None = None) -> int:
    from floormon.envfile import load_dev_env
    load_dev_env()
    parser = argparse.ArgumentParser(prog="floormon.backup")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("backup")
    sub.add_parser("restore-test")
    sub.add_parser("status")
    sub.add_parser("copy").add_argument("--to", required=True)
    args = parser.parse_args(argv)
    backups = make()
    try:
        if args.cmd == "backup":
            result = backups.backup()
            print(f"ok: {result['file']} {result['size']} bytes, {result['tables']} tables, {result['seconds']} s")
        elif args.cmd == "restore-test":
            result = backups.restore_test()
            print(json.dumps({k: result[k] for k in result if k not in ("at",)}, indent=1))
            return 0 if result["ok"] else 1
        elif args.cmd == "status":
            print(json.dumps(backups.judge(), indent=1))
        else:
            newest = backups.newest_file()
            if not newest:
                print("no backup yet", file=sys.stderr)
                return 1
            print("copied to", copy_off_machine(newest, Path(args.to)))
        return 0
    except BackupError as exc:
        print("failed:", exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
