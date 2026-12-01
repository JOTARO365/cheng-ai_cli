# scripts/db/lock_secrets.ps1
# Restrict access to files in deploy/db/secrets/ to owner, SYSTEM, and
# Administrators only by removing inherited ACEs and granting explicit ones.
#
# WHY: Files created on NTFS inherit the parent folder ACL, which grants
# BUILTIN\Users read access and NT AUTHORITY\Authenticated Users modify access.
# icacls CAN restrict NTFS files; the old comment in generate_passwords.ps1
# claiming otherwise was wrong. This script is idempotent: safe to run again.
#
# Remaining exposure: /mnt/d paths accessed from WSL still use DrvFs metadata
# defaults until T-74 sets wsl.conf automount options (umask=077).
#
# PowerShell 5.1 compatible. ASCII-only content.

$ErrorActionPreference = 'Stop'

$SecretsDir = Join-Path $PSScriptRoot "..\..\deploy\db\secrets"
$SecretsDir = [System.IO.Path]::GetFullPath($SecretsDir)

if (-not (Test-Path $SecretsDir)) {
    Write-Error "Secrets directory not found: $SecretsDir"
    exit 1
}

# Current user identity in DOMAIN\user format (the owner of the files).
$Owner = "$env:USERDOMAIN\$env:USERNAME"

$Files = Get-ChildItem -Path $SecretsDir -File
if ($Files.Count -eq 0) {
    Write-Host "No files found in $SecretsDir -- nothing to do."
    exit 0
}

Write-Host "Locking ACLs on $($Files.Count) file(s) in $SecretsDir"
Write-Host "Owner principal: $Owner"
Write-Host ""

foreach ($File in $Files) {
    $Path = $File.FullName
    # /inheritance:r  -- disable ACE inheritance (removes inherited entries)
    # /grant:r        -- replace any existing explicit grant for that principal
    # Three explicit grants replace everything inherited:
    #   owner         -> Full Control
    #   SYSTEM        -> Full Control
    #   Administrators -> Full Control
    $Output = & icacls $Path /inheritance:r `
        /grant:r "${Owner}:F" `
        /grant:r "NT AUTHORITY\SYSTEM:F" `
        /grant:r "BUILTIN\Administrators:F" 2>&1
    if ($LASTEXITCODE -ne 0) {
        Write-Error "icacls failed on $Path`n$Output"
        exit 1
    }
    Write-Host "[LOCKED] $($File.Name)"
}

Write-Host ""
Write-Host "Done. ACLs restricted to:"
Write-Host "  $Owner (Full Control)"
Write-Host "  NT AUTHORITY\SYSTEM (Full Control)"
Write-Host "  BUILTIN\Administrators (Full Control)"
Write-Host ""
Write-Host "Note: WSL /mnt exposure remains until T-74 (wsl.conf automount umask=077)."
