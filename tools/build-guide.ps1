# Check the guide sources and build the single-file HTML viewer.
#
# Sources:  docs/guide/en/SUMMARY.md, the pages under docs/guide/en/,
#           and the template docs/guide/viewer.tpl.html.
# Output:   docs/guide/consoleui-guide.html (UTF-8, no BOM).
#
# Checks (all run before any build):
#   1. every page listed in SUMMARY.md exists;
#   2. every .md file under en/ is listed in SUMMARY.md (no orphans);
#   3. every relative .md link resolves to a page inside en/;
#   4. every #anchor on a relative .md link (or a same-page "#anchor")
#      names a heading in the target page.
# Heading anchors follow the slug() and uid() functions of the viewer
# template, so a link that passes here also works in the viewer.
#
# Usage:
#   powershell -NoProfile -File tools\build-guide.ps1          # check, then build
#   powershell -NoProfile -File tools\build-guide.ps1 -Check   # check only, write nothing
#   powershell -NoProfile -File tools\build-guide.ps1 -Root D:\other\copy
#
# Exit code: 0 when every check passes (and the build, if any, succeeded),
# 1 otherwise. Windows PowerShell 5.1 compatible.

param(
    [string]$Root = "",
    [switch]$Check
)

$ErrorActionPreference = "Stop"

if (-not $Root) { $Root = Split-Path -Parent $PSScriptRoot }
$Root = (Resolve-Path -LiteralPath $Root).Path

$guideDir = Join-Path $Root "docs\guide"
$enDir    = Join-Path $guideDir "en"
$summary  = Join-Path $enDir "SUMMARY.md"
$template = Join-Path $guideDir "viewer.tpl.html"
$outFile  = Join-Path $guideDir "consoleui-guide.html"

$utf8 = New-Object System.Text.UTF8Encoding($false)
$script:problems = 0

function Write-Problem([string]$file, [int]$line, [string]$message) {
    $script:problems++
    Write-Output ("FAIL {0}:{1}: {2}" -f $file, $line, $message)
}

function Read-Utf8([string]$path) {
    return [System.IO.File]::ReadAllText($path, $utf8)
}

# Split text into lines the way the viewer does: CRLF and lone CR become LF.
function Split-Lines([string]$text) {
    $t = $text -creplace "\r\n?", "`n"
    return ,($t.Split([char]10))
}

# Same as the template's slug(): lower case, strip tags, non-alphanumeric
# runs to "-", trim "-", empty becomes "s".
function Get-Slug([string]$t) {
    $s = $t.ToLowerInvariant()
    $s = $s -creplace "<[^>]+>", ""
    $s = $s -creplace "[^a-z0-9]+", "-"
    $s = $s.Trim([char]'-')
    if (-not $s) { $s = "s" }
    return $s
}

# Heading ids of one page, as the template's md() and uid() assign them:
# headings outside ``` fences; a repeated slug b becomes b-2, b-3, ...,
# skipping any id already used on the page.
function Get-HeadingIds([string]$text) {
    $used = New-Object 'System.Collections.Generic.HashSet[string]' ([StringComparer]::Ordinal)
    $inFence = $false
    foreach ($l in (Split-Lines $text)) {
        if ($inFence) {
            if ($l -cmatch '^```\s*$') { $inFence = $false }
            continue
        }
        if ($l -cmatch '^```') { $inFence = $true; continue }
        if ($l -cmatch '^(#{1,6})\s+(.*)$') {
            $b = Get-Slug $Matches[2]
            $n = $b
            $k = 1
            while ($used.Contains($n)) { $k++; $n = "$b-$k" }
            [void]$used.Add($n)
        }
    }
    return ,$used
}

# Same as the template's joinPath(dirOf(base), rel).
function Join-GuidePath([string]$base, [string]$rel) {
    $out = New-Object 'System.Collections.Generic.List[string]'
    $k = $base.LastIndexOf("/")
    if ($k -ge 0) {
        foreach ($seg in $base.Substring(0, $k).Split("/")) { $out.Add($seg) }
    }
    foreach ($seg in $rel.Split("/")) {
        if ($seg -eq "" -or $seg -eq ".") { continue }
        if ($seg -eq ".." -and $out.Count -gt 0 -and $out[$out.Count - 1] -ne "..") {
            $out.RemoveAt($out.Count - 1)
        } else {
            $out.Add($seg)
        }
    }
    return ($out -join "/")
}

# ---- Inputs ----

foreach ($p in @($summary, $template)) {
    if (-not (Test-Path -LiteralPath $p -PathType Leaf)) {
        Write-Output ("FAIL {0}:0: file not found" -f $p)
        exit 1
    }
}

