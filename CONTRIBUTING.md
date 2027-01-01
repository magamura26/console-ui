# Contributing

Bug reports, fixes and new widgets are welcome. A few rules keep the project
small, portable and predictable.

## No third-party dependencies

`console_ui` uses the standard library only: `os`, `sys`, `shutil`, `select`,
`termios`, `tty`, `json`, `re`, `time`, `datetime`, `pathlib`, and
`ctypes`/`msvcrt` on Windows. It has to run on servers with a bare Python and
no package index, where the source tree is simply copied over. pytest is a
developer tool for running the suite; nothing under `console_ui/` imports it.

`conmux` follows the same rule (it depends only on `console-ui`). The Rust
accelerator in `rust/` is optional and must never be required: every code path
has a pure-Python equivalent with the same output, byte for byte.

The compiled modules are built from crates, which are compiled into them
(`rust/README.md`). No new crate without agreement; after a change of
`rust/Cargo.lock` run `python tools/rust_licenses.py --write`, then `--check`.

The oldest supported Python is 3.9; `tests/test_python_floor.py` rejects newer
syntax and standard-library calls.

ConNAV (`apps/connav`) is the one application that requires a Rust engine of
its own (`rust/connav-core`, `rust/connav-py`). The Python side keeps the
dependency rule; the rule that the Rust core is optional does not apply to it.
Its boundary rules:

- The engine owns the data and the threads; Python draws and asks.
- `unsafe` code is only under `sys/` in `connav-core`.
- `apps/connav` makes no file-system call outside `core/state.py`.
- The Python side starts external programs only in `core/programs.py`.
  Shells run in console_ui's `ShellTerminal`; the `ssh` of an SFTP site is
  started by the engine.
- Crates are small and pure Rust: `regex-automata`, `libc`, `sha2`, `md-5`,
  `crc32fast`, `miniz_oxide`, `windows-sys`, `bzip2` (with its Rust back end)
  and `lzma-rust2`, and for the secret store `argon2`, `chacha20poly1305`,
  `getrandom` and `zeroize`. A crate that needs a C compiler is not taken,
  with one exception: `ring`, for the TLS of FTP sites (`suppaftp`, `rustls`).

## Run the tests

```sh
tools/test.sh                 # POSIX: python -m pytest tests -q
tools/test.sh --core both     # also against the Rust accelerator, if built
```

```powershell
.\tools\test.ps1              # Windows
```

conmux has its own suite (Linux only for most of it):

```sh
PYTHONPATH=.:apps/conmux python3 -m unittest discover -s apps/conmux/tests -t apps/conmux
```

pytest is the runner because three files (`tests/test_app_tick.py`,
`tests/test_widgets_ext_list.py`, `tests/test_widgets_ext_textview.py`) use
pytest-style bare functions, which `python -m unittest discover` does not
collect.

The keyboard and mouse layers have two real backends (`keyboard.py` on POSIX,
`keyboard_win.py` on Windows), so a change there should pass on both. The suite
is headless: it stubs `termios`/`tty` and never calls `app.run()` or `RawMode`,
so it runs on either platform without a terminal.

New behaviour needs a test in `tests/`, in the style of its neighbours: build
the widget, dispatch keys or mouse events directly, draw onto a `Screen`, assert
on cells.

## Commits and changes

- One commit per self-contained change that leaves the suite green.
- Conventional-commit subjects: `feat:`, `fix:`, `docs:`, `refactor:`, `test:`,
  `chore:`.
- Anything user-visible gets a `CHANGELOG.md` entry in the same commit.
- The version lives only in `console_ui/__init__.py` (and
  `apps/conmux/conmux/__init__.py`); `pyproject.toml` reads it from there.

## Keep the package boundary one-directional

Nothing under `console_ui/` may know about a particular application. If an
application needs behaviour the package lacks, add it here generically.

## Text-mode conventions

- Every glyph is a real character, every colour a 24-bit ANSI escape resolved
  through a theme *role* name, never a hard-coded `#rrggbb` inside a widget.
- Widgets draw into the cell buffer and return `True`/`False` from `on_key` to
  say whether they consumed the key. Returning `True` for a key you did not
  handle swallows it from the app.
- Screen space is the scarcest resource: do not spend a row on chrome that a
  border row could carry (a title goes on the top border line, a scrollbar on
  the right border column).
- Measure text in display columns with `Screen.display_width(s)` (a wide glyph
  counts two columns, a combining mark none), as the widgets do.
- Give every new widget a distinct `kind` string, a `PROPS` tuple that matches
  its constructor, and constructor arguments that a JSON page spec can express
  (see `docs/spec-format.md`).
