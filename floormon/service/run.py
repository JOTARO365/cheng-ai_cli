"""Run the supervisor in this window (for trying it, and for a scheduled task):

    .venv\\Scripts\\python.exe -m floormon.service.run

Ctrl+C stops it and the system it started.  The Windows service
(floormon/service/windows_service.py) runs the same supervisor.
"""
from __future__ import annotations

import logging
import sys
import threading

from floormon.service import host
from floormon.service.supervisor import Supervisor
from floormon.update.apply import UpdateGuard, Updater


def run(stop: threading.Event, args: list[str] | None = None) -> None:
    chosen = host.read_args() if args is None else args
    Supervisor(lambda: host.LauncherChild(chosen), guard=UpdateGuard(Updater(host.REPO))).run(stop)


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    stop = threading.Event()
    try:
        worker = threading.Thread(target=run, args=(stop,), daemon=True)
        worker.start()
        while worker.is_alive():
            worker.join(0.5)
    except KeyboardInterrupt:
        logging.info("stopping ...")
        stop.set()
        worker.join(30)
    except ValueError as exc:
        print("cannot start:", exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
