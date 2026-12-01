# Delete every waiting print job on this computer, then start the print service again.
# The deleted jobs cannot be brought back: people print them again.
$ErrorActionPreference = "Stop"
$queue = Join-Path $env:SystemRoot "System32\spool\PRINTERS"
Stop-Service -Name Spooler -Force
try {
    $jobs = @(Get-ChildItem -LiteralPath $queue -File | Where-Object { $_.Extension -in ".spl", ".shd" })
    $jobs | Remove-Item -Force
    "Deleted       : $($jobs.Count) queue file(s)"
} finally {
    Start-Service -Name Spooler
}
$state = (Get-Service -Name Spooler).Status
"Print service : $state"
if ($state -ne "Running") { exit 1 }
exit 0
