# Changelog

## 1.0.0: first public release

The first published version of the three packages in this repository.
Earlier development was not public; its version numbers are not continued.

| package | version | what it is |
|---|---|---|
| `console-ui` | 1.0.0 | the framework, pure Python, standard library only |
| `console-ui-core` | 1.0.0 | optional Rust accelerator; same output byte for byte |
| `conmux` | 0.1.0 | terminal multiplexer built on the framework (Linux only) |

`console-ui-core` carries the number of the `console-ui` release it belongs
to. The library loads it only when its `CORE_ABI` (5 in this release)
matches; otherwise it runs in pure Python.

What `console-ui` 1.0.0 holds:

- Cell buffer with dirty tracking and truecolor ANSI output; a transport
  layer for local terminals, pipes and remote clients.
- Keyboard and mouse input on Linux and Windows 10+ (click, drag, wheel,
  hover), bracketed paste, kitty keyboard protocol.
- Widgets: buttons, inputs, lists, tables, trees, tabs, menus, dialogs,
  forms, layout containers, floating windows with a desk and taskbar.
- Rich content: Markdown, images (PNG, GIF, JPEG, BMP, PNM; kitty, sixel and
  cell modes), line charts, syntax highlighting for 23 languages.
- File widgets for files of any size: viewer, editor, diff.
- A terminal emulator (`console_ui.vt`) with history, and terminal widgets
  that run a program in a pane.
- Themes (21, JSON), localization (English, German, Hungarian), page specs
  in JSON and a page designer.
- A demo (`run_demo.py`) and a guide (`docs/guide/`).

Limits a program in a terminal pane meets (`console_ui.vt`):

- at most 32 code points in one cell (`MAX_CLUSTER`);
- at most 65536 hyperlink targets and 4 MiB of target text
  (`MAX_LINKS`, `MAX_LINK_BYTES`);
- a failure in the Rust core raises an exception and closes that pane; the
  application goes on.

Known open issues are listed in [`docs/roadmap.md`](docs/roadmap.md) and,
for conmux, in [`apps/conmux/docs/security.md`](apps/conmux/docs/security.md).
