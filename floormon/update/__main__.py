"""    python -m floormon.update keygen --out DIR           make a signing key pair (keep private.key away from this computer)
    python -m floormon.update build --version 1.0.1 --key PRIVATE --out update.zip
    python -m floormon.update verify update.zip
    python -m floormon.update apply update.zip           verify, write, check; undo by itself on any failure
    python -m floormon.update status | confirm | rollback
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

from floormon.update import package as pkg
from floormon.update.apply import UpdateError, Updater

ROOT = Path(__file__).resolve().parents[2]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="floormon.update")
    sub = parser.add_subparsers(dest="cmd", required=True)
    keygen = sub.add_parser("keygen")
    keygen.add_argument("--out", required=True)
    build = sub.add_parser("build")
    build.add_argument("--version", required=True)
    build.add_argument("--key", required=True)
    build.add_argument("--out", required=True)
    build.add_argument("--delete", nargs="*", default=[])
    for name in ("verify", "apply"):
        sub.add_parser(name).add_argument("package")
    for name in ("status", "confirm", "rollback"):
        sub.add_parser(name)
    args = parser.parse_args(argv)
    try:
        if args.cmd == "keygen":
            out = Path(args.out).resolve()
            if ROOT in (out, *out.parents):
                print("refused: keep the private key outside this program's folder", file=sys.stderr)
                return 2
            out.mkdir(parents=True, exist_ok=True)
            private, public = pkg.make_keypair()
            (out / "private.key").write_text(private, encoding="ascii")
            (out / "public.key").write_text(public, encoding="ascii")
            print(f"written to {out}: keep private.key safe and away from the computers that install updates;")
            print(f"copy public.key to deploy\\update\\trusted_public.key on each computer.")
            return 0
        if args.cmd == "build":
            tracked = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.splitlines()
            files = pkg.collect(ROOT, tracked)
            pkg.build(files, args.version, Path(args.out), pkg.load_private_key(Path(args.key)), delete=args.delete)
            print(f"{args.out}: version {args.version}, {len(files)} files")
            return 0
        updater = Updater(ROOT)
        if args.cmd == "verify":
            package = updater.verify(Path(args.package))
            print(f"ok: version {package.version}, {len(package.files)} files, {len(package.delete)} to delete")
        elif args.cmd == "apply":
            print(updater.apply(Path(args.package)))
            print("written. The system restarts by itself and confirms the update after it has run well; `rollback` undoes it.")
        elif args.cmd == "status":
            print(updater.status())
        elif args.cmd == "confirm":
            print(updater.confirm())
        else:
            print(updater.rollback())
        return 0
    except (UpdateError, pkg.PackageError) as exc:
        print("refused:", exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
