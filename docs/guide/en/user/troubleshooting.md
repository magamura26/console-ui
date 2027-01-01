# Troubleshooting

Each entry gives a symptom, the likely cause, and the fix. Where a setting is named, see [Configuration and environment](config.md) and [Display and terminal](display.md).

| Symptom | Cause | Fix |
|---|---|---|
| Esc closes a dialog or menu too late, or not at all | The terminal waits 30 ms to tell Esc from an escape sequence, and a slow link can take longer | Set `CONUI_ESC_TIMEOUT=0.1`, or `esc_timeout` in the configuration file |
| Arrow keys arrive as stray letters | The escape sequence was split across packets on a slow link | Raise the Esc wait as above |
| Esc feels slow on a local terminal | The Esc wait is longer than needed | Set `CONUI_ESC_TIMEOUT=0.02` |
| Colours are wrong or washed out | The terminal does not support 24-bit colour | Set `CONUI_COLORS=256`, or `16` for the basic palette |
| Border lines show as letters or symbols | The font or console cannot draw box characters | Set `CONUI_PLAIN=1` |
| Text lands in the wrong column, stripes of a wrong colour stay behind, or stray characters such as `[12X` or `?2026h` show | The terminal does not know a sequence console_ui sends, and its `TERM` name does not say so | Set `CONUI_NO_SHORT_MOVES=1`, `CONUI_NO_ERASE=1`, `CONUI_NO_CARRY=1` and `CONUI_NO_SYNC=1`, then take them away one at a time. See [Configuration and environment](config.md) |
| Mouse clicks do nothing, or the terminal selects text instead | The terminal does not report mouse events, or mouse reporting is off in the terminal | Check the terminal's mouse setting. Copy with Ctrl+Insert |
| Copy with Ctrl+Insert puts nothing on the clipboard | The terminal does not support OSC 52 | Use a terminal listed in [Display and terminal](display.md#clipboard), or enable the option that allows it |
| The program fails with `stdin/stdout is not a console` on Windows | The program was started with its input or output redirected, or from a non-console process | Run it from a console window |
| Keys do not work on Windows | The console interface cannot be opened | Usually none is needed: the program falls back on its own. To force the keyboard fallback, set `CONUI_WIN_BACKEND=msvcrt`. It has no mouse |
| Pictures do not show, or show as text | The file cannot be read, or its format is not supported | Use a PNG, GIF, BMP (uncompressed, 24- or 32-bit), or binary PGM or PPM file. JPEG works only in baseline form, and progressive or CMYK JPEG files are refused |
| `SVG needs the module console-ui-svg` | SVG pictures need an optional compiled module that is not installed, or one of another version | Build it with `tools/build-svg.sh` (Windows: `tools\build-svg.ps1`). Without it an SVG can be read as text |
| Text is misaligned next to a border | Wide characters take two columns | See [Wide characters](display.md#wide-characters). The layout is otherwise intact |
| The screen fades slowly or lags over SSH | A fade sends the full screen for each step | Set `"intro_fade": false` in the configuration file, in an application that reads it. See [Configuration and environment](config.md) |
| The terminal stays in a strange state after a crash | The program was stopped while the terminal was in raw mode | Run `reset` in a Unix shell, or close and reopen the Windows console |

If a key or mouse event looks wrong and none of the settings above explains it, the programmer's guide describes the diagnostic program `tools/mouse_probe.py`, which prints the raw events the terminal sends.
