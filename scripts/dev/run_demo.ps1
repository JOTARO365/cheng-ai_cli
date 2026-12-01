# run_demo.ps1 - start the VISSANIC demo server (R.P.D. floors, lab simulation, mock API).
# Local demo only: binds 127.0.0.1, stub login + mock API are refused on any other host.
# Usage (from repo root):  powershell -ExecutionPolicy Bypass -File scripts\dev\run_demo.ps1
# Stop: Ctrl+C in this window.
# ASCII only on purpose: Windows PowerShell 5.1 misreads UTF-8 without BOM.

$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
Set-Location $repo

$busy = Get-NetTCPConnection -LocalPort 8765 -State Listen -ErrorAction SilentlyContinue
if ($busy) {
    Write-Host "Port 8765 is already in use (PID $($busy.OwningProcess)). Stop that server first." -ForegroundColor Red
    exit 1
}

$env:FM_DEV_STUB_AUTH     = "1"   # fake login, loopback only
$env:FM_MOCK_API          = "1"   # /api/v1 mock routes for features without a backend yet
$env:FM_PROBE_INTERVAL_S  = "2"
$env:FM_MONITOR_FLOORS    = "rpd/rpd1,rpd/rpd2,rpd/rpd3"
$env:FM_LAB_SCENARIO      = "floormon/lab/scenarios/rpd_all_ok.json"
$env:FM_FLOOR_AI          = "codex"  # "add floor": Codex CLI draws rooms from a picture (sent to OpenAI)

Write-Host ""
Write-Host "VISSANIC demo server -> http://127.0.0.1:8765" -ForegroundColor Cyan
Write-Host "  App (blueprint):  http://127.0.0.1:8765/viewer/app.html?building=rpd"
Write-Host "  Classic viewer:   http://127.0.0.1:8765/viewer/index.html?building=rpd"
Write-Host "  Break a device (2nd window): .\.venv\Scripts\python.exe -m floormon.lab down sw-core --scenario $env:FM_LAB_SCENARIO"
Write-Host "  Bring it back:               .\.venv\Scripts\python.exe -m floormon.lab up sw-core --scenario $env:FM_LAB_SCENARIO"
Write-Host "  Clear all breaks:            .\.venv\Scripts\python.exe -m floormon.lab reset --scenario $env:FM_LAB_SCENARIO"
Write-Host ""

& .\.venv\Scripts\python.exe -m floormon.server.run
