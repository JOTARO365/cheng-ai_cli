# Put the VISSANIX agent on this computer. Run in PowerShell as administrator, from the
# folder that holds this file, "vissanix-agent.ps1" and the "runbooks" folder:
#
#   powershell -ExecutionPolicy Bypass -File install.ps1 -Server https://192.168.1.10:8443 `
#       -Code XXXX -CaFile vissanix-ca.crt
#
# What it does: trusts the server's certificate authority on this computer, copies the
# agent to Program Files (only administrators can read or change it), registers this
# computer with the one-time code, and starts the agent at every start-up as SYSTEM.
# ASCII only: Windows PowerShell 5.1 misreads UTF-8 without BOM.
#Requires -RunAsAdministrator
param(
    [Parameter(Mandatory = $true)][string]$Server,
    [Parameter(Mandatory = $true)][string]$Code,
    [Parameter(Mandatory = $true)][string]$CaFile,
    [string]$Fingerprint = ""          # as the server window shows it; asked for if left out
)

$ErrorActionPreference = "Stop"
$TaskName = "VISSANIX agent"
$target = Join-Path $env:ProgramFiles "VISSANIX Agent"
$Server = $Server.TrimEnd("/")
if ($Server -notmatch '^https://') { throw "The server address must start with https://" }
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
[Net.WebRequest]::DefaultWebProxy = $null

foreach ($needed in @("vissanix-agent.ps1", "runbooks")) {
    if (-not (Test-Path -LiteralPath (Join-Path $PSScriptRoot $needed))) { throw "Missing next to this file: $needed" }
}

$certificate = New-Object Security.Cryptography.X509Certificates.X509Certificate2 (Resolve-Path -LiteralPath $CaFile).Path
$sha = [Security.Cryptography.SHA256]::Create()
$actual = [BitConverter]::ToString($sha.ComputeHash($certificate.RawData)).Replace("-", ":")
Write-Host "Certificate : $($certificate.Subject)"
Write-Host "Fingerprint : $actual"
if ($Fingerprint) {
    if ($Fingerprint.Trim().ToUpperInvariant() -cne $actual) { throw "The fingerprint does not match. Nothing was installed." }
} else {
    $answer = Read-Host "Does it match the one the server window shows? Type yes"
    if ($answer -cne "yes") { throw "Not confirmed. Nothing was installed." }
}

$old = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($old) { Stop-ScheduledTask -TaskName $TaskName; Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false }

Import-Certificate -FilePath $CaFile -CertStoreLocation Cert:\LocalMachine\Root | Out-Null

if (Test-Path -LiteralPath $target) { Remove-Item -LiteralPath $target -Recurse -Force }
New-Item -ItemType Directory -Path (Join-Path $target "runbooks") -Force | Out-Null
# Lock the folder before anything goes in: SYSTEM and Administrators only.
& "$env:SystemRoot\System32\icacls.exe" $target /inheritance:r /grant:r "*S-1-5-18:(OI)(CI)F" "*S-1-5-32-544:(OI)(CI)F" | Out-Null
if ($LASTEXITCODE -ne 0) { throw "Could not protect $target" }
Copy-Item -LiteralPath (Join-Path $PSScriptRoot "vissanix-agent.ps1") -Destination $target
Get-ChildItem -LiteralPath (Join-Path $PSScriptRoot "runbooks") -Filter "*.ps1" -File |
    Copy-Item -Destination (Join-Path $target "runbooks")
Get-ChildItem -LiteralPath $target -Recurse -File | Unblock-File

$body = [Text.Encoding]::UTF8.GetBytes((ConvertTo-Json -Compress @{ code = $Code.Trim(); hostname = $env:COMPUTERNAME }))
$reply = Invoke-RestMethod -Uri "$Server/agent/enroll" -Method Post -Body $body -ContentType "application/json" `
    -TimeoutSec 20 -MaximumRedirection 0 -UseBasicParsing
$settings = @{ server = $Server; token = $reply.data.token }
Set-Content -LiteralPath (Join-Path $target "agent.json") -Value (ConvertTo-Json $settings) -Encoding Ascii

$script = Join-Path $target "vissanix-agent.ps1"
$action = New-ScheduledTaskAction -Execute "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" `
    -Argument "-NoProfile -NonInteractive -ExecutionPolicy RemoteSigned -WindowStyle Hidden -File `"$script`""
$trigger = New-ScheduledTaskTrigger -AtStartup
$principal = New-ScheduledTaskPrincipal -UserId "SYSTEM" -LogonType ServiceAccount -RunLevel Highest
$options = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -StartWhenAvailable
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Principal $principal -Settings $options | Out-Null
Start-ScheduledTask -TaskName $TaskName
Write-Host "Installed as '$($reply.data.computer)'. Log: $target\agent.log" -ForegroundColor Green
