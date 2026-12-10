# lock_program_folder.ps1 - only trusted accounts may change the folder VISSANIX runs from.
#
# DRY RUN BY DEFAULT.  install_service.ps1 calls this; it can also be run by itself.
# It stops the folder inheriting rights from the folder above, takes away the rights of
# every account that is not named below, also write rights given to such an account on a
# file or folder further down, and grants: SYSTEM and Administrators full,
# -Operator modify, every -Readers account read and run.  Files that already have their own
# rights (secrets, keys) keep them.
# -Writer is the service account: the signed self-update and its automatic rollback run as it
# (docs\UPDATE.md), so it may change floormon, scripts, docs and the files in the top folder.
# -DataFolders: only -Writer keeps the readers' rights there.  -SecretFolders: no reader does.
# A folder under a place others can rename or delete is still at risk: the script warns, and
# the cure is to install under a folder only administrators can change, such as C:\Program Files.
# An account that already owns a file here can still give itself rights back: copy the program
# into place as an administrator.
# ASCII only on purpose: Windows PowerShell 5.1 misreads UTF-8 without BOM.

param([Parameter(Mandatory = $true)][string]$Folder,
      [Parameter(Mandatory = $true)][string]$Operator,
      [string[]]$Readers = @(), [string]$Writer = "",
      [string[]]$DataFolders = @(), [string[]]$SecretFolders = @(), [switch]$Apply)

$ErrorActionPreference = "Stop"
$icacls = Join-Path $env:SystemRoot "System32\icacls.exe"
if (-not (Test-Path -LiteralPath $Folder -PathType Container)) { throw "No such folder: $Folder" }

function Step([string]$path, [string[]]$rest) {
    if (-not $Apply) { Write-Host ("PLAN icacls " + $path + " " + ($rest -join " ")); return }
    & $icacls $path @rest | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "icacls failed ($LASTEXITCODE) on ${path}: $($rest -join ' ')" }
}

function Sid([string]$who) {
    if ($who.StartsWith("*")) { return $who.Substring(1) }
    (New-Object Security.Principal.NTAccount($who)).Translate([Security.Principal.SecurityIdentifier]).Value
}

function Rules([string]$path) {
    (Get-Acl -LiteralPath $path).GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier])
}

# not icacls: it fails on an entry left by an account that no longer exists
function Purge([string]$path, [string[]]$sids) {
    if (-not $Apply) { Write-Host ("PLAN remove from " + $path + ": " + ($sids -join " ")); return }
    $item = Get-Item -LiteralPath $path -Force
    $acl = Get-Acl -LiteralPath $path
    $fresh = if ($item.PSIsContainer) { New-Object Security.AccessControl.DirectorySecurity }
             else { New-Object Security.AccessControl.FileSecurity }
    $fresh.SetSecurityDescriptorSddlForm($acl.GetSecurityDescriptorSddlForm("Access"), "Access")
    foreach ($sid in $sids) { $fresh.PurgeAccessRules((New-Object Security.Principal.SecurityIdentifier($sid))) }
    if ($item.PSObject.Methods["SetAccessControl"]) { $item.SetAccessControl($fresh) }
    else { [IO.FileSystemAclExtensions]::SetAccessControl($item, $fresh) }
}

# write data, append, write attributes, delete, change rights, take ownership, generic write and all
$WriteBits = 0x500D0156
$trusted = @("S-1-5-18", "S-1-5-32-544", (Sid $Operator))
if ($Writer) { $trusted += Sid $Writer }
$known = $trusted + @($Readers | ForEach-Object { Sid $_ })

# SIDs, so that this works on Windows in any language
$grants = @("*S-1-5-18:(OI)(CI)F", "*S-1-5-32-544:(OI)(CI)F", "${Operator}:(OI)(CI)M")
foreach ($reader in $Readers) { $grants += "${reader}:(OI)(CI)RX" }
Step $Folder @("/inheritance:d")
# in a dry run the inherited entries are still inherited, so this lists what is there now
$others = @(Rules $Folder | ForEach-Object { $_.IdentityReference.Value } |
    Where-Object { $known -notcontains $_ } | Select-Object -Unique)
if ($others) { Purge $Folder $others }
Step $Folder (@("/grant:r") + $grants)

if ($Writer) {
    # the top folder and the files directly in it (requirements.txt and the updater's temp file),
    # added to what the writer already has as a reader
    Step $Folder @("/grant", "${Writer}:(OI)(NP)M")
    foreach ($name in @("floormon", "scripts", "docs")) {
        $sub = Join-Path $Folder $name
        if (Test-Path -LiteralPath $sub -PathType Container) { Step $sub @("/grant:r", "${Writer}:(OI)(CI)M") }
    }
}

# entries set on a single file or folder further down do not follow the top folder
$queue = New-Object System.Collections.Queue
$queue.Enqueue($Folder)
while ($queue.Count) {
    foreach ($item in Get-ChildItem -LiteralPath $queue.Dequeue() -Force) {
        if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { continue }
        if ($item.PSIsContainer) { $queue.Enqueue($item.FullName) }
        $bad = @(Rules $item.FullName | Where-Object {
                -not $_.IsInherited -and $_.AccessControlType -eq "Allow" -and
                $trusted -notcontains $_.IdentityReference.Value -and ([int]$_.FileSystemRights -band $WriteBits) } |
            ForEach-Object { $_.IdentityReference.Value } | Select-Object -Unique)
        if (-not $bad) { continue }
        Purge $item.FullName $bad
        # a reader that had more than reading there reads again
        $again = @($Readers | Where-Object { $bad -contains (Sid $_) })
        if ($again) {
            $flags = if ($item.PSIsContainer) { "(OI)(CI)RX" } else { "RX" }
            Step $item.FullName (@("/grant") + @($again | ForEach-Object { "${_}:$flags" }))
        }
    }
}

# whoever may rename or delete a folder above can put another program in this place
$above = Split-Path -Parent $Folder
while ($above -and (Split-Path -Parent $above)) {
    $loose = @(Rules $above | Where-Object {
            $_.AccessControlType -eq "Allow" -and -not ($_.PropagationFlags -band 2) -and
            $trusted -notcontains $_.IdentityReference.Value -and
            $_.IdentityReference.Value -ne "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464" -and
            ([int]$_.FileSystemRights -band 0x10000) })
    if ($loose) {
        Write-Warning ("Other accounts can rename or delete " + $above +
            " and put another program in its place. Install under a folder only administrators can change.")
        break
    }
    $above = Split-Path -Parent $above
}

foreach ($private in @($DataFolders) + @($SecretFolders)) {
    if (-not $private -or -not (Test-Path -LiteralPath $private -PathType Container)) { continue }
    $out = @($Readers | Where-Object { $_ -ne $Writer })
    if (($SecretFolders -contains $private) -and $Writer) { $out += $Writer }
    if (-not $out) { continue }
    Step $private @("/inheritance:d")
    Step $private (@("/remove:g") + $out)
}
