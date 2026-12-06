# Template: open a COPY of an Office file hidden, export a PDF, and ALWAYS quit what you started (and nothing else).
# Copy to the project and run it yourself:  powershell -NoProfile -File office_export_pdf.ps1 -Source work-copy.docx
# Handles .docx (Word), .xlsx (Excel) and .pptx (PowerPoint).
#
# Safety rules built in (do not weaken them):
#  * Macros are forced off for every program (AutomationSecurity = 3, msoAutomationSecurityForceDisable).
#  * The file is opened READ-ONLY and links are not updated. Add -Refresh ONLY for a file you made yourself in this task: it then
#    updates fields, recalculates and saves. Never refresh a file the person did not make or you did not write: a field or a link can
#    pull data from another file or a network address when it is updated, so Fields.Update is not called for such files.
#  * An Office program the person already has open is theirs: this script closes only its own document and never quits that program.
#    It quits only an instance it started itself, and only when that instance has no other document open.
param([string]$Source = "$PWD\work-copy.docx", [string]$Pdf = "", [switch]$Refresh)
$ErrorActionPreference = "Stop"
$Source = (Resolve-Path $Source).Path
if (-not $Pdf) { $Pdf = [IO.Path]::ChangeExtension($Source, ".pdf") }
$ext = [IO.Path]::GetExtension($Source).ToLower()
if ($ext -like ".doc*") { $progId = "Word.Application"; $proc = "WINWORD" }
elseif ($ext -like ".xls*") { $progId = "Excel.Application"; $proc = "EXCEL" }
elseif ($ext -like ".ppt*") { $progId = "PowerPoint.Application"; $proc = "POWERPNT" }
else { throw "Not an Office file: $ext" }
$userHadIt = [bool](Get-Process $proc -ErrorAction SilentlyContinue)  # theirs: close only our document, never quit it
$readOnly = -not $Refresh
$app = $null; $doc = $null
try {
    $app = New-Object -ComObject $progId
    $app.AutomationSecurity = 3  # macros off, for every program
    if ($progId -ne "PowerPoint.Application") { $app.Visible = $false; $app.DisplayAlerts = 0 }
    else { try { $app.DisplayAlerts = 1 } catch {} }  # 1 = ppAlertsNone
    if ($progId -eq "Word.Application") {
        try { $app.Options.UpdateLinksAtOpen = $false; $app.Options.UpdateFieldsAtPrint = $false; $app.Options.UpdateLinksAtPrint = $false } catch {}
        $doc = $app.Documents.Open($Source, $false, $readOnly, $false)
        if ($Refresh) {  # only a file you made yourself
            [void]$doc.Fields.Update()
            if ($doc.TablesOfContents.Count -gt 0) { $doc.TablesOfContents(1).Update() }
            $doc.Save()
        }
        $doc.ExportAsFixedFormat($Pdf, 17)  # 17 = PDF
    }
    elseif ($progId -eq "Excel.Application") {
        $doc = $app.Workbooks.Open($Source, 0, $readOnly)  # 0 = never update links
        if ($Refresh) { $app.CalculateFull(); $doc.Save() }
        $doc.ExportAsFixedFormat(0, $Pdf)  # 0 = PDF
    }
    else {
        $doc = $app.Presentations.Open($Source, [int]$(if ($readOnly) { -1 } else { 0 }), 0, 0)  # ReadOnly, Untitled, WithWindow = no window
        $doc.SaveAs($Pdf, 32)  # 32 = PDF
    }
    Write-Output "saved $Pdf"
}
finally {
    if ($doc) { try { $doc.Close() } catch {}; [void][Runtime.InteropServices.Marshal]::ReleaseComObject($doc) }
    if ($app) {
        # Quit only an instance we started, and only when no document of any kind is left open in it.
        try {
            $open = if ($progId -eq "Word.Application") { $app.Documents.Count } elseif ($progId -eq "Excel.Application") { $app.Workbooks.Count } else { $app.Presentations.Count }
            if (-not $userHadIt -and $open -eq 0) { $app.Quit() }
        } catch {}
        [void][Runtime.InteropServices.Marshal]::ReleaseComObject($app)
    }
    [GC]::Collect(); [GC]::WaitForPendingFinalizers()
}
