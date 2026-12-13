# Build the hand-out zips (with the Rust accelerator inside) into dist\ and
# verify them. See tools\make_release.py for the one-time setup.
#   tools\release.ps1
#   tools\release.ps1 --skip-build      reuse dist\core-wheels
#   tools\release.ps1 --distro Ubuntu   another WSL distribution
# Windows PowerShell 5.1 compatible.
python (Join-Path $PSScriptRoot "make_release.py") @args
exit $LASTEXITCODE
