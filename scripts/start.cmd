@echo off
rem Double-click to start VISSANIX. The window stays open; close it or press Ctrl+C to stop.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1" %*
pause
