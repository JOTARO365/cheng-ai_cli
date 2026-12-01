# scripts/db/generate_passwords.ps1
# Windows counterpart of generate_passwords.sh.
# Generates random passwords for all cheng_pg roles, then immediately locks
# the files so only owner + SYSTEM + Administrators can read them (via
# scripts\db\lock_secrets.ps1).
#
# WHY the old "NTFS cannot enforce 0600" comment was wrong: NTFS does support
# per-file ACLs; icacls can remove inheritance and restrict access to specific
# principals. lock_secrets.ps1 does exactly that.
#
# NEVER prints passwords to console output.

$ErrorActionPreference = 'Stop'
$SecretsDir = Join-Path $PSScriptRoot "..\..\deploy\db\secrets" | Resolve-Path -ErrorAction SilentlyContinue
if (-not $SecretsDir) {
    $SecretsDir = Join-Path $PSScriptRoot "..\..\deploy\db\secrets"
    New-Item -ItemType Directory -Force -Path $SecretsDir | Out-Null
}

# Roles that need a password file.
# 'netops' intentionally omitted (future, A-69).
$Roles = @(
    'pg_superuser',
    'fm_control',
    'fm_exec_accounts',
    'fm_exec_workspace',
    'fm_exec_notify',
    'fm_exec_probe',
    'fm_audit_writer',
    'fm_analyst_ro',
    'fm_migrator',
    'fm_dept_it',
    'fm_dept_management',
    'fm_dept_sales',
    'fm_dept_accounting',
    'fm_dept_purchasing',
    'fm_dept_hr',
    'fm_dept_production'
)

foreach ($role in $Roles) {
    $pwFile = Join-Path $SecretsDir "${role}_password"
    if (Test-Path $pwFile) {
        Write-Host "[SKIP] $pwFile already exists"
        continue
    }
    # 32 random bytes → base64 → alphanumeric 40 chars.
    # Written directly to file — no intermediate variable echoed.
    $bytes = [System.Security.Cryptography.RandomNumberGenerator]::GetBytes(32)
    $pw = [System.Convert]::ToBase64String($bytes) -replace '[^A-Za-z0-9]', '' | Select-Object -First 1
    # Pad if stripping reduced length below 32.
    while ($pw.Length -lt 32) {
        $extra = [System.Security.Cryptography.RandomNumberGenerator]::GetBytes(16)
        $pw += [System.Convert]::ToBase64String($extra) -replace '[^A-Za-z0-9]', ''
    }
    $pw = $pw.Substring(0, 40)
    # Write without trailing newline so PostgreSQL reads exact bytes.
    [System.IO.File]::WriteAllText($pwFile, $pw, [System.Text.Encoding]::ASCII)
    Write-Host "[OK]   $pwFile created"
}

Write-Host ""
Write-Host "Locking file ACLs (owner + SYSTEM + Administrators only)..."
$LockScript = Join-Path $PSScriptRoot "lock_secrets.ps1"
& $LockScript

Write-Host "Done. Run docker compose from deploy/db/ then scripts/db/setup_roles.sh in WSL."
Write-Host "Note: WSL /mnt exposure remains until T-74 (wsl.conf automount umask=077)."
