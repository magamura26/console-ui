# Build connav's file engine (Rust) and put it where the checkout finds it.
# Nothing is installed unless -Install is given, and no virtual environment
# is needed.
#
# Usage:
#   powershell -NoProfile -File tools\build-connav.ps1             release build, into the checkout
#   powershell -NoProfile -File tools\build-connav.ps1 -Install    the same, and install the wheel into the `python` on PATH
#   powershell -NoProfile -File tools\build-connav.ps1 -Uninstall  remove the engine from the checkout and the installed wheel
# -NoInstall is accepted and changes nothing: it names what the script does
# without -Install. Anything else is refused with the usage line.
#
# What is built: one wheel, `connav`, with the Python package (apps\connav,
# imported as `connav`) and the engine as the extension module
# `connav._core`. The wheel lands in rust\target\wheels. The engine is then
# copied out of the wheel to apps\connav\_core.<tag>.pyd, so that
# `python -m apps.connav` and the tests run from the checkout. The file is
# ignored by git (*.pyd).
#
# Before the wheel the helper program for the questions of ssh is built
# (rust\connav-askpass, standard library only) and put beside the engine:
# apps\connav\_askpass.exe, ignored by git too. The wheel takes it from
# there, as a file of the package.
#
# -Install then installs the wheel, which gives the `connav` command: for
# the user (pip --user), or into the virtual environment when `python` is
# one (pip refuses --user there). A Python that its system manages refuses
# both; the engine in the checkout is built all the same. The install uses
# --no-deps: it does not touch an installed console-ui, console-ui-core or
# convu. `maturin develop` is not used: it would put the whole apps\ folder
# on the import path.
#
# Needs: Rust (rustup, MSVC toolchain on Windows), and in that Python:
#   python -m pip install --user maturin
# Windows PowerShell 5.1 compatible.
param([switch]$Install, [switch]$NoInstall, [switch]$Uninstall)
$usage = "usage: build-connav.ps1 [-Install | -Uninstall]"
# A word this script does not know (a typo, a switch of the .sh) lands in
# $args: it must not fall through to a build.
if ($args.Count -gt 0) {
    [Console]::Error.WriteLine("build-connav.ps1: unknown argument: $($args -join ' ')")
    [Console]::Error.WriteLine($usage)
    exit 2
}
if (($Install -and ($NoInstall -or $Uninstall)) -or ($NoInstall -and $Uninstall)) {
    [Console]::Error.WriteLine("build-connav.ps1: one of -Install, -NoInstall and -Uninstall at a time")
    [Console]::Error.WriteLine($usage)
    exit 2
}
Set-Location (Join-Path $PSScriptRoot "..")
if ($Uninstall) {
    Get-ChildItem "apps\connav" -Filter "_core.*" -File -ErrorAction SilentlyContinue | Remove-Item
    Get-ChildItem "apps\connav" -Filter "_askpass*" -File -ErrorAction SilentlyContinue | Remove-Item
    python -m pip uninstall -y connav
    exit $LASTEXITCODE
}
$cargo = Join-Path $env:USERPROFILE ".cargo\bin"
if ((Test-Path $cargo) -and ($env:PATH -notlike "*$cargo*")) { $env:PATH = "$cargo;$env:PATH" }
# The binary must not hold this machine's paths: the Cargo home, which is in
# the file names of every panic message, is written as /cargo. Flags of the
# caller (RUSTFLAGS) are not used.
$cargoHome = if ($env:CARGO_HOME) { $env:CARGO_HOME } else { "$env:USERPROFILE\.cargo" }
$env:CARGO_ENCODED_RUSTFLAGS = "--remap-path-prefix=$cargoHome=/cargo"
# The helper program first: the wheel holds the one that was just built.
# It is written to a new file with a random name beside its place, then
# moved over the old one in one step. (Python code without double quotes:
# PowerShell 5.1 would drop them.)
cargo build --release --locked --manifest-path "rust\Cargo.toml" -p connav-askpass --bin connav-askpass
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
$helper = @'
import json, os, subprocess, sys, tempfile
dest = sys.argv[1]
meta = json.loads(subprocess.check_output(['cargo', 'metadata', '--format-version', '1', '--no-deps', '--locked', '--manifest-path', os.path.join('rust', 'Cargo.toml')]))
end = '.exe' if os.name == 'nt' else ''
built = os.path.join(meta['target_directory'], 'release', 'connav-askpass' + end)
target = os.path.join(dest, '_askpass' + end)
with open(built, 'rb') as f:
    data = f.read()
