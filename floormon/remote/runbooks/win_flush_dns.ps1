# Empty this computer's cache of looked-up names. Nothing is lost.
$ErrorActionPreference = "Stop"
& "$env:SystemRoot\System32\ipconfig.exe" /flushdns
exit $LASTEXITCODE
