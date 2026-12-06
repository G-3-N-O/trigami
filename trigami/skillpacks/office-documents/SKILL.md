---
name: office-documents
description: Make Excel, Word and PowerPoint files with make_spreadsheet, make_document and make_slides first; edit, restyle, convert and check Office and PDF files.
version: 2.0
tags: [word, excel, powerpoint, pdf, docx, xlsx, pptx, spreadsheet, document, slides, report, office, libreoffice]
---

# Office documents

When to use: the task makes, changes, converts or checks a Word, Excel, PowerPoint or PDF file.

## First: the built-in tools (for every new .xlsx, .docx or .pptx)
Use `make_spreadsheet`, `make_document` or `make_slides` with a JSON spec. Do not write library code for a new file. The tools make real
Office files: formulas that Excel recalculates by itself, real numbers and dates, number formats, totals rows, native charts, tables, headings,
lists and pictures. Put the data in the spec (rows of values, formulas starting with `=`), and name the cell ranges of each chart.
If a tool returns an error, read it, fix the spec and call it once more.

## Fallback: your own library code (only in these cases)
- the tool still returned an error after one fix, or
- the file needs what the spec cannot say: pivot tables, macros, conditional formatting, data validation, comments, tracked changes, or
  editing an existing file in place.
Then say in one line why the tool was not enough, and use these libraries (install for this user only, once:
`python -m pip install --user XlsxWriter python-docx python-pptx`):
- New Excel file: `XlsxWriter` (`scripts/xlsx_table_starter.py.txt`). Write real numbers and dates, then set the number format.
- Change an existing Excel file: `openpyxl`, only if `python -c "import openpyxl"` works (install it the same way if needed). It does not
  calculate formulas, and never save a workbook loaded with `data_only=True` over the original (it replaces every formula with a value).
- Word: `python-docx` (`scripts/docx_report_starter.py.txt`). Use styles (`Heading 1`, `List Bullet`, `Table Grid`).
- PowerPoint: `python-pptx`. PDF: export it from the Word or Excel file (below) instead of drawing it by hand.

## Office COM (only when Office is installed; the line at the start of the task says which programs are)
- Start your own instance with `New-Object -ComObject Word.Application` (or `Excel.Application`, `PowerPoint.Application`).
- Work on a COPY. Hidden: `Visible = $false` and `DisplayAlerts = 0` (PowerPoint: `DisplayAlerts = 1`). Set `AutomationSecurity = 3`
  right away, and never lower a security, trust or macro setting.
- A file someone else sent you: read-only, a copy, automatic updates off, its fields left alone.
- If the program was already running it is the user's: close only your document, never quit it.
- ALWAYS clean up in a `finally`: close, release the COM objects, and quit only an instance you started.
- Recalculate your own workbook: `$app.CalculateFull()` then `$wb.Save()`. Export a PDF: Word `ExportAsFixedFormat($pdf, 17)`, Excel
  `ExportAsFixedFormat(0, $pdf)`, PowerPoint `SaveAs($pdf, 32)`. Template: `scripts/office_export_pdf.ps1`.
- Without Office but with LibreOffice: `soffice --headless --convert-to pdf --outdir <folder> <file>` on a copy.

## Restyle an existing document without losing content
Work on a copy. Count paragraphs, tables, images, sheets, rows and formulas before and after; they must match except for what was asked.
Change styles and layout, not wording, unless asked.

## Check by looking
Finish with `view_document`: look for text cut off, `####` in narrow columns, tables past the margin, broken numbering, empty pages. Fix
what looks wrong, look again, then say where the file is.

## Pitfalls
- Never overwrite the user's only copy; save new work under a new name.
- A macro file (`.xlsm`, `.docm`): keep the extension and the macros, and say so if a library cannot keep them.
- Stay with common fonts (Calibri, Arial, Times New Roman) unless asked.