# Every .md file under en/, keyed by its path relative to en/ with "/".
$files = New-Object 'System.Collections.Generic.HashSet[string]' ([StringComparer]::Ordinal)
$enFull = (Resolve-Path -LiteralPath $enDir).Path.TrimEnd("\") + "\"
Get-ChildItem -LiteralPath $enDir -Recurse -File |
    Where-Object { $_.Extension -eq ".md" } |
    ForEach-Object {
        $rel = $_.FullName.Substring($enFull.Length).Replace("\", "/")
        if ($rel -cne "SUMMARY.md") { [void]$files.Add($rel) }
    }

# ---- Parse SUMMARY.md ----

$parts = New-Object 'System.Collections.Generic.List[object]'
$entries = New-Object 'System.Collections.Generic.List[object]'
$listed = New-Object 'System.Collections.Generic.HashSet[string]' ([StringComparer]::Ordinal)
$part = $null
$lineNo = 0
foreach ($l in (Split-Lines (Read-Utf8 $summary))) {
    $lineNo++
    if ($l -cmatch '^#\s+(.*?)\s*$') {
        if ($Matches[1] -ceq "Summary") { continue }
        $part = [ordered]@{ title = $Matches[1]; items = (New-Object 'System.Collections.Generic.List[object]') }
        $parts.Add($part)
        continue
    }
    if ($l -cmatch '^(\s*)[-*]\s+\[([^\]]+)\]\(([^)]+)\)\s*$') {
        $depth = [int][Math]::Floor($Matches[1].Length / 2)
        $title = $Matches[2]
        $path = $Matches[3].Trim()
        if ($null -eq $part) {
            # Pages before the first part heading go in an untitled part.
            $part = [ordered]@{ title = ""; items = (New-Object 'System.Collections.Generic.List[object]') }
            $parts.Add($part)
        }
        $norm = Join-GuidePath "" $path
        if ($norm -cne $path) {
            Write-Problem "en/SUMMARY.md" $lineNo ("page path '{0}' is not normalized (use '{1}')" -f $path, $norm)
        }
        if (-not $listed.Add($path)) {
            Write-Problem "en/SUMMARY.md" $lineNo ("page '{0}' is listed more than once" -f $path)
            continue
        }
        if (-not $files.Contains($path)) {
            Write-Problem "en/SUMMARY.md" $lineNo ("page not found: {0}" -f $path)
        }
        $item = [ordered]@{ title = $title; path = $path }
        if ($depth -gt 0) { $item.depth = $depth }
        $part.items.Add($item)
        $entries.Add([pscustomobject]@{ title = $title; path = $path })
    }
}

# ---- Orphans ----

foreach ($f in ($files | Sort-Object)) {
    if (-not $listed.Contains($f)) {
        Write-Problem ("en/" + $f) 1 "page is not listed in SUMMARY.md"
    }
}

# ---- Links and anchors ----

$texts = @{}
$ids = @{}
foreach ($f in $files) {
    $texts[$f] = Read-Utf8 (Join-Path $enDir ($f.Replace("/", "\")))
    $ids[$f] = Get-HeadingIds $texts[$f]
}

foreach ($f in ($files | Sort-Object)) {
    $inFence = $false
    $lineNo = 0
    foreach ($l in (Split-Lines $texts[$f])) {
        $lineNo++
        if ($inFence) {
            if ($l -cmatch '^```\s*$') { $inFence = $false }
            continue
        }
        if ($l -cmatch '^```') { $inFence = $true; continue }
        # Inline code is not rendered as a link.
        $scan = $l -creplace '`[^`]+`', ''
        foreach ($m in [regex]::Matches($scan, '\[([^\]]+)\]\(([^)\s]+)\)')) {
            $raw = $m.Groups[2].Value
            if ($raw -match '[\u0000-\u0020\u007f-\u009f]') { continue }
            if ($raw -match '^[a-z][a-z0-9+.-]*:') { continue }
            if ($raw.StartsWith("/")) { continue }
            $k = $raw.IndexOf("#")
            if ($k -lt 0) { $path = $raw; $frag = "" } else { $path = $raw.Substring(0, $k); $frag = $raw.Substring($k + 1) }
            if (-not $path) {
                $target = $f
            } elseif ($path -match '\.md$') {
                $target = Join-GuidePath $f $path
                if ($target -ceq ".." -or $target.StartsWith("../")) {
                    Write-Problem ("en/" + $f) $lineNo ("link leaves en/: {0}" -f $raw)
                    continue
                }
                if (-not $files.Contains($target)) {
                    Write-Problem ("en/" + $f) $lineNo ("broken link: {0} (no page {1})" -f $raw, $target)
                    continue
                }
            } else {
                continue
            }
            if ($frag -and -not $ids[$target].Contains($frag)) {
                Write-Problem ("en/" + $f) $lineNo ("missing anchor: {0} (no heading '{1}' in {2})" -f $raw, $frag, $target)
            }
        }
    }
}

if ($script:problems -gt 0) { exit 1 }

if ($Check) {
    Write-Output "OK"
    exit 0
}

# ---- Build ----

$tpl = Read-Utf8 $template
$placeholder = "__GUIDE_JSON__"
$count = 0
$at = $tpl.IndexOf($placeholder, [StringComparison]::Ordinal)
while ($at -ge 0) {
    $count++
    $at = $tpl.IndexOf($placeholder, $at + $placeholder.Length, [StringComparison]::Ordinal)
}
if ($count -ne 1) {
    Write-Output ("FAIL docs/guide/viewer.tpl.html:0: placeholder {0} occurs {1} times, expected 1" -f $placeholder, $count)
    exit 1
}

# Shape read by the template: { parts: [ { title, items: [ { title, path, depth? } ] } ],
#                               pages: { "<path>": "<Markdown text>" } }
$pages = [ordered]@{}
foreach ($e in $entries) { $pages[$e.path] = $texts[$e.path] }
$data = [ordered]@{ parts = $parts; pages = $pages }

$json = ConvertTo-Json -InputObject $data -Depth 6
# Keep the JSON from closing or confusing the <script> element.
$json = $json.Replace("</", "<\/").Replace("<!--", "\u003c!--")

$html = $tpl.Replace($placeholder, $json)
[System.IO.File]::WriteAllText($outFile, $html, $utf8)
Write-Output ("OK wrote {0} ({1} pages)" -f $outFile, $entries.Count)
exit 0
