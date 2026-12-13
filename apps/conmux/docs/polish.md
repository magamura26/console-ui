# Config keys: themes, status line, links, paste

All keys live in the `apps.conmux` block of console_ui's config file (`~/.config/conui/config.json`, or `$CONUI_CONFIG`); a missing or damaged key is ignored and the default stays.

```json
{"apps": {"conmux": {
   "theme": "dracula",
   "palettes": {"dracula": ["#21222c", "#ff5555", "..."]},
   "palette": ["#000000", "..."],
   "status": {"left": ["session", "windows"],
              "right": ["prefix", "deck", "copy", "sync", "float", "badge", "ro", "rec", "title", "clock"],
              "sep": "  ", "clock": "%H:%M", "title": 40},
   "confirm_paste": 2}}}
```

## Themes

`View > Theme...` (prefix `T`, palette "View: Theme"; in `conmux desk`, Session > Theme...) shows console_ui's themes with a preview and applies the one picked to the client and to the panes. The choice belongs to the session: the client sets the session option `theme` on the server (`set-option`), LAYOUT carries it (`session.theme`), and every client of that session shows it, at attach, after a detach, a rename, `conmux upgrade` or a restore of saved sessions; a second client of the same session follows at once. A session that never picked one shows the default: `theme` in the config (set it by hand), else the built-in theme with xterm's colours for the panes. Picking a theme in one session changes no other session and not that default. A read-only client shows the theme it picks and keeps nothing. A server from before session themes refuses the option; the client then saves the choice as `theme` in the config, as it did before. The panes' 16 ANSI colours (colours 0 to 15 of the 256 a program can ask for) follow the theme: each of red, green, yellow, blue, magenta and cyan is taken from the theme role whose hue is nearest (`danger`, `success`, `warning`, `info`, `secondary` ...), made up where none is near, and moved towards the text colour until it has 3:1 contrast with the theme's background (`client_polish.ansi_for`); black, white and their bright versions follow the theme's own background and text. Colours 16 to 255 stay xterm's.

Which 16 colours a pane gets: `palettes[THEME]` (16 `#rrggbb`, pinned for one theme), else those derived from the theme once the session or the config names one (with neither, the panes keep xterm colours); then the colours of `palette` (the older key, as many as it lists) replace the first ones.

## Status line

`status.left` and `status.right` are lists of segment names, drawn left to right; a segment with nothing to show is skipped, unknown names are ignored. The default is the status line as it was before: `left: session, windows`, `right: prefix, deck, copy, sync, float, badge, ro, rec, title, clock`. `windows` is the window list (left only; leave it out to hide it; segments after it in `left` are not drawn).

| Segment | Shows |
|---|---|
| `session` | `[name]` |
| `windows` | `0:bash*  1:vim-` ... (click to switch) |
| `prefix` | `^Ctrl+B` while the prefix key is pending |
| `deck` | `REWIND 00:12` / `REPLAY ...` while a recording is shown in the pane |
| `copy` | `COPY` (`COPY +3`: new lines since it began) |
| `sync` | `SYNC` when the window has a synchronized-input group |
| `float` | `FLOAT 2` (`FLOAT 2 hidden`) |
| `badge` | `[✓ 1.2s]`, `[✗ 2 41s]`: the last command of the active pane (needs `conmux shell-init`) |
| `ro` | `RO` for a read-only client |
| `rec` | `REC` while a pane of the session is recorded |
| `title` | the active pane's title in quotes, cut to `status.title` characters (`title:20` for one segment) |
| `clock` | the time, `strftime` format `status.clock` (`clock:%a %H:%M` for one segment) |
| `host` | the machine's name |
| `text:LITERAL` | the text after the colon |

`status.sep` (at most 8 characters, default two blanks) goes between the segments of the right side.

## Links

A program's OSC 8 link is opened with Ctrl+click on it, or in copy mode with `O` on the link under the cursor (`View > Open the link under the cursor`, prefix `h`, enters copy mode first when it is not in it). A confirmation shows the URL and the link's text; only `http`, `https` and `file` links open, URLs of up to 1000 characters. `xdg-open` opens it when it is installed (WSL usually has none); otherwise the URL is copied to the clipboard and the status line says so.

## Paste

`confirm_paste` (default 2): a paste of at least this many lines into a pane whose program has not turned bracketed paste on asks first: Paste (`p`), Paste as one line (`o`: the lines joined with a blank), Cancel (the default; Escape). `0` turns the question off. A pane with bracketed paste on is never asked.
