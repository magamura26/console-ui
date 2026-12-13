# Run an application

A console_ui application runs in one terminal window and takes over that window until it quits. This page covers what you need to start one, what the screen contains, and how to leave.

## Requirements

- Python 3.9 or newer. console_ui has no third-party dependencies.
- A terminal that supports 24-bit colour (truecolor). Current terminal emulators do. For a terminal without it, see [Display and terminal](display.md).
- A terminal on Linux or macOS (not tested yet), or a Windows 10+ console, locally or over SSH. Both take mouse input.
- A window of at least 100 columns by 30 rows to see every demo page.

## Start the demo

Run this from the repository root:

```powershell
python run_demo.py
```

The demo opens on a Home page. Its menus, Features, Use cases and Lab, list 37 pages (38 on Linux, which adds the Shell page). `Ctrl+P` finds any page by name. To open a page directly, give its id:

```powershell
python run_demo.py --page forms
python run_demo.py --list
```

`--list` prints every page id. The Syntax page (`--page syntax`) shows code coloured in every shipped language, in an editable text area and in Markdown code blocks, and recolours it when you change the theme. The Tour menu plays the demo by itself. `docs/demos.md` describes the pages, the command-line options and the keys.

## The screen

- **Menu bar.** When an application has menus, row 0 is the menu bar. Press F10 to open it. At its right end, the `≡` menu holds the system items: Help, Theme, Language, About and Quit. See [Menus, help and dialogs](menus-help-dialogs.md).
- **Panels.** Controls sit in bordered panels. Panels and dialogs cast a shadow.
- **Status bar.** Short messages from the application appear on the status bar.
- **F-key bar.** Some applications show a bar of F-key hints on the last row.

The focused control is the one that receives keys. [Keyboard](keys.md) explains how focus moves.

## Start-up effects

An application can open with an animation, and its first frame can fade in from the terminal's background colour. Both are set by the application, or in the configuration file when the application reads it, see [Configuration and environment](config.md). A key pressed during the animation is kept and handled when the animation ends.

## Resize

Resizing the window redraws the screen at the new size. An open dialog is not rebuilt while it is up.

## Quit

Press Ctrl+Q or Ctrl+C. The terminal is restored when the application exits. If the fade is enabled, the screen fades out before the application closes.

Some applications ask before they quit when there is unsaved work. The page designer does this; see [Page designer](designer.md).