fd, tmp = tempfile.mkstemp(dir=dest, prefix='_askpass.', suffix='.tmp')
try:
    with os.fdopen(fd, 'wb') as f:
        f.write(data)
    if os.name != 'nt':
        os.chmod(tmp, 0o755)
    os.replace(tmp, target)
except OSError as e:
    try:
        os.unlink(tmp)
    except OSError:
        pass
    sys.exit('cannot write %s (%s): is an ssh that ConNAV started still running?' % (target, e))
print('helper: ' + target)
'@
python -c $helper (Join-Path (Get-Location) "apps\connav")
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
$out = Join-Path (Get-Location) "rust\target\wheels"
Get-ChildItem $out -Filter "connav-*.whl" -ErrorAction SilentlyContinue | Remove-Item
# maturin reads apps\connav\pyproject.toml, which names the crate. The
# audit of the wheel is skipped: on Windows it lists the libraries of the
# interpreter, which the engine does not load.
Push-Location "apps\connav"
python -m maturin build --release -i python -o $out --auditwheel skip
$built = $LASTEXITCODE
Pop-Location
if ($built -ne 0) { exit $built }
python tools\rust_licenses.py wheels $out --module connav
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
$whl = Get-ChildItem $out -Filter "connav-*.whl" | Select-Object -First 1
if (-not $whl) { Write-Error "maturin built no connav wheel in $out"; exit 1 }
# The engine out of the wheel into the checkout: written to a new file with
# a random name beside its place, then moved over the old engine in one
# step. (Python code without double quotes: PowerShell 5.1 would drop them.)
$copy = @'
import os, sys, tempfile, zipfile
wheel, dest = sys.argv[1], sys.argv[2]
with zipfile.ZipFile(wheel) as z:
    names = [n for n in z.namelist() if n.startswith('connav/_core.') and n.count('/') == 1]
    if len(names) != 1:
        sys.exit('expected one engine in %s, found %r' % (wheel, names))
    data = z.read(names[0])
target = os.path.join(dest, names[0].split('/')[1])
fd, tmp = tempfile.mkstemp(dir=dest, prefix='_core.', suffix='.tmp')
try:
    with os.fdopen(fd, 'wb') as f:
        f.write(data)
    if os.name != 'nt':
        os.chmod(tmp, 0o755)
    os.replace(tmp, target)
except OSError as e:
    try:
        os.unlink(tmp)
    except OSError:
        pass
    sys.exit('cannot write %s (%s): is a Python that uses the engine still running?' % (target, e))
print('engine: ' + target)
'@
python -c $copy $whl.FullName (Join-Path (Get-Location) "apps\connav")
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
if (-not $Install) {
    Write-Output "wheel:  $($whl.FullName) (not installed; -Install installs it)"
    exit 0
}
# pip refuses --user inside a virtual environment: install into that one.
python -c "import sys; sys.exit(0 if sys.prefix != sys.base_prefix else 1)"
if ($LASTEXITCODE -eq 0) {
    python -m pip install --force-reinstall --no-deps $whl.FullName
} else {
    python -m pip install --user --force-reinstall --no-deps $whl.FullName
}
if ($LASTEXITCODE -ne 0) {
    [Console]::Error.WriteLine("build-connav.ps1: the wheel was not installed; the engine in the checkout is built")
}
exit $LASTEXITCODE
