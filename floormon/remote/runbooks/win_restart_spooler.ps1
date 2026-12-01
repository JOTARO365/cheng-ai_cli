# Restart the Windows print service. Printing stops for a few seconds; waiting jobs stay.
$ErrorActionPreference = "Stop"
Restart-Service -Name Spooler -Force
Start-Sleep -Seconds 3
$state = (Get-Service -Name Spooler).Status
"Print service : $state"
if ($state -ne "Running") { exit 1 }
exit 0
