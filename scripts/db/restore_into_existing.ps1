# restore_into_existing.ps1 - put the VISSANIX database ("cheng" and its fm_* roles) into an existing
# PostgreSQL server, for example the Windows service on port 5432.
#
# DRY RUN BY DEFAULT.  Add -Apply to do it.  It asks for the server's superuser password at the prompt
# (typed by you, kept only in this process, never written or printed).  It does nothing if a database
# named cheng or any role named fm_* is already there, so it never overwrites anything.
#
#   powershell -ExecutionPolicy Bypass -File scripts\db\restore_into_existing.ps1 -Port 5432
#   powershell -ExecutionPolicy Bypass -File scripts\db\restore_into_existing.ps1 -Port 5432 -Apply
#
# Roles are created with the password hashes they have now, so the files in deploy\db\secrets keep working.
# Roles are cluster-wide: after this, that server also holds fm_* roles.  Its pg_hba.conf should accept
# 127.0.0.1 with scram-sha-256 only (deploy\db\native\pg_hba.conf shows the intended rules).
# ASCII only on purpose: Windows PowerShell 5.1 misreads UTF-8 without BOM.

param([int]$Port = 5432, [string]$Dir = "D:\claude_workspace\pgmove", [switch]$Apply,
      [string]$Bin = "C:\Program Files\PostgreSQL\15\bin")

$ErrorActionPreference = "Stop"
$psql = Join-Path $Bin "psql.exe"
$globals = Join-Path $Dir "final_globals.sql"
$data = Join-Path $Dir "final_cheng.sql"
foreach ($f in @($psql, $globals, $data)) { if (-not (Test-Path $f)) { Write-Host "Missing: $f" -ForegroundColor Red; exit 1 } }

Write-Host "Target: 127.0.0.1:$Port as postgres"
if (-not $Apply) {
    Write-Host "PLAN  check that no database 'cheng' and no role 'fm_*' exist there"
    Write-Host "PLAN  create the fm_* roles ($globals)"
    Write-Host "PLAN  create database cheng (UTF8) and load it ($data)"
    Write-Host "PLAN  count rows of fm_audit, fm_user, fm_status_history"
    Write-Host "Nothing was changed.  Add -Apply to do it."
    exit 0
}

$secure = Read-Host "Superuser (postgres) password of the server on port $Port" -AsSecureString
$bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
try {
    $env:PGPASSWORD = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
    $conn = @("-h", "127.0.0.1", "-p", "$Port", "-U", "postgres")
    function Ask($db, $sql) { (& $psql @conn -d $db -Atc $sql 2>&1) -join "`n" }

    $version = Ask "postgres" "show server_version_num"
    if ($version -notmatch '^\d+$') { throw "Cannot log in to port $Port ($version)" }
    if ([int]$version -lt 150000) { throw "Server is older than version 15" }
    $have = Ask "postgres" "select (select count(*) from pg_database where datname='cheng') + (select count(*) from pg_roles where rolname like 'fm\_%')"
    if ($have -ne "0") { throw "A database 'cheng' or roles 'fm_*' exist already; nothing was changed." }

    Write-Host "DO   roles"
    & $psql @conn -d postgres -q -v ON_ERROR_STOP=1 -f $globals
    if ($LASTEXITCODE -ne 0) { throw "Creating the roles failed (rerun needs the partly made roles dropped first)" }
    Write-Host "DO   database"
    & (Join-Path $Bin "createdb.exe") @conn -E UTF8 -T template0 --locale=C cheng
    if ($LASTEXITCODE -ne 0) { throw "createdb failed" }
    & $psql @conn -d cheng -q -v ON_ERROR_STOP=1 -f $data
    if ($LASTEXITCODE -ne 0) { throw "Loading the data failed" }

    foreach ($t in "fm_audit", "fm_user", "fm_status_history") { Write-Host ("{0} = {1}" -f $t, (Ask "cheng" "select count(*) from $t")) }
    Write-Host "Done.  Expected: fm_audit 39 or more, fm_user 1, fm_status_history 1239 or more."
} finally {
    Remove-Item Env:\PGPASSWORD -ErrorAction SilentlyContinue
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
}
