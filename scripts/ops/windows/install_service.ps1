# install_service.ps1 - make VISSANIX start with this computer, as the Windows service "VISSANIX".
#
# DRY RUN BY DEFAULT: it only says what it would do.  Add -Apply to do it; that needs an elevated
# PowerShell, and it is for the owner or the person who looks after this computer to run.
# It never prints a password.  It does not start the service; do that yourself when you are ready:
#   Start-Service VISSANIX
#
#   powershell -ExecutionPolicy Bypass -File scripts\ops\windows\install_service.ps1
#   powershell -ExecutionPolicy Bypass -File scripts\ops\windows\install_service.ps1 -Apply
#   ... -Apply -Lan            also open the staff door (floormon.launch --lan)
#   ... -Uninstall -Apply      stop and remove the service (data and logs are kept)
#
# The service runs as the local account fm-core (made by setup_executors.ps1 -CreateAccounts), not as
# SYSTEM.  That account gets modify rights on the data folder and read rights on exactly two secret
# files (the database passwords of fm_control and fm_audit_writer), nothing else in deploy\db\secrets.
# Starting before the database is up is fine: the supervisor tries again (docs\SERVICE.md).
# ASCII only on purpose: Windows PowerShell 5.1 misreads UTF-8 without BOM.

param([switch]$Apply, [switch]$Lan, [switch]$Uninstall, [string]$Account = "fm-core")

$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent (Split-Path -Parent (Split-Path -Parent $PSScriptRoot))
$python = Join-Path $repo ".venv\Scripts\python.exe"
$name = "VISSANIX"
$secrets = Join-Path $repo "deploy\db\secrets"
$needed = @("fm_control_password", "fm_audit_writer_password")
$vault = Join-Path $repo "data\executors\accounts.clixml"
$icacls = Join-Path $env:SystemRoot "System32\icacls.exe"
$sc = Join-Path $env:SystemRoot "System32\sc.exe"

function Say($text) { Write-Host $text }
function Run($text, [scriptblock]$action) {
    if ($Apply) { Say ("DO   " + $text); & $action } else { Say ("PLAN " + $text) }
}

if ($Apply) {
    $admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
             ).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    if (-not $admin) { Write-Host "Run this in an elevated PowerShell (Run as administrator)." -ForegroundColor Red; exit 1 }
}
if (-not (Test-Path $python)) { Write-Host "Python environment not found: $python" -ForegroundColor Red; exit 1 }

if ($Uninstall) {
    Run "stop the service $name if it runs" { if (Get-Service $name -ErrorAction SilentlyContinue) { Stop-Service $name -Force -ErrorAction SilentlyContinue } }
    Run "remove the service $name (data and logs are kept)" { & $python -m floormon.service.windows_service remove | Out-Null }
    if (-not $Apply) { Say "Nothing was changed.  Add -Apply (elevated) to do the steps above." }
    exit 0
}

# 1. what must be true before
$pywin = & $python -c "import win32serviceutil" 2>&1
if ($LASTEXITCODE -ne 0) { Write-Host "pywin32 is not installed in the Python environment (requirements.txt)." -ForegroundColor Red; exit 1 }
if (-not (Get-LocalUser -Name $Account -ErrorAction SilentlyContinue)) {
    Write-Host "The account $Account does not exist.  Run scripts\ops\windows\setup_executors.ps1 -Apply -CreateAccounts first." -ForegroundColor Red
    if ($Apply) { exit 1 }
}
foreach ($file in $needed) {
    if (-not (Test-Path (Join-Path $secrets $file))) { Write-Host "Missing secret file: $file (docs\DB_SETUP.md)" -ForegroundColor Yellow }
}
if (Get-Service $name -ErrorAction SilentlyContinue) { Say "ok   the service $name exists already (it will be reconfigured, not duplicated)" }

