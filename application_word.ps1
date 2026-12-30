$ErrorActionPreference = 'Stop'
$dir = $env:JPH_WORD_WORK
$plan = Get-Content -LiteralPath (Join-Path $dir 'plan.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$word = New-Object -ComObject Word.Application
$doc = $null
try {
    $word.Visible = $false
    $word.DisplayAlerts = 0
    $word.AutomationSecurity = 3
    $word.Options.UpdateLinksAtOpen = $false
    $doc = $word.Documents.Open((Join-Path $dir 'source.docx'), $false, $true, $false)
    if ($doc.Revisions.Count -gt 0) { throw 'Resolve tracked revisions first' }
    if ($plan.inspect) {
        $rows = @()
        for ($i=1; $i -le $doc.Paragraphs.Count; $i++) {
            $r = $doc.Paragraphs.Item($i).Range
            $s = $r.Text.TrimEnd([char[]]@(13,7))
            if (!$s.Trim()) { continue }
            $editable = ($s.Length -ge 30 -and $s -notmatch '[@\t\v]|https?://|\b(?:19|20)\d\d\b' -and $r.Fields.Count -eq 0 -and $r.Hyperlinks.Count -eq 0)
            $rows += @{id=$i; text=$s; editable=$editable}
        }
        ConvertTo-Json -InputObject $rows -Depth 4 | Set-Content -LiteralPath (Join-Path $dir 'rows.json') -Encoding UTF8
        if ($plan.visual) { $doc.ExportAsFixedFormat((Join-Path $dir 'layout.pdf'),17) }
    } else {
        $doc.TrackRevisions = $false
        foreach ($edit in ($plan.edits | Sort-Object id -Descending)) {
            $r = $doc.Paragraphs.Item([int]$edit.id).Range
            $orig = $r.Text.TrimEnd([char[]]@(13,7))
            if ($orig -cne $edit.original) { throw 'Stale paragraph' }
            $r.End = $r.Start + $orig.Length
            $r.Text = $edit.text
        }
        $doc.Repaginate()
        $pages = $doc.ComputeStatistics(2)
        $doc.SaveAs2((Join-Path $dir 'username_resume.docx'),16)
        $doc.Close(0)
        $doc = $word.Documents.Add()
        $doc.PageSetup.PaperSize = 7
        $r = $doc.Content
        $r.Text = ($plan.letter -join [char]13)
        $doc.Content.Font.Name = 'Times New Roman'
        $doc.Content.Font.Size = 12
        $doc.Content.ParagraphFormat.SpaceAfter = 10
        $doc.Content.ParagraphFormat.LineSpacingRule = 0
        $doc.Repaginate()
        $letterPages = $doc.ComputeStatistics(2)
        $doc.SaveAs2((Join-Path $dir 'username_coverletter.docx'),16)
        "$pages,$letterPages" | Set-Content -LiteralPath (Join-Path $dir 'pages.txt') -Encoding ASCII
    }
} finally {
    try { if ($doc) { $doc.Close(0) } } finally { $word.Quit(0) }
}
