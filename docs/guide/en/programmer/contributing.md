# Contributing

The full rules are in `CONTRIBUTING.md` in the repository root. This page sums them up.

## Standard library only

The package imports nothing outside the Python standard library: `os`, `sys`, `shutil`, `select`, `termios`, `tty`, `json`, `re`, `time`, `datetime`, `pathlib`, and `ctypes` and `msvcrt` on Windows. It has to run on servers with a bare Python and no package index, where the source tree is simply copied over.

- pytest is a developer tool for running the suite. Nothing under `console_ui/` imports it.
- The Rust accelerator in `rust/` is optional. Every code path has a pure-Python equivalent with the same output.

## Tests pass on Windows and POSIX

```sh
tools/test.sh
```

```powershell
.\tools\test.ps1
```

Both scripts run `python -m pytest tests -q` from the repository root. [Testing](testing.md) explains why pytest is the runner and what the suite covers.

Both platforms count because the keyboard and mouse layers have two backends: `keyboard.py` on Unix and `keyboard_win.py` on Windows. The suite is headless, so no terminal is needed on either platform.

New behaviour needs a test in `tests/`, written like the tests around it: build the widget, dispatch keys or mouse events to it directly, draw onto a `Screen`, and assert on cells.

## Commits

- One commit per self-contained change that leaves the suite green.
- A conventional-commit subject: `feat:`, `fix:`, `chore:`, `docs:`, `refactor:` or `test:`.
- A user-visible change gets a `CHANGELOG.md` entry in the same commit.
- `__version__` lives in `console_ui/__init__.py`; `pyproject.toml` reads it from there.

## The package boundary runs one way

Nothing under `console_ui/` knows about an application built on it. When an application needs behaviour the package lacks, add it here in a generic form.

## Text-mode conventions

- Every glyph is a real character. Every colour is a 24-bit ANSI escape resolved through a theme role name. A widget never contains a hard-coded `#rrggbb`.
- A widget draws into the cell buffer. `on_key` returns True when the widget used the key and False when it did not. Returning True for a key the widget did not handle hides that key from the app.
- Screen space is the scarcest resource. Do not spend a row on chrome that a border row can carry.
- Measure text in display columns with `screen.display_width(s)`, which counts a wide glyph as two columns and a combining mark as none. `Screen.text_center` and `Screen.text_right` still place a string by its length in characters.

## Next

- [Testing](testing.md): the harness, snapshots and the test suite.
- [Architecture](overview.md): the modules and the package boundary.
