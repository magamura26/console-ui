# Draw the demo's sample JPEG with System.Drawing.
#
# The library writes PNG only, so the baseline JPEG the Pictures page shows
# (demo/assets/pictures/sunset.jpg) is made here: a sky gradient, a sun with
# a soft glow, layered hills, a few shapes and a caption, 320 x 200 pixels.
# GDI+ writes baseline (sequential) JPEG, which console_ui.imagefmt decodes.
# The file is committed; run this again only to change the picture.
#
# Usage:
#   powershell -NoProfile -File tools\make-demo-assets.ps1
#   powershell -NoProfile -File tools\make-demo-assets.ps1 -Root D:\other\copy
#
# Exit code: 0 when the file was written, 1 otherwise.
# Windows PowerShell 5.1 compatible.

param(
    [string]$Root = ""
)

$ErrorActionPreference = "Stop"

if (-not $Root) {
    $Root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
}
$outDir = Join-Path $Root "demo\assets\pictures"
$outFile = Join-Path $outDir "sunset.jpg"

try {
    Add-Type -AssemblyName System.Drawing
    if (-not (Test-Path $outDir)) {
        New-Item -ItemType Directory -Path $outDir | Out-Null
    }

    $w = 320
    $h = 200
    $bmp = New-Object System.Drawing.Bitmap($w, $h)
    $g = [System.Drawing.Graphics]::FromImage($bmp)
    $g.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
    $g.TextRenderingHint = [System.Drawing.Text.TextRenderingHint]::AntiAliasGridFit

    # sky: deep blue to orange
    $sky = New-Object System.Drawing.Rectangle(0, 0, $w, 140)
    $skyBrush = New-Object System.Drawing.Drawing2D.LinearGradientBrush(
        $sky, [System.Drawing.Color]::FromArgb(255, 24, 28, 82),
        [System.Drawing.Color]::FromArgb(255, 255, 142, 60),
        [System.Drawing.Drawing2D.LinearGradientMode]::Vertical)
    $blend = New-Object System.Drawing.Drawing2D.ColorBlend(3)
    $blend.Colors = @([System.Drawing.Color]::FromArgb(255, 24, 28, 82),
                      [System.Drawing.Color]::FromArgb(255, 196, 70, 120),
                      [System.Drawing.Color]::FromArgb(255, 255, 170, 70))
    $blend.Positions = @([single]0.0, [single]0.55, [single]1.0)
    $skyBrush.InterpolationColors = $blend
    $g.FillRectangle($skyBrush, $sky)

    # stars
    $rnd = New-Object System.Random(215)
    for ($i = 0; $i -lt 40; $i++) {
        $sx = $rnd.Next(0, $w)
        $sy = $rnd.Next(0, 60)
        $a = $rnd.Next(120, 255)
        $star = New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb($a, 255, 255, 230))
        $g.FillEllipse($star, $sx, $sy, 2, 2)
        $star.Dispose()
    }

    # sun with a glow
    for ($r = 46; $r -ge 22; $r -= 4) {
        $alpha = [int](40 + (46 - $r) * 4)
        $glow = New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb($alpha, 255, 220, 120))
        $g.FillEllipse($glow, 200 - $r, 118 - $r, 2 * $r, 2 * $r)
        $glow.Dispose()
    }
    $sun = New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(255, 255, 236, 170))
    $g.FillEllipse($sun, 180, 98, 40, 40)

    # hills, back to front
    $hills = @(
        @{ Color = [System.Drawing.Color]::FromArgb(255, 92, 52, 110); Base = 128; Amp = 14; Freq = 0.021; Phase = 0.4 },
        @{ Color = [System.Drawing.Color]::FromArgb(255, 54, 40, 92);  Base = 146; Amp = 12; Freq = 0.034; Phase = 2.1 },
        @{ Color = [System.Drawing.Color]::FromArgb(255, 22, 26, 58);  Base = 166; Amp = 10; Freq = 0.047; Phase = 4.0 }
    )
    foreach ($hill in $hills) {
        $pts = New-Object System.Collections.Generic.List[System.Drawing.PointF]
        $pts.Add((New-Object System.Drawing.PointF(0, $h)))
        for ($x = 0; $x -le $w; $x += 4) {
            $y = $hill.Base + $hill.Amp * [Math]::Sin($x * $hill.Freq + $hill.Phase)
            $pts.Add((New-Object System.Drawing.PointF($x, $y)))
        }
        $pts.Add((New-Object System.Drawing.PointF($w, $h)))
        $brush = New-Object System.Drawing.SolidBrush($hill.Color)
        $g.FillPolygon($brush, $pts.ToArray())
        $brush.Dispose()
    }

    # shapes: a teal diamond and a magenta ring on the left
    $teal = New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(230, 40, 200, 190))
    $diamond = @((New-Object System.Drawing.Point(46, 60)), (New-Object System.Drawing.Point(70, 84)),
                 (New-Object System.Drawing.Point(46, 108)), (New-Object System.Drawing.Point(22, 84)))
    $g.FillPolygon($teal, $diamond)
    $ring = New-Object System.Drawing.Pen([System.Drawing.Color]::FromArgb(240, 255, 80, 180), 5)
    $g.DrawEllipse($ring, 86, 66, 36, 36)

    # caption
    $font = New-Object System.Drawing.Font("Segoe UI", 20, [System.Drawing.FontStyle]::Bold)
    $shadow = New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(160, 0, 0, 0))
    $ink = New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(255, 255, 250, 240))
    $g.DrawString("baseline JPEG", $font, $shadow, 14, 160)
    $g.DrawString("baseline JPEG", $font, $ink, 12, 158)

    # save as JPEG, quality 90
    $codec = [System.Drawing.Imaging.ImageCodecInfo]::GetImageEncoders() |
        Where-Object { $_.MimeType -eq "image/jpeg" }
    $params = New-Object System.Drawing.Imaging.EncoderParameters(1)
    $params.Param[0] = New-Object System.Drawing.Imaging.EncoderParameter(
        [System.Drawing.Imaging.Encoder]::Quality, [long]90)
    $bmp.Save($outFile, $codec, $params)

    $g.Dispose()
    $bmp.Dispose()
    Write-Output "wrote $outFile"
    exit 0
}
catch {
    Write-Error "make-demo-assets: $_"
    exit 1
}
