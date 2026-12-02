# Drives a real Excel on this computer, invisibly, to author test workbooks, damage them the way a
# person would, and read back what Excel makes of a file.  Only files named in the task list are opened.
#   powershell -File worker.ps1 tasks.json results.json
# Late-bound calls only: on this machine Excel's type library cannot be loaded, but IDispatch works.
param([string]$TasksFile, [string]$ResultsFile)
$ErrorActionPreference = "Stop"
$tasks = Get-Content -Raw -Encoding UTF8 $TasksFile | ConvertFrom-Json
$GET = [Reflection.BindingFlags]::GetProperty
$SET = [Reflection.BindingFlags]::SetProperty
$CALL = [Reflection.BindingFlags]::InvokeMethod

# The comma keeps PowerShell from unrolling a collection (or a 2-D array) into the pipeline.
function PGet($o, $n, $a = $null) { , ($o.GetType().InvokeMember($n, $GET, $null, $o, $a)) }
function PSet($o, $n, $v) { [void]$o.GetType().InvokeMember($n, $SET, $null, $o, @(, $v)) }
function PCall($o, $n, $a = $null) { , ($o.GetType().InvokeMember($n, $CALL, $null, $o, $a)) }
function Sheet($wb, $name) { PGet (PGet $wb "Worksheets") "Item" @($name) }
function Rng($ws, $addr) { PGet $ws "Range" @($addr) }

function Col-Name([int]$n) {
    $s = ""
    while ($n -gt 0) { $m = ($n - 1) % 26; $s = [char](65 + $m) + $s; $n = [int][math]::Floor(($n - 1) / 26) }
    return $s
}

function Dump-Book($wb) {
    $sheets = [ordered]@{}
    $sheetList = PGet $wb "Worksheets"
    $count = PGet $sheetList "Count"
    for ($k = 1; $k -le $count; $k++) {
        $ws = PGet $sheetList "Item" @($k)
        $ur = PGet $ws "UsedRange"
        $rows = PGet (PGet $ur "Rows") "Count"; $cols = PGet (PGet $ur "Columns") "Count"
        $top = PGet $ur "Row"; $left = PGet $ur "Column"
        $cells = [ordered]@{}
        $f = PGet $ur "Formula"; $r1 = PGet $ur "FormulaR1C1"; $v = PGet $ur "Value2"
        for ($i = 1; $i -le $rows; $i++) {
            for ($j = 1; $j -le $cols; $j++) {
                if ($rows -eq 1 -and $cols -eq 1) { $fx = $f; $rx = $r1; $vx = $v } else { $fx = $f[$i, $j]; $rx = $r1[$i, $j]; $vx = $v[$i, $j] }
                if ($null -eq $vx -and [string]::IsNullOrEmpty([string]$fx)) { continue }
                $addr = (Col-Name ($left + $j - 1)) + ($top + $i - 1)
                $isF = ([string]$fx).StartsWith("=")
                $cells[$addr] = @{ f = $isF; r = $(if ($isF) { [string]$rx } else { $null }); v = $vx }
            }
        }
        $sheets[(PGet $ws "Name")] = $cells
    }
    return $sheets
}

$xl = New-Object -ComObject Excel.Application
PSet $xl "Visible" $false
PSet $xl "DisplayAlerts" $false
PSet $xl "EnableEvents" $false
PSet $xl "AutomationSecurity" 3          # macros off, whatever a file says
$books = PGet $xl "Workbooks"
$results = [ordered]@{}
try {
    foreach ($t in $tasks) {
        $out = [ordered]@{ ok = $false }
        $wb = $null
        try {
            switch ($t.kind) {
                "author" {
                    $wb = PCall $books "Open" @($t.in, 0, $false)
                    foreach ($n in $t.names) { [void](PCall (PGet $wb "Names") "Add" @($n.name, $n.refers)) }
                    foreach ($x in $t.fills) { PSet (Rng (Sheet $wb $x.sheet) $x.range) "Formula" $x.formula }
                    foreach ($x in $t.arrays) { PSet (Rng (Sheet $wb $x.sheet) $x.cell) "FormulaArray" $x.formula }
                    foreach ($x in $t.tables) {
                        $ws = Sheet $wb $x.sheet
                        PSet (PGet (PGet $ws "Cells") "Item" @(1, $x.column)) "Value2" $x.header
                        $lo = PCall (PGet $ws "ListObjects") "Add" @(1, (Rng $ws $x.range), $null, 1)
                        PSet $lo "Name" $x.name
                        PSet (PGet (PGet (PGet $lo "ListColumns") "Item" @($x.column)) "DataBodyRange") "Formula" $x.formula
                    }
                    [void](PCall $xl "CalculateFull")
                    [void](PCall $wb "SaveAs" @($t.out, 51))
                    $out.dump = Dump-Book $wb
                    $out.ok = $true
                }
                "damage" {
                    $wb = PCall $books "Open" @($t.in, 0, $false)
                    foreach ($a in $t.actions) {
                        $rng = Rng (Sheet $wb $a.sheet) $a.range
                        switch ($a.op) {
                            "values"  { PSet $rng "Value2" (PGet $rng "Value2") }
                            "clear"   { [void](PCall $rng "ClearContents") }
                            "text"    { PSet $rng "Value2" $a.text }
                            "formula" { PSet $rng "Formula" $a.formula }
                        }
                    }
                    if ($t.password) { [void](PCall $wb "SaveAs" @($t.out, 51, $t.password)) } else { [void](PCall $wb "SaveAs" @($t.out, 51)) }
                    $out.ok = $true
                }
                "dump" {
                    $wb = PCall $books "Open" @($t.path, 0, $true)
                    [void](PCall $xl "CalculateFull")
                    $out.dump = Dump-Book $wb
                    $out.ok = $true
                }
            }
        } catch {
            $out.error = $_.Exception.Message
        } finally {
            if ($null -ne $wb) { try { [void](PCall $wb "Close" @($false)) } catch { } }
        }
        $results[$t.id] = $out
    }
} finally {
    try { [void](PCall $xl "Quit") } catch { }
    $books = $null; $wb = $null
    [void][System.Runtime.InteropServices.Marshal]::ReleaseComObject($xl)
    $xl = $null
    [GC]::Collect(); [GC]::WaitForPendingFinalizers()
}
$results | ConvertTo-Json -Depth 8 -Compress | Out-File -Encoding UTF8 $ResultsFile
