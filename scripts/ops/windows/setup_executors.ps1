# setup_executors.ps1 - the Windows accounts and key files for the doers (docs\EXECUTORS.md).
#
# DRY RUN BY DEFAULT: it only says what it would do.  Add -Apply to do it; that needs an elevated
# PowerShell, and it is for the owner or the person who looks after this computer to run.
# It never prints a password or a key.
#
#   powershell -ExecutionPolicy Bypass -File scripts\ops\windows\setup_executors.ps1
#   powershell -ExecutionPolicy Bypass -File scripts\ops\windows\setup_executors.ps1 -Apply
#   ... -Apply -CreateAccounts     also makes the local accounts (otherwise it only checks they exist)
#
# What it sets up:
#   - one local account for the control plane (fm-core) and one for each kind of doer
#     (fm-exec-accounts, fm-exec-workspace, fm-exec-notify, fm-exec-probe), and one for the AI
#     runner (fm-lane).  None of them can sign in at the keyboard or over the network; each gets a
#     long random password that is kept only in a file protected for the administrator who ran this
#     (DPAPI).  Starting the programs under these accounts is a later step.
#   - a folder of key files, data\executors\keys, one key per kind of doer, readable only by fm-core,
#     that doer's own account, SYSTEM and Administrators.  The AI runner (fm-lane) reads none.
# ASCII only on purpose: Windows PowerShell 5.1 misreads UTF-8 without BOM.

param([switch]$Apply, [switch]$CreateAccounts)

$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent (Split-Path -Parent (Split-Path -Parent $PSScriptRoot))
$keys = Join-Path $repo "data\executors\keys"
$kinds = @("accounts", "workspace", "notify", "probe")
$accounts = @("fm-core", "fm-lane") + ($kinds | ForEach-Object { "fm-exec-$_" })
$python = Join-Path $repo ".venv\Scripts\python.exe"

function Say($text) { Write-Host $text }
function Run($text, [scriptblock]$action) {
    if ($Apply) { Say ("DO   " + $text); & $action } else { Say ("PLAN " + $text) }
}

if ($Apply) {
    $admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
             ).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    if (-not $admin) { Write-Host "Run this in an elevated PowerShell (Run as administrator)." -ForegroundColor Red; exit 1 }
    if (-not (Test-Path $python)) { Write-Host "Python environment not found: $python" -ForegroundColor Red; exit 1 }
}

# 1. the accounts
foreach ($name in $accounts) {
    $exists = [bool](Get-LocalUser -Name $name -ErrorAction SilentlyContinue)
    if ($exists) { Say "ok   account $name exists"; continue }
    if (-not $CreateAccounts) { Say "MISSING account $name (add -CreateAccounts to make it)"; continue }
    Run "create the local account $name (random password, no interactive or network sign-in)" {
        $bytes = New-Object byte[] 48
        [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
        $plain = [Convert]::ToBase64String($bytes)
        $secure = ConvertTo-SecureString $plain -AsPlainText -Force
        New-LocalUser -Name $name -Password $secure -PasswordNeverExpires -UserMayNotChangePassword `
            -Description "VISSANIX service account (docs\EXECUTORS.md)" | Out-Null
        # kept for the administrator who ran this, protected by DPAPI; never shown
        $vault = Join-Path $repo "data\executors\accounts.clixml"
        New-Item -ItemType Directory -Force -Path (Split-Path $vault) | Out-Null
        $known = @{}
        if (Test-Path $vault) { $known = Import-Clixml $vault }
        $known[$name] = $secure
        $known | Export-Clixml $vault
        $plain = $null
    }
}

# 2. the key folder, closed before any key is written into it
$icacls = Join-Path $env:SystemRoot "System32\icacls.exe"
Run "make the folder $keys" { New-Item -ItemType Directory -Force -Path $keys | Out-Null }
Run "lock the key folder: SYSTEM and Administrators only, no inherited rights" {
    & $icacls $keys /inheritance:r /grant:r "*S-1-5-18:(OI)(CI)F" "*S-1-5-32-544:(OI)(CI)F" | Out-Null
}
Run "make one key file per kind of doer in it (never replacing one)" {
    & $python -c "import sys; sys.path.insert(0, r'$repo'); from pathlib import Path; from floormon.executor import channel; from floormon.approvals import registry; [channel.new_key(Path(r'$keys'), k) for k in registry.EXECUTORS]"
}

# 3. who may read which key
foreach ($kind in $kinds) {
    $file = Join-Path $keys "$kind.key"
    Run "key $kind : readable by fm-core and fm-exec-$kind only (plus SYSTEM, Administrators)" {
        & $icacls $file /inheritance:r /grant:r "*S-1-5-18:F" "*S-1-5-32-544:F" "fm-core:(R)" "fm-exec-${kind}:(R)" | Out-Null
    }
}

# 4. say what is left
Say ""
if ($Apply) {
    Say "Done.  Check that nobody else can read a key:"
    Say "  powershell -Command ""icacls '$keys\accounts.key'"""
    Say "Starting the control plane and each doer under its own account is a later step (T-39)."
} else {
    Say "Nothing was changed.  Add -Apply (elevated) to do the steps above."
}
