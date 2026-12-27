# Release wheels of console-ui-core for Windows x64, one per CPython
# version found by maturin (3.9 to 3.14 here), into dist\core-wheels.
# Linux x64 wheels: tools/build-wheels-linux.sh (in WSL).
param([string[]]$Python = @("3.9", "3.10", "3.11", "3.12", "3.13", "3.14"))
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$env:PATH = "$env:USERPROFILE\.cargo\bin;$env:PATH"
# The binary must not hold this machine's paths: the Cargo home, which is in
# the file names of every panic message, is written as /cargo. Flags of the
# caller (RUSTFLAGS) are not used.
$cargoHome = if ($env:CARGO_HOME) { $env:CARGO_HOME } else { "$env:USERPROFILE\.cargo" }
$env:CARGO_ENCODED_RUSTFLAGS = "--remap-path-prefix=$cargoHome=/cargo"
python -m maturin build --release -m "$root\rust\conui-py\Cargo.toml" `
    -o "$root\dist\core-wheels" -i @Python
if ($LASTEXITCODE) { exit $LASTEXITCODE }
Get-ChildItem "$root\dist\core-wheels\*win_amd64.whl" | Select-Object Name, Length
