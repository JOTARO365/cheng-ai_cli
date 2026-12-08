# create_backup_role.ps1 - make the database role fm_backup (reads everything, creates the scratch database
# for restore tests, changes nothing) and its password file deploy\db\secrets\fm_backup_password.
#
# DRY RUN BY DEFAULT.  -Apply asks for the server's postgres password at the prompt (typed by you, kept only
# in this process).  The new password is random, written to the file with owner-only rights, and sent to psql
# on its standard input, so it is never on a command line.  Stops if the role exists already.
#
#   powershell -ExecutionPolicy Bypass -File scripts\db\create_backup_role.ps1
#   powershell -ExecutionPolicy Bypass -File scripts\db\create_backup_role.ps1 -Apply
# ASCII only on purpose: Windows PowerShell 5.1 misreads UTF-8 without BOM.

param([int]$Port = 5432, [switch]$Apply, [string]$Bin = "C:\Program Files\PostgreSQL\15\bin")

$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$psql = Join-Path $Bin "psql.exe"
$sqlFile = Join-Path $repo "deploy\db\native\backup_role.sql"
$passFile = Join-Path $repo "deploy\db\secrets\fm_backup_password"
foreach ($f in @($psql, $sqlFile)) { if (-not (Test-Path $f)) { Write-Host "Missing: $f" -ForegroundColor Red; exit 1 } }

if (-not $Apply) {
    Write-Host "PLAN  ask for the postgres password of the server on port $Port"
    Write-Host "PLAN  stop if the role fm_backup exists already"
    Write-Host "PLAN  write a random password to $passFile (owner-only rights)"
    Write-Host "PLAN  run $sqlFile (role fm_backup: read all data, create the scratch database, no writes)"
    Write-Host "Nothing was changed.  Add -Apply to do it."
    exit 0
}

$secure = Read-Host "Superuser (postgres) password of the server on port $Port" -AsSecureString
$bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
try {
    $env:PGPASSWORD = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
    $conn = @("-h", "127.0.0.1", "-p", "$Port", "-U", "postgres", "-d", "vissanix_uat")
    $have = (& $psql @conn -Atc "select count(*) from pg_roles where rolname='fm_backup'" 2>&1) -join ""
    if ($have -ne "0") { throw "Cannot check the role ($have), or fm_backup exists already; nothing was changed." }
    $chars = (48..57) + (65..90) + (97..122)
    $password = -join (1..40 | ForEach-Object { [char]($chars | Get-Random) })
    if (Test-Path $passFile) { throw "$passFile exists already; move it away first." }
    Set-Content -Path $passFile -Value $password -Encoding ASCII -NoNewline
    & icacls $passFile /inheritance:r /grant:r "${env:USERDOMAIN}\${env:USERNAME}:(R,W)" "NT AUTHORITY\SYSTEM:(R)" "BUILTIN\Administrators:(R)" | Out-Null
    $script = "\set pw '$password'`n" + (Get-Content $sqlFile -Raw)
    $script | & $psql @conn -v ON_ERROR_STOP=1 -q
    if ($LASTEXITCODE -ne 0) { Remove-Item $passFile -Force; throw "Creating the role failed; the password file was removed." }
    Write-Host "Done.  Try:  .venv\Scripts\python.exe -m floormon.backup backup"
} finally {
    Remove-Item Env:\PGPASSWORD -ErrorAction SilentlyContinue
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
}