# 2. the launcher arguments the service uses (checked again by the service when it starts)
$args = @()
if ($Lan) { $args += "--lan" }
Run "write data\service\settings.json with the launcher arguments: $($args -join ' ')" {
    $folder = Join-Path $repo "data\service"
    New-Item -ItemType Directory -Force -Path $folder | Out-Null
    (@{ args = $args } | ConvertTo-Json -Compress) | Set-Content -Encoding ASCII -Path (Join-Path $folder "settings.json")
}

# 3. the program folder: whoever can change the code decides what the service and the staff-PC
#    agent run, so only administrators, SYSTEM and the person installing may write there
$readers = @("fm-core", "fm-lane", "fm-exec-accounts", "fm-exec-workspace", "fm-exec-notify", "fm-exec-probe", $Account) |
    Select-Object -Unique | Where-Object { Get-LocalUser -Name $_ -ErrorAction SilentlyContinue }
$operator = [Security.Principal.WindowsIdentity]::GetCurrent().Name
Run "lock the program folder $repo (write: Administrators, SYSTEM, $operator, and $Account for updates; read: $($readers -join ', '))" {
    New-Item -ItemType Directory -Force -Path (Join-Path $repo "data") | Out-Null
    & (Join-Path $PSScriptRoot "lock_program_folder.ps1") -Folder $repo -Operator $operator -Readers $readers -Writer $Account `
        -DataFolders (Join-Path $repo "data") -SecretFolders $secrets -Apply
}

# 4. rights for the account: modify on data, read on the two password files, nothing more
Run "give $Account modify rights on the data folder" {
    New-Item -ItemType Directory -Force -Path (Join-Path $repo "data\logs") | Out-Null
    & $icacls (Join-Path $repo "data") /grant "${Account}:(OI)(CI)M" | Out-Null
}
foreach ($file in $needed) {
    Run "give $Account read rights on deploy\db\secrets\$file only" {
        & $icacls (Join-Path $secrets $file) /grant "${Account}:(R)" | Out-Null
    }
}

# 5. the service itself
Run "install the service $name (starts automatically with the computer, delayed)" {
    & $python -m floormon.service.windows_service --startup delayed install | Out-Null
}
Run "run the service as $Account (its password is read from the protected file made by setup_executors.ps1, passed in the process environment, never printed)" {
    if (-not (Test-Path $vault)) { throw "Missing $vault" }
    $known = Import-Clixml $vault
    if (-not $known.ContainsKey($Account)) { throw "No stored password for $Account" }
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($known[$Account])
    try {
        $env:VISSANIX_SERVICE_PW = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
        $env:VISSANIX_SERVICE_ACCOUNT = ".\$Account"
        & $python -c "import os, win32service as s, win32serviceutil as u; h = s.OpenSCManager(None, None, s.SC_MANAGER_ALL_ACCESS); x = s.OpenService(h, 'VISSANIX', s.SERVICE_ALL_ACCESS); s.ChangeServiceConfig(x, s.SERVICE_NO_CHANGE, s.SERVICE_NO_CHANGE, s.SERVICE_NO_CHANGE, None, None, 0, None, os.environ['VISSANIX_SERVICE_ACCOUNT'], os.environ['VISSANIX_SERVICE_PW'], None)"
        if ($LASTEXITCODE -ne 0) { throw "Could not set the service account" }
    } finally {
        Remove-Item Env:\VISSANIX_SERVICE_PW -ErrorAction SilentlyContinue
        Remove-Item Env:\VISSANIX_SERVICE_ACCOUNT -ErrorAction SilentlyContinue
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
    }
}
Run "when the service stops by itself, Windows starts it again after 1 minute (three times, then a wait of a day resets the count)" {
    & $sc failure $name reset= 86400 actions= restart/60000/restart/60000/restart/60000 | Out-Null
}

Say ""
if ($Apply) {
    Say "Done.  Not started.  When you are ready:  Start-Service $name"
    Say "Logs: data\logs\service.log (the supervisor) and data\logs (the parts).  Windows Event Log, source VISSANIX."
} else {
    Say "Nothing was changed.  Add -Apply (elevated) to do the steps above."
}
