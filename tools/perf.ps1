# Run the render benchmark and store its results as
# bench-results/perf/<date>-<commit>.json (see tests/bench/perf/__init__.py).
#
# Usage:
#   powershell -NoProfile -File tools\perf.ps1                 full run (about 70 s)
#   powershell -NoProfile -File tools\perf.ps1 --quick         shorter real-time windows
#   powershell -NoProfile -File tools\perf.ps1 --compare bench-results\perf\<earlier>.json
#
# Arguments go to `python -m tests.bench.perf`. Exit code: the benchmark's
# (1 when --compare finds a regression). Windows PowerShell 5.1 compatible.
Set-Location (Join-Path $PSScriptRoot "..")
python -m tests.bench.perf --json @args
exit $LASTEXITCODE
