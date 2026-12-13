# Run the console_ui test suite. pytest is required - three test files
# (test_app_tick.py, test_widgets_ext_list.py, test_widgets_ext_textview.py)
# use pytest-style bare functions/asserts and are not collected by
# `python -m unittest discover`.
#
# Usage:
#   powershell -NoProfile -File tools\test.ps1                 backend: auto (Rust if built)
#   powershell -NoProfile -File tools\test.ps1 -Core py        pure Python only
#   powershell -NoProfile -File tools\test.ps1 -Core rust      compiled accelerator only
#   powershell -NoProfile -File tools\test.ps1 -Core both      py, then rust (rust port gate)
# Remaining arguments go to pytest. Uses the `python` on PATH; build the
# accelerator into it with tools\build-core.ps1.
# Windows PowerShell 5.1 compatible.
# No [Parameter()] attributes on purpose: they make the script an advanced
# script, and PowerShell then claims pytest's -p, -v etc. as common parameters.
param([string]$Core = "auto")
if (@("auto", "py", "rust", "both") -notcontains $Core) {
    Write-Error "-Core must be auto, py, rust or both"; exit 2
}
$Rest = $args
Set-Location (Join-Path $PSScriptRoot "..")
$py = "python"
$modes = @($Core)
if ($Core -eq "both") { $modes = @("py", "rust") }
$rc = 0
foreach ($m in $modes) {
    Write-Host "== CONUI_CORE=$m"
    $env:CONUI_CORE = $m
    & $py -m pytest tests -q @Rest
    if ($LASTEXITCODE -ne 0) { $rc = $LASTEXITCODE }
}
Remove-Item Env:CONUI_CORE -ErrorAction SilentlyContinue
exit $rc
