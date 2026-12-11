# schedule_backup.ps1 - run the VISSANIX backup every day as a Windows scheduled task.
#
# DRY RUN BY DEFAULT.  -Apply needs an elevated PowerShell.  The task runs as the local account fm-core
# (the service account), at the hour you give, and writes data\backups\.  It does not copy anywhere else:
# put a copy on another drive or share yourself (python -m floormon.backup copy --to <place>).
#
#   powershell -ExecutionPolicy Bypass -File scripts\ops\windows\schedule_backup.ps1 -At 02:30
#   ... -At 02:30 -Apply        ... -Remove -Apply
# ASCII only on purpose: Windows PowerShell 5.1 misreads UTF-8 without BOM.

param([string]$At = "02:30", [switch]$Apply, [switch]$Remove, [string]$Account = "fm-core")

$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent (Split-Path -Parent (Split-Path -Parent $PSScriptRoot))
$python = Join-Path $repo ".venv\Scripts\python.exe"
$name = "VISSANIX backup"
function Say($t) { Write-Host $t }

if ($Remove) {
    if ($Apply) { Unregister-ScheduledTask -TaskName $name -Confirm:$false; Say "Removed." } else { Say "PLAN  remove the scheduled task '$name'" ; Say "Nothing was changed." }
    exit 0
}
if ($At -notmatch '^([01]\d|2[0-3]):[0-5]\d$') { Write-Host "Use -At HH:MM" -ForegroundColor Red; exit 1 }
Say "PLAN  daily at $At as ${Account}: ${python} -m floormon.backup backup  (working folder $repo)"
Say "PLAN  rights: $Account needs read on deploy\db\secrets\fm_backup_password and modify on data\backups"
if (-not $Apply) { Say "Nothing was changed.  Add -Apply (elevated) to do it."; exit 0 }

$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) { Write-Host "Run this in an elevated PowerShell." -ForegroundColor Red; exit 1 }
$icacls = Join-Path $env:SystemRoot "System32\icacls.exe"
New-Item -ItemType Directory -Force -Path (Join-Path $repo "data\backups") | Out-Null
# A dump is the whole database: SYSTEM, Administrators, whoever runs this and the backup account only.
$me = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
& $icacls (Join-Path $repo "data\backups") /reset | Out-Null                 # drop rights somebody added by hand
& $icacls (Join-Path $repo "data\backups") /inheritance:r /grant:r "*S-1-5-18:(OI)(CI)F" "*S-1-5-32-544:(OI)(CI)F" "*${me}:(OI)(CI)F" "${Account}:(OI)(CI)M" | Out-Null
if ($LASTEXITCODE -ne 0) { throw "Could not restrict data\backups" }
& $icacls (Join-Path $repo "deploy\db\secrets\fm_backup_password") /grant "${Account}:(R)" | Out-Null
$vault = Join-Path $repo "data\executors\accounts.clixml"
$known = Import-Clixml $vault
if (-not $known.ContainsKey($Account)) { throw "No stored password for $Account" }
$cred = New-Object System.Management.Automation.PSCredential(".\$Account", $known[$Account])
$action = New-ScheduledTaskAction -Execute $python -Argument "-m floormon.backup backup" -WorkingDirectory $repo
$trigger = New-ScheduledTaskTrigger -Daily -At $At
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Hours 2)
Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Settings $settings -User $cred.UserName -Password $cred.GetNetworkCredential().Password -RunLevel Limited | Out-Null
Say "Done.  Task '$name' will run daily at $At."
