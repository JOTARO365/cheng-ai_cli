# rename_database.ps1 - rename the VISSANIX database on a PostgreSQL server (default: cheng -> vissanix_uat).
#
# DRY RUN BY DEFAULT.  Add -Apply to do it.  It asks for the server's superuser password at the prompt (typed by you, kept only in this process,
# never written or printed).  Stop the VISSANIX server, the backup job and anything else that is connected first: PostgreSQL cannot rename a
# database somebody is connected to, and this script does NOT disconnect anyone - it stops and says who is connected.
# Roles, tables and data are not touched.  Back out with the same command and the two names swapped.
#
#   powershell -ExecutionPolicy Bypass -File scripts\db\rename_database.ps1
#   powershell -ExecutionPolicy Bypass -File scripts\db\rename_database.ps1 -Apply
#
# After it: set FM_PG_DB=vissanix_uat if you override it anywhere, and fm_backup needs GRANT CONNECT on the new name (deploy\db\native\backup_role.sql).
# ASCII only on purpose: Windows PowerShell 5.1 misreads UTF-8 without BOM.

param([int]$Port = 5432, [string]$From = "cheng", [string]$To = "vissanix_uat", [switch]$Apply,
      [string]$Bin = "C:\Program Files\PostgreSQL\15\bin")

$ErrorActionPreference = "Stop"
if ($From -notmatch '^[a-z][a-z0-9_]{0,62}$' -or $To -notmatch '^[a-z][a-z0-9_]{0,62}$') { throw "Database names: lower-case letters, digits and _ only." }
$psql = Join-Path $Bin "psql.exe"
if (-not (Test-Path $psql)) { Write-Host "Missing: $psql" -ForegroundColor Red; exit 1 }

function Ask([string]$sql) {
    $out = & $psql -h 127.0.0.1 -p $Port -U postgres -d postgres -X -A -t -v ON_ERROR_STOP=1 -c $sql
    if ($LASTEXITCODE -ne 0) { throw "psql failed" }
    return ($out -join "`n").Trim()
}

Write-Host "Target: 127.0.0.1:$Port as postgres   rename '$From' -> '$To'"
$secure = Read-Host "postgres password" -AsSecureString
$env:PGPASSWORD = [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure))
try {
    $have = Ask "select count(*) from pg_database where datname='$From'"
    $clash = Ask "select count(*) from pg_database where datname='$To'"
    if ($have -ne "1") { throw "No database '$From' here; nothing was changed." }
    if ($clash -ne "0") { throw "A database '$To' exists already; nothing was changed." }
    $who = Ask "select coalesce(string_agg(usename || ' (' || coalesce(application_name,'') || ')', ', '), '') from pg_stat_activity where datname='$From'"
    if ($who -ne "") { throw "Connected to '$From' now: $who. Stop them and run again; nothing was changed." }
    if (-not $Apply) { Write-Host "PLAN  ALTER DATABASE $From RENAME TO $To   (nobody is connected; add -Apply to do it)"; exit 0 }
    Ask "ALTER DATABASE $From RENAME TO $To" | Out-Null
    Write-Host ("Done. Databases now: " + (Ask "select string_agg(datname, ', ' order by datname) from pg_database where not datistemplate"))
} finally { Remove-Item Env:PGPASSWORD -ErrorAction SilentlyContinue }
