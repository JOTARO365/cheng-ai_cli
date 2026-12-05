# provision_dept.ps1 - make the folders of a department that the owner and an IT administrator approved.
#
# DRY RUN BY DEFAULT.  -Apply creates data\rag\<dept>\docs and takes the folder's rights down to the current account, SYSTEM and
# Administrators.  It does NOT create the Windows user fm-dept-<dept> or the database role: those belong to the per-department
# process (T-70) and are not built yet.  The command file is written by the program after the approval is used.
#
#   powershell -ExecutionPolicy Bypass -File scripts\ops\windows\provision_dept.ps1 -Command data\departments\commands\sales2.json
#   ... -Command <file> -Apply
# ASCII only on purpose: Windows PowerShell 5.1 misreads UTF-8 without BOM.

param([Parameter(Mandatory = $true)][string]$Command, [switch]$Apply)

$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent (Split-Path -Parent (Split-Path -Parent $PSScriptRoot))
function Fail($t) { Write-Host $t -ForegroundColor Red; exit 1 }

if (-not (Test-Path -LiteralPath $Command -PathType Leaf)) { Fail "No such command file." }
$spec = Get-Content -LiteralPath $Command -Raw | ConvertFrom-Json
if ($spec.dept -notmatch '^[a-z][a-z0-9_]{1,31}$') { Fail "The department name is not valid." }
if ($spec.approval -notmatch '^[0-9a-f]{32}$') { Fail "The approval id is not valid." }
$text = "{0}|{1}|{2}|{3}|{4}" -f $spec.approval, $spec.dept, $spec.kind, $spec.isolation, $spec.data_class
$sha = [System.BitConverter]::ToString([System.Security.Cryptography.SHA256]::Create().ComputeHash([System.Text.Encoding]::UTF8.GetBytes($text))).Replace("-", "").ToLower()
if ($sha -ne $spec.sha256) { Fail "The command file was changed after it was written." }

$rag = Join-Path $repo "data\rag"
$docs = Join-Path (Join-Path $rag $spec.dept) "docs"
$full = [System.IO.Path]::GetFullPath($docs)
if (-not $full.StartsWith([System.IO.Path]::GetFullPath($rag) + "\")) { Fail "The folder would be outside data\rag." }
Write-Host "PLAN  create $full"
Write-Host "PLAN  rights: remove inherited rights; keep $env:USERNAME, SYSTEM, Administrators"
Write-Host "NOTE  not created here (T-70): the user fm-dept-$($spec.dept) and the database role fm_dept_$($spec.dept)"
if (-not $Apply) { Write-Host "Dry run. Add -Apply to do it."; exit 0 }
New-Item -ItemType Directory -Force -Path $full | Out-Null
$folder = Split-Path -Parent $full
& icacls $folder /inheritance:r /grant:r "${env:USERNAME}:(OI)(CI)F" "SYSTEM:(OI)(CI)F" "Administrators:(OI)(CI)F" | Out-Null
Write-Host "Done."
