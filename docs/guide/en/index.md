# console_ui guide

console_ui is a text-mode user interface framework for Python. It draws windows, panels, lists, tables, forms and dialogs in a terminal, takes keyboard and mouse input, and paints 24-bit colour. It uses only the standard library. It runs on Linux and on Windows 10 and newer consoles, locally or over SSH; macOS uses the same code as Linux and is not tested yet.

This guide describes console_ui as of version 1.1.1 (`__version__` in `console_ui/__init__.py`).

## Two parts

| Part | For | Covers |
|---|---|---|
| [User guide](user/run.md) | People who run console_ui applications, including the demos and the page designer | Starting an application, keys, mouse, controls, menus, themes, configuration, the page designer, troubleshooting |
| [Programmer guide](programmer/overview.md) | People who build applications or widgets on console_ui | Architecture, installation, layout, widgets, input, the event loop, rendering, rich content, themes, specs, testing, contributing |

## Using this guide

Each page is one Markdown file under `docs/guide/en/`. `SUMMARY.md` sets the order of the pages and the navigation. The viewer `docs/guide/consoleui-guide.html` embeds every page, so it works offline. Open it in a browser, use the sidebar to move between pages, and press `/` to search all pages. Search matches every word you type, and the first result opens with Enter.

After editing a page, rebuild the viewer with `tools/build-guide.ps1`. The script also checks that every page listed in `SUMMARY.md` exists and that every link between pages resolves.

## Conventions

- In prose, keys are written as Ctrl+Q, Shift+Tab, F10. Where a page shows code, key names are the names the library uses, such as `CTRL_Q` and `BACKTAB`.
- Code, file names and environment variables are in fixed-width text. Paths are relative to the repository root. Environment variables are in upper case, for example `CONUI_LANG`.
- The package is `console_ui`. Import it with `from console_ui import App`.

## Not in this guide

- A generated API reference. The module and class docstrings in `console_ui/` are the reference. `python -m pydoc console_ui.widgets` prints them.
- The page spec file format. It is documented in `docs/spec-format.md`.
- The demo programs and what each one shows. They are listed in `docs/demos.md`.
- Release history. It is in `CHANGELOG.md`.
