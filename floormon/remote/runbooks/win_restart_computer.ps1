# Restart this computer after 2 minutes, with a message to the person using it.
# Programs are closed when the time is up: work that was not saved is lost.
# The person can cancel with:  shutdown /a
$ErrorActionPreference = "Stop"
& "$env:SystemRoot\System32\shutdown.exe" /r /t 120 /d p:4:1 /c "IT will restart this computer in 2 minutes. Please save your work now."
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
"Restart set for 2 minutes from now"
exit 0
