# Take the VISSANIX agent off this computer. Run in PowerShell as administrator.
# Also revoke the computer on the server (page "Computers").
# ASCII only: Windows PowerShell 5.1 misreads UTF-8 without BOM.
#Requires -RunAsAdministrator
param([switch]$RemoveCertificate)     # also stop trusting the server's certificate authority

$ErrorActionPreference = "Stop"
# The product was called VISSANIC until 2026-12-05; an agent installed before that carries the old names.
foreach ($pair in @(@("VISSANIX agent", "VISSANIX Agent"), @("VISSANIC agent", "VISSANIC Agent"))) {
    $TaskName = $pair[0]
    $target = Join-Path $env:ProgramFiles $pair[1]
    if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
        Stop-ScheduledTask -TaskName $TaskName
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    }
    if (Test-Path -LiteralPath $target) { Remove-Item -LiteralPath $target -Recurse -Force }
}
if ($RemoveCertificate) {
    Get-ChildItem Cert:\LocalMachine\Root | Where-Object { ($_.Subject -like "CN=VISSANIX LAN*" -or $_.Subject -like "CN=VISSANIC LAN*") } |
        ForEach-Object { Remove-Item -LiteralPath $_.PSPath }
}
Write-Host "The VISSANIX agent is removed." -ForegroundColor Green
