# ConsoleUI

ConsoleUI (`console_ui`, package `console-ui`) is a dependency-free Python framework for text-mode interfaces: the kind that run in a terminal or over SSH. It draws a character-cell buffer with 24-bit ANSI colour, and it handles keyboard and mouse input. It runs on Linux, macOS, SSH sessions and Windows 10+ consoles, and needs only the standard library.

## What it provides

- **Widgets**: buttons, checkboxes, text fields, lists, tables, dropdown menus, tabs, split panes, scroll views and charts.
- **Dialogs and overlays**: message boxes, input boxes, confirmations, file dialogs, a command palette, help popups, toasts and tooltips.
- **Layout**: `Flex` and `Grid` containers that size their children, and a page stack for multi-screen programs.
- **Forms**: a form layer of labelled fields, with per-field error markers.
- **Rich content**: a terminal emulator widget, a Markdown view, a text view with markup, images (cells, kitty or sixel) and file widgets that handle files of any size.
- **Themes and languages**: 21 bundled themes, your own theme files, and English, German, Spanish, French and Hungarian text.
- **Testing**: a headless harness that drives an application and checks the screen frame by frame.

## Where it runs

| Part | Where | Notes |
|---|---|---|
| The framework | `console_ui/` in this repository | Pure Python, standard library only |
| Optional accelerator | `rust/` | `console-ui-core`: the same output, faster hot paths; used automatically when installed |

Install from the repository root with `python3 -m pip install .`. Requirements and the vendoring model are in the [install page](../guide/en/programmer/install.md).

## Start here

- Run an application: [Run an application](../guide/en/user/run.md).
- Write your first one: [First application](../guide/en/programmer/first-app.md).
- The rest of the library, by topic: the [ConsoleUI guide](../guide/en/index.md). Its programmer part covers layout, widgets, input, the event loop, rendering, overlays, themes and localisation, page specs, transports, platforms and testing.

## Used by CONMUX

CONMUX, the terminal multiplexer in `apps/conmux/`, is a ConsoleUI application. Its client, its menus and CONMUX desk are all built from ConsoleUI widgets. See [conmux.md](conmux.md).
