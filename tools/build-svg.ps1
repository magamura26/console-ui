# Build the module for SVG pictures (console-ui-svg) as a wheel and install it
# into the `python` on PATH. No virtual environment is needed.
#
# Usage:
#   powershell -NoProfile -File tools\build-svg.ps1            release build + install
#   powershell -NoProfile -File tools\build-svg.ps1 -Uninstall remove it again (no SVG pictures)
#
# Needs: Rust (rustup, MSVC toolchain on Windows), and in that Python:
#   python -m pip install --user maturin pytest
# The wheel lands in rust\target\wheels. Windows PowerShell 5.1 compatible.
param([switch]$Uninstall)
Set-Location (Join-Path $PSScriptRoot "..")
if ($Uninstall) {
    python -m pip uninstall -y console-ui-svg
    exit $LASTEXITCODE
}
$cargo = Join-Path $env:USERPROFILE ".cargo\bin"
if ((Test-Path $cargo) -and ($env:PATH -notlike "*$cargo*")) { $env:PATH = "$cargo;$env:PATH" }
# The binary must not hold this machine's paths: the Cargo home, which is in
# the file names of every panic message, is written as /cargo. Flags of the
# caller (RUSTFLAGS) are not used.
$cargoHome = if ($env:CARGO_HOME) { $env:CARGO_HOME } else { "$env:USERPROFILE\.cargo" }
$env:CARGO_ENCODED_RUSTFLAGS = "--remap-path-prefix=$cargoHome=/cargo"
$out = "rust\target\wheels"
Get-ChildItem $out -Filter "console_ui_svg-*.whl" -ErrorAction SilentlyContinue | Remove-Item
python -m maturin build --release --locked -i python -m rust\conui-svg-py\Cargo.toml -o $out
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
python tools\rust_licenses.py wheels $out --module console-ui-svg
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
$whl = Get-ChildItem $out -Filter "console_ui_svg-*.whl" | Select-Object -First 1
python -m pip install --user --force-reinstall --no-deps $whl.FullName
exit $LASTEXITCODE
