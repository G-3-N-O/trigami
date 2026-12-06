# Real-Office check for files made by make_spreadsheet / make_document / make_slides (1.22.0).
# Usage: powershell -File check_office.ps1 -Files a.xlsx,b.docx,c.pptx   (prints one JSON object per file; no window, alerts off).
# Starts its own Office processes only and quits them; never touches an Office window that was already open (their PIDs are recorded first).
param([string[]]$Files)
$ErrorActionPreference = 'Stop'
$before = @(Get-Process EXCEL, WINWORD, POWERPNT -ErrorAction SilentlyContinue | ForEach-Object { $_.Id })
function Prop($props, $name) {
    try { $b = [System.__ComObject].InvokeMember('Item', [Reflection.BindingFlags]::GetProperty, $null, $props, @($name)); return [string][System.__ComObject].InvokeMember('Value', [Reflection.BindingFlags]::GetProperty, $null, $b, $null) } catch { return '?' }
}
function Release($o) { if ($o) { [void][System.Runtime.InteropServices.Marshal]::ReleaseComObject($o) } }
foreach ($f in $Files) {
    $full = (Resolve-Path $f).Path
    $ext = [IO.Path]::GetExtension($full).ToLower()
    $r = [ordered]@{ file = $full; opened = $false }
    try {
        if ($ext -eq '.xlsx') {
            $app = New-Object -ComObject Excel.Application
            $app.Visible = $false; $app.DisplayAlerts = $false; $app.AutomationSecurity = 3
            try {
                $wb = $app.Workbooks.Open($full, 0, $true)   # UpdateLinks 0, read-only
                $app.CalculateFull()
                $r.opened = $true
                $sheets = @()
                $charts = 0
                foreach ($ws in $wb.Worksheets) {
                    $n = $ws.ChartObjects().Count; $charts += $n
                    $used = $ws.UsedRange
                    $vals = @()
                    $rows = [Math]::Min($used.Rows.Count, 40); $cols = [Math]::Min($used.Columns.Count, 12)
                    for ($i = 1; $i -le $rows; $i++) { $line = @(); for ($j = 1; $j -le $cols; $j++) { $c = $used.Cells($i, $j); $line += [string]$c.Value2 + '|' + [string]$c.Text }; $vals += , $line }
                    $series = @()
                    foreach ($co in $ws.ChartObjects()) { foreach ($s in $co.Chart.SeriesCollection()) { $series += $s.Formula } }
                    $sheets += [ordered]@{ name = $ws.Name; used = $used.Address(); charts = $n; cells = $vals; series = $series }
                    Release $used
                }
                $r.sheets = $sheets; $r.chartObjects = $charts; $r.chartSheets = $wb.Charts.Count
                $r.creator = (Prop $wb.BuiltinDocumentProperties 'Author')
                $r.company = (Prop $wb.BuiltinDocumentProperties 'Company')
                $wb.Close($false)
            } finally { $app.Quit(); Release $app }
        } elseif ($ext -eq '.docx') {
            $app = New-Object -ComObject Word.Application
            $app.Visible = $false; $app.DisplayAlerts = 0; $app.AutomationSecurity = 3
            try {
                $doc = $app.Documents.Open($full, $false, $true, $false)
                $r.opened = $true
                $r.paragraphs = $doc.Paragraphs.Count; $r.tables = $doc.Tables.Count; $r.pages = $doc.ComputeStatistics(2); $r.inlineShapes = $doc.InlineShapes.Count
                $r.creator = (Prop $doc.BuiltInDocumentProperties 'Author')
                $r.company = (Prop $doc.BuiltInDocumentProperties 'Company')
                $r.text = ($doc.Content.Text).Substring(0, [Math]::Min(400, $doc.Content.Text.Length))
                $doc.Close($false)
            } finally { $app.Quit(); Release $app }
        } elseif ($ext -eq '.pptx') {
            $app = New-Object -ComObject PowerPoint.Application
            $app.DisplayAlerts = 1; $app.AutomationSecurity = 3
            try {
                $p = $app.Presentations.Open($full, -1, 0, 0)   # read-only, untitled, no window
                $r.opened = $true
                $r.slides = $p.Slides.Count
                $ch = 0; $tb = 0; $pic = 0
                foreach ($s in $p.Slides) { foreach ($sh in $s.Shapes) { if ($sh.HasChart -eq -1) { $ch++ }; if ($sh.HasTable -eq -1) { $tb++ }; if ($sh.Type -eq 13) { $pic++ } } }
                $r.charts = $ch; $r.tables = $tb; $r.pictures = $pic
                $r.width = $p.PageSetup.SlideWidth; $r.height = $p.PageSetup.SlideHeight
                $r.creator = (Prop $p.BuiltInDocumentProperties 'Author')
                $r.company = (Prop $p.BuiltInDocumentProperties 'Company')
                $p.Close()
            } finally { $app.Quit(); Release $app }
        }
    } catch { $r.error = $_.Exception.Message }
    $r | ConvertTo-Json -Depth 8 -Compress
}
[GC]::Collect(); [GC]::WaitForPendingFinalizers()
Start-Sleep -Milliseconds 800
$left = @(Get-Process EXCEL, WINWORD, POWERPNT -ErrorAction SilentlyContinue | Where-Object { $before -notcontains $_.Id })
foreach ($p in $left) { Stop-Process -Id $p.Id -Force; Write-Output ("killed leftover " + $p.ProcessName + " " + $p.Id) }
