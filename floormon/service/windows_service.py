"""The VISSANIX Windows service: Windows starts it when the computer starts, with nobody signed in, and
starts it again if it stops.  It only hosts the supervisor (floormon/service/supervisor.py).

Installing, starting, removing (an elevated PowerShell, by the person who looks after this computer):

    scripts\\ops\\windows\\install_service.ps1            shows what it would do
    scripts\\ops\\windows\\install_service.ps1 -Apply     does it

This file can also be run directly (``python -m floormon.service.windows_service install|remove|start|stop``)
but the script above also sets the account, the file rights and the recovery actions.
"""
from __future__ import annotations

import logging
import threading

import servicemanager
import win32event
import win32service
import win32serviceutil

from floormon.service import host
from floormon.service.supervisor import Supervisor
from floormon.update.apply import UpdateGuard, Updater

NAME = "VISSANIX"


class _EventLogHandler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        try:
            servicemanager.LogInfoMsg(self.format(record))
        except Exception:  # noqa: BLE001
            pass


class VissanixService(win32serviceutil.ServiceFramework):
    _svc_name_ = NAME
    _svc_display_name_ = "VISSANIX IT monitor"
    _svc_description_ = "AI IT monitor for a small company: watches devices, tickets and files. Starts with the computer."

    def __init__(self, args) -> None:
        super().__init__(args)
        self._stopping = threading.Event()
        self._halt = win32event.CreateEvent(None, 0, 0, None)

    def SvcStop(self) -> None:
        self.ReportServiceStatus(win32service.SERVICE_STOP_PENDING, waitHint=60000)
        self._stopping.set()
        win32event.SetEvent(self._halt)

    def SvcDoRun(self) -> None:
        handler = _EventLogHandler()
        handler.setFormatter(logging.Formatter("VISSANIX: %(message)s"))
        logging.getLogger("floormon.service").addHandler(handler)
        logging.getLogger("floormon.service").setLevel(logging.INFO)
        servicemanager.LogMsg(servicemanager.EVENTLOG_INFORMATION_TYPE, servicemanager.PYS_SERVICE_STARTED, (self._svc_name_, ""))
        try:
            args = host.read_args()
        except ValueError as exc:
            servicemanager.LogErrorMsg(f"VISSANIX: the service settings are not valid ({exc}); not started")
            self.ReportServiceStatus(win32service.SERVICE_STOPPED, win32ExitCode=1)
            return
        worker = threading.Thread(target=lambda: Supervisor(lambda: host.LauncherChild(args), guard=UpdateGuard(Updater(host.REPO))).run(self._stopping), name="supervisor")
        worker.start()
        win32event.WaitForSingleObject(self._halt, win32event.INFINITE)
        worker.join(60)
        servicemanager.LogMsg(servicemanager.EVENTLOG_INFORMATION_TYPE, servicemanager.PYS_SERVICE_STOPPED, (self._svc_name_, ""))


if __name__ == "__main__":
    win32serviceutil.HandleCommandLine(VissanixService)
