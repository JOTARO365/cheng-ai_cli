# Read only: how this computer is doing. Changes nothing.
$ErrorActionPreference = "Continue"
$os = Get-CimInstance Win32_OperatingSystem
"Computer      : $env:COMPUTERNAME"
"Windows       : $($os.Caption) $($os.Version)"
"Up since      : $($os.LastBootUpTime.ToString('yyyy-MM-dd HH:mm'))"
"Free memory   : $([math]::Round($os.FreePhysicalMemory / 1MB, 1)) GB"
Get-CimInstance Win32_LogicalDisk -Filter "DriveType=3" | ForEach-Object {
    "Disk $($_.DeviceID)       : $([math]::Round($_.FreeSpace / 1GB, 1)) GB free of $([math]::Round($_.Size / 1GB, 1)) GB"
}
"Print service : $((Get-Service -Name Spooler).Status)"
"Waiting jobs  : $(@(Get-ChildItem -LiteralPath "$env:SystemRoot\System32\spool\PRINTERS" -File -ErrorAction SilentlyContinue).Count) file(s)"
Get-CimInstance Win32_NetworkAdapterConfiguration -Filter "IPEnabled=TRUE" | ForEach-Object {
    $gateway = $_.DefaultIPGateway | Select-Object -First 1
    $answers = if ($gateway) { Test-Connection -ComputerName $gateway -Count 2 -Quiet } else { $false }
    "Network       : $($_.Description) / gateway answers: $answers / DHCP: $($_.DHCPEnabled)"
}
exit 0
