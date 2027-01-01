# Install

console_ui is one Python package with no dependencies. Install it with pip from a clone of the repository, or copy the package directory into your project.

## Requirements

- Python 3.9 or newer. `console_ui/__init__.py` sets `MIN_PYTHON = (3, 9)`. On an older interpreter, `import console_ui` raises `ImportError` with the message `console_ui needs Python 3.9 or newer`, followed by the running version.
- No third-party packages.
- A terminal with 24-bit colour, on Linux, macOS (not tested yet) or a Windows 10+ console, locally or over SSH. See [Platform backends](platforms.md).

## Install with pip

From PyPI:

```sh
python3 -m pip install console-ui            # the console-ui package
python3 -m pip install "console-ui[fast]"    # with the Rust accelerator (console-ui-core)
python3 -m pip install conmux                # conmux (Linux only; installs console-ui too)
```

Or from the repository root:

```sh
python3 -m pip install .                 # the console-ui package
python3 -m pip install ./apps/conmux     # conmux, the terminal multiplexer (Linux only)
```

conmux depends on console-ui, so install console-ui first.

ConNAV (`apps/connav`, Linux and Windows) needs a file engine in Rust, which `tools/build-connav.sh` (Windows: `tools\build-connav.ps1`) builds into the checkout. Then `python3 -m apps.connav` starts it from the repository root. `apps/connav/README.md` describes the build and the installation. The engine needs nothing installed beside it: the crates it is built from are compiled in. Building it needs a C compiler as well, for the TLS crate `ring`.

## Use it from the repository

The package directory `console_ui/` sits at the repository root, so a script there imports it directly:

```python
from console_ui import App
```

The demo works this way. Run it from the repository root: `python run_demo.py`.

## Copy it into a project

Because console_ui uses the standard library only, a copy of the `console_ui/` directory is a complete install. This suits servers with a bare Python and no package index: the copy travels with your source tree. Put the directory that holds `console_ui/` on `sys.path`, for example from a module one level below your project root:

```python
import os, sys
_here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(_here, "..", "vendor"))   # vendor/console_ui/
```

A git submodule or `git subtree` works the same way. Keep `import console_ui` statements lazy, inside functions or below the path insert, so the non-UI part of your program still imports on a machine without `termios` or `tty`.

## The optional Rust accelerator

`console-ui-core` (source in `rust/`) speeds up rendering, drawing and image decoding; output stays the same byte for byte. The crates it is built from are compiled in (`rust/README.md` lists them). Building it needs a Rust toolchain and maturin:

```sh
python3 -m pip install maturin
tools/build-core.sh          # Windows: tools\build-core.ps1
```

The wheel lands in `rust/target/wheels/` and is installed into the running Python. [Performance](performance.md) describes the backends and `CONUI_CORE`.

A second optional module, `console-ui-svg`, draws SVG pictures. It is built the same way with `tools/build-svg.sh` (Windows: `tools\build-svg.ps1`) and does not need the accelerator. See [SVG](rich-content.md#svg).

## Next

- [First application](first-app.md): a working program.
- [Architecture](overview.md): the modules and the package boundary.
