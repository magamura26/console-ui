# Release wheels of console-ui-core into dist\core-wheels and of ConNAV into
# dist\connav-wheels: Windows x64, one of each per CPython version found by
# maturin (3.9 to 3.14 here), then Linux x86_64 with
# tools/build-wheels-linux.sh in WSL (always 3.9 to 3.14). 24 wheels.
#   tools\build-wheels.ps1                   Windows and Linux
#   tools\build-wheels.ps1 -WindowsOnly      Windows wheels only, no WSL needed
#   tools\build-wheels.ps1 -Distro Ubuntu    another WSL distribution than the default
# The Linux script also installs the wheel for the python3 of WSL there and
# runs the test suite on it; its head lists the one-time setup in WSL.
# Windows PowerShell 5.1 compatible.
param([string[]]$Python = @("3.9", "3.10", "3.11", "3.12", "3.13", "3.14"),
      [string]$Distro = "",
      [switch]$WindowsOnly)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
if (-not $WindowsOnly -and -not (Get-Command wsl.exe -ErrorAction SilentlyContinue)) {
    throw "wsl.exe not found: run with -WindowsOnly, and build the Linux wheels with tools/build-wheels-linux.sh on Linux"
}
$env:PATH = "$env:USERPROFILE\.cargo\bin;$env:PATH"
# The binary must not hold this machine's paths: the Cargo home, which is in
# the file names of every panic message, is written as /cargo. Flags of the
# caller (RUSTFLAGS) are not used.
$cargoHome = if ($env:CARGO_HOME) { $env:CARGO_HOME } else { "$env:USERPROFILE\.cargo" }
$env:CARGO_ENCODED_RUSTFLAGS = "--remap-path-prefix=$cargoHome=/cargo"
python -m maturin build --release -m "$root\rust\conui-py\Cargo.toml" `
    -o "$root\dist\core-wheels" -i @Python
if ($LASTEXITCODE) { exit $LASTEXITCODE }
# the licence texts of the crates compiled in, into each wheel
python "$root\tools\rust_licenses.py" wheels "$root\dist\core-wheels" --module console-ui-core --tag win_amd64
if ($LASTEXITCODE) { exit $LASTEXITCODE }
# ConNAV: maturin reads apps\connav\pyproject.toml, which names the crate. The
# audit is skipped as in tools\build-connav.ps1. An engine that a build
# script left in the checkout is not part of the wheel.
Get-ChildItem "$root\dist\connav-wheels" -Filter "connav-*-win_amd64.whl" -ErrorAction SilentlyContinue |
    Remove-Item
Push-Location "$root\apps\connav"
python -m maturin build --release -o "$root\dist\connav-wheels" --auditwheel skip -i @Python
$built = $LASTEXITCODE
Pop-Location
if ($built) { exit $built }
# Its helper for the questions of ssh is a program, not a library of one
# Python: built once, then put into every wheel.
$helper = "$root\rust\target\askpass-wheel"
if (Test-Path $helper) { Remove-Item $helper -Recurse -Force }
python -m maturin build --release --locked -m "$root\rust\connav-askpass\Cargo.toml" `
    -o $helper --auditwheel skip
if ($LASTEXITCODE) { exit $LASTEXITCODE }
python "$root\tools\connav_wheels.py" $helper "$root\dist\connav-wheels" win_amd64
if ($LASTEXITCODE) { exit $LASTEXITCODE }
python "$root\tools\rust_licenses.py" wheels "$root\dist\connav-wheels" --module connav --tag win_amd64
if ($LASTEXITCODE) { exit $LASTEXITCODE }
if (-not $WindowsOnly) {
    $wsl = @()
    if ($Distro) { $wsl = @("-d", $Distro) }
    # --exec: without it wsl.exe hands the line to a shell that expands it first
    wsl.exe @wsl --cd $root --exec sh tools/build-wheels-linux.sh
    if ($LASTEXITCODE) { exit $LASTEXITCODE }
}
Get-ChildItem "$root\dist\core-wheels\console_ui_core-*.whl", "$root\dist\connav-wheels\connav-*.whl" |
    Select-Object Name, Length
