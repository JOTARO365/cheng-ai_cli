# VISSANIX agent: asks the server for work an IT approver has approved, and does it.
#
# It never receives a command. A job names one of the files in .\runbooks and the
# SHA-256 of the text that was approved; a file that is missing or differs is not
# run. Only the computer asks: nothing listens here.
#
# ASCII only: Windows PowerShell 5.1 misreads UTF-8 without BOM.
param(
    [string]$ConfigFile = (Join-Path $PSScriptRoot "agent.json"),
    [switch]$Once,              # ask one time and stop (for checking an installation)
    [switch]$DryRun,            # do everything except running the file
    [int]$PollSeconds = 15
)

$ErrorActionPreference = "Stop"
$RunbookSeconds = 120
$OutputMax = 8000
$runbooks = Join-Path $PSScriptRoot "runbooks"
$logFile = Join-Path $PSScriptRoot "agent.log"

[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
[Net.WebRequest]::DefaultWebProxy = $null      # the server is on the local network

function Write-AgentLog([string]$text) {
    try {
        if ((Test-Path -LiteralPath $logFile) -and (Get-Item -LiteralPath $logFile).Length -gt 1MB) {
            Move-Item -LiteralPath $logFile -Destination "$logFile.old" -Force
        }
        Add-Content -LiteralPath $logFile -Value ("{0:yyyy-MM-dd HH:mm:ss} {1}" -f (Get-Date), $text)
    } catch { }
}

$config = Get-Content -LiteralPath $ConfigFile -Raw | ConvertFrom-Json
$server = ([string]$config.server).TrimEnd("/")
if ($server -notmatch '^https://' -and $server -notmatch '^http://127\.0\.0\.1(:\d+)?$') {
    throw "The server address must start with https://"
}

function Send-Server([string]$path, [hashtable]$body) {
    $bytes = [Text.Encoding]::UTF8.GetBytes((ConvertTo-Json -InputObject $body -Compress))
    $reply = Invoke-RestMethod -Uri "$server$path" -Method Post -Body $bytes -TimeoutSec 20 `
        -ContentType "application/json" -MaximumRedirection 0 -UseBasicParsing `
        -Headers @{ Authorization = "Bearer $($config.token)" }
    return $reply.data
}

# Returns @{ code; output; refused } for one job.
function Invoke-Job($job) {
    $name = [string]$job.runbook
    if ($name -cnotmatch '^[a-z0-9_]{1,60}$') { return @{ code = -1; output = "not a runbook name"; refused = $true } }
    $file = Join-Path $runbooks "$name.ps1"
    if (-not (Test-Path -LiteralPath $file -PathType Leaf)) {
        return @{ code = -1; output = "this computer does not have the runbook $name"; refused = $true }
    }
    $hash = (Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($hash -cne [string]$job.sha256) {
        return @{ code = -1; output = "the runbook here differs from the one approved; install the agent again"; refused = $true }
    }
    if ($DryRun) { return @{ code = 0; output = "dry run: $name was not run"; refused = $false } }

    $stamp = [Guid]::NewGuid().ToString("N")
    $outFile = Join-Path $PSScriptRoot "run-$stamp.out"
    $errFile = Join-Path $PSScriptRoot "run-$stamp.err"
    try {
        $process = Start-Process -FilePath "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" `
            -ArgumentList "-NoProfile -NonInteractive -ExecutionPolicy RemoteSigned -File `"$file`"" `
            -RedirectStandardOutput $outFile -RedirectStandardError $errFile -PassThru -WindowStyle Hidden
        $null = $process.Handle                  # without this ExitCode can come back empty
        if ($process.WaitForExit($RunbookSeconds * 1000)) {
            $code = $process.ExitCode
        } else {
            & "$env:SystemRoot\System32\taskkill.exe" /PID $process.Id /T /F | Out-Null
            $code = 124
        }
        $output = ""
        foreach ($path in @($outFile, $errFile)) {
            if (Test-Path -LiteralPath $path) {
                $text = Get-Content -LiteralPath $path -Raw -Encoding Oem
                if ($text) { $output += $text }
            }
        }
        if ($code -eq 124) { $output += "`nstopped after $RunbookSeconds seconds" }
        if ($output.Length -gt $OutputMax) { $output = $output.Substring(0, $OutputMax) }
        return @{ code = [int]$code; output = $output; refused = $false }
    } finally {
        Remove-Item -LiteralPath $outFile, $errFile -Force -ErrorAction SilentlyContinue
    }
}

Write-AgentLog "started, server $server"
$pause = $PollSeconds
while ($true) {
    try {
        $job = (Send-Server "/agent/next" @{ computer = $env:COMPUTERNAME }).job
        $pause = $PollSeconds
        if ($job) {
            Write-AgentLog "job $($job.id): $($job.runbook)"
            try { $done = Invoke-Job $job }
            catch { $done = @{ code = -1; output = "the agent could not run it: $($_.Exception.Message)"; refused = $false } }
            Write-AgentLog "job $($job.id): exit $($done.code)"
            # The work is done: only the report is repeated, never the work.
            foreach ($try in 1..5) {
                try {
                    $null = Send-Server "/agent/result" @{ job_id = $job.id; exit_code = $done.code;
                        output = $done.output; refused = $done.refused }
                    break
                } catch {
                    Write-AgentLog "job $($job.id): could not report: $($_.Exception.Message)"
                    Start-Sleep -Seconds (5 * $try)
                }
            }
        }
    } catch {
        Write-AgentLog "cannot ask the server: $($_.Exception.Message)"
        $pause = [Math]::Min(120, [Math]::Max($PollSeconds, $pause * 2))
        if ($Once) { Write-Host "Cannot ask the server: $($_.Exception.Message)"; exit 1 }
    }
    if ($Once) { break }
    Start-Sleep -Seconds $pause
}
exit 0
