# start.ps1 - start VISSANIX on this machine (real sign-in, PostgreSQL, team chat).
# Usage, from anywhere:  powershell -ExecutionPolicy Bypass -File scripts\start.ps1
# Options are passed on: --no-sample  --floor-ai  --lan [address]  --lan-port 8443
#                        --port 8785  --chat-port 8766
# Stop with Ctrl+C in this window.  See docs\RUNNING.md.
# ASCII only on purpose: Windows PowerShell 5.1 misreads UTF-8 without BOM.

$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent $PSScriptRoot
Set-Location $repo

$python = Join-Path $repo ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    Write-Host "Python environment not found: $python (docs\RUNNING.md)" -ForegroundColor Red
    exit 1
}

# Only this system's own database container is ever touched.
if (Get-Command docker -ErrorAction SilentlyContinue) {
    $ErrorActionPreference = "Continue"
    $running = docker inspect -f "{{.State.Running}}" cheng_pg 2>$null
    if ($running -eq "false") {
        Write-Host "Starting the database container cheng_pg ..."
        docker start cheng_pg | Out-Null
        for ($i = 0; $i -lt 30; $i++) {
            if ((docker inspect -f "{{.State.Health.Status}}" cheng_pg 2>$null) -eq "healthy") { break }
            Start-Sleep -Seconds 2
        }
    } elseif (-not $running) {
        Write-Host "Docker does not show a cheng_pg container. Is Docker Desktop running?" -ForegroundColor Yellow
    }
    $ErrorActionPreference = "Stop"
}

& $python -m floormon.launch @args
exit $LASTEXITCODE
