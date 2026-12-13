# Layout presets and layout files

## Presets

`select-layout` (client: Pane keys `Ctrl+B Alt+1` to `Alt+5`, `Ctrl+B Space` for the next one, menu Window, palette) arranges the panes of the active window, keeping their order:

| Preset | Result |
|---|---|
| `even-horizontal` | all panes side by side, equal widths |
| `even-vertical` | all panes stacked, equal heights |
| `main-horizontal` | the first pane on top (60 % of the height), the others side by side below |
| `main-vertical` | the first pane on the left (60 % of the width), the others stacked on the right |
| `tiled` | a grid with `ceil(sqrt(n))` columns, filled row by row; a last row with fewer panes has wider ones |

Zoom ends. `Ctrl+B Space` goes through the presets in the order above and wraps.

## Layout files

Files `NAME.json` in `$XDG_CONFIG_HOME/conmux/layouts/` (default `~/.config/conmux/layouts/`); `NAME` is `A-Z a-z 0-9 _ . -`, 1 to 64 characters. They are read from that directory and nowhere else, and are refused when the directory or the file is not owned by you or is writable by group or others (`chmod go-w`). A symbolic link to a file of yours is fine. At most 256 KiB.

```json
{
  "version": 1,
  "name": "project",
  "windows": [
    {
      "name": "dev",
      "layout": {
        "split": "h",
        "ratios": [3, 1],
        "children": [
          {"cwd": "~/src/app", "command": ["vim", "."], "title": "editor", "focus": true},
          {
            "split": "v",
            "children": [
              {"cwd": "~/src/app", "command": "make watch"},
              {"cwd": "~/src/app"}
            ]
          }
        ]
      }
    },
    {
      "name": "logs",
      "preset": "even-vertical",
      "panes": [{"command": ["tail", "-f", "/var/log/syslog"]}, {}]
    }
  ]
}
```

| Key | Where | Meaning |
|---|---|---|
| `version` | top, required | `1`. A larger number is refused with "written by a newer conmux" |
| `name` | top, optional | informational |
| `windows` | top, required | 1 to 64 windows |
| `name` | window | window name, 1 to 64 characters |
| `index` | window | window number; another number is used when it is taken. Absent: the next free one |
| `active` | window | the window to show (default: the first) |
| `layout` | window | a split tree (below). Exactly one of `layout` or `panes` |
| `panes`, `preset` | window | a list of panes arranged by a preset (default `even-horizontal`) |
| `split` | split node | `"h"` (side by side) or `"v"` (stacked) |
| `children` | split node | 2 to 64 nodes (splits or panes); nesting up to 16 deep, 64 panes per window |
| `ratios` | split node | one number above 0 per child; shares of the space (default: equal) |
| `cwd` | pane | start directory: `~` is expanded, a relative path counts from the directory `conmux new` or the apply command was run in; a missing directory falls back to `$HOME` |
| `command` | pane | the program to run: a list of words, or one string split like a shell would (no shell is run: no pipes, no variables). Absent: your shell. A pane whose command ends goes away, as any pane does |
| `title` | pane | initial pane title (programs may change it) |
| `focus` | pane | the pane that starts active (at most one per window) |
| `kind` | pane | `"shell"` (default) or `"fm"`: a file-manager pane. It has no process: `cwd` is its left panel (default `$HOME`), `right` its right one (default: the same); `command` is not allowed. Saved layouts and saved sessions record an fm pane this way, with its two directories only (the panel state of the file manager is kept in its own snapshot) |
| `right` | pane | the right panel of an `fm` pane |

Unknown keys are errors (a typo is reported, not ignored). A file that is not valid reports the path of the key, e.g. `layout.windows[0].layout.children[1]: unknown key 'cmd' (file ~/.config/conmux/layouts/x.json)`, and nothing is created: validation covers the whole file before the first pane starts. The server validates again what a client sends.

Pane output, titles and directory names never become part of a layout: only what is in the file, or what `save-layout` read from the server's model, is written.

## Using them

- `conmux new --layout NAME [-s SESSION]`: a new session with the windows of the file.
- Client: `Ctrl+B L` (or menu Window, "New window from layout file...") adds the file's windows to the session; `Ctrl+B S` ("Save layout as...") writes the active window as a layout file (it asks before replacing one).
- `conmux layouts` lists the files and checks them (exit status 1 when one is invalid); `conmux layouts NAME` shows what a file holds; `conmux save-layout NAME [-t SESSION] [--session] [--force]` saves from the command line.

A saved layout holds the split structure and ratios, each pane's directory (from OSC 7 when the shell sent one, else `/proc/<pid>/cwd`), its title, and a `command` only for panes that had one declared (given in a layout file or with `set-pane-command`): a command is never guessed from the process list.

## Saved sessions

The server saves the shape of every session so that it can come back after a reboot or `conmux kill-server` (a crash while the machine stays up needs none of this: the panes live on in the PTY host).

What is saved, per session: its name, size, `remain-on-exit`, its `theme` (when it has one), and its windows in the layout-file format above, with `index` and `active` set: split structure and ratios, each pane's directory (from OSC 7 when its shell sent one, else `/proc/<pid>/cwd`), its title, and its **declared command**, which is a command given in a layout file, with `split` / `new-window` / `new` as an explicit command, or with `set-pane-command` (`Ctrl+B C`). A pane without one comes back as your shell in its directory: conmux never guesses a command from the process list and never re-runs what merely happened to be running in a shell. **Scrollback and screen contents are not restored**; the programs start fresh.

Where and when: `<state dir>/resurrect/<server>.json` (default `~/.local/state/conmux/resurrect/default.json`, 0600 in a 0700 directory, written to a temporary file and renamed). It is rewritten 2 seconds after the first of a burst of changes (layout, window or session created, killed or renamed, a pane that ended, a title or a directory announced by OSC 7, and Enter typed into a pane, which may have been a `cd`), only when its content differs, and once more, with `fsync`, when the server stops cleanly (`kill-server`, SIGTERM, the last session ending). One timer exists between a change and its write; nothing runs while nothing changes. A session you kill is dropped from the file; when no session is left the file is removed.

```json
{
  "version": 1,
  "server": "default",
  "sessions": [
    {
      "name": "work",
      "order": 12,
      "size": [200, 59],
      "options": {"remain-on-exit": false, "theme": "dracula"},
      "layout": {"version": 1, "name": "work", "windows": [ ... as in a layout file ... ]}
    }
  ]
}
```

`order` says how recently the session was used (the highest is the newest). A server that starts fresh moves the file it finds to `<server>.saved.json` (merged with an older one of that name: the newer session wins), so what it writes itself never replaces sessions that were not restored yet.

- `conmux restore [NAME ...]` starts the server if needed and brings back the saved sessions (all, or those named), then prints how to attach; a name already in use is skipped with a note; restored sessions leave the saved file. `conmux restore --list` shows what was saved, without a server.
- `conmux new -A [-s NAME]` attaches to the session NAME (default: the most recent one) if it exists, else restores it from the saved sessions, else creates it.
- A file that is damaged (not JSON, a field out of range, a layout that does not validate, a version this conmux does not know, loose permissions) restores **nothing**: the server logs why and answers `restore` with the reason, the file is set aside as `<server>.saved.json.damaged`, and the server keeps running (`new -A` creates a new session instead).

## Floating panes

Layout files, `conmux save-layout` and the saved sessions hold **tiled panes only**. A floating pane or popup is not written: `dump-layout` (and with it the client's "Save layout as..." and `conmux save-layout`) answers with a note, `1 floating pane not saved: a layout file holds the tiled panes`, and a session restored after a reboot has no floating panes. Presets (`select-layout`) arrange the tiled panes and leave the floating ones where they are. A window needs one tiled pane: a window whose tiled panes are all gone while floating ones remain gets its lowest floating pane as the tiled one.

## Protocol

`select-layout {name | cycle: true, window?}`, `apply-layout {layout, cwd, env, session?}`, `dump-layout {window?, session?, all?}` and `new {layout, ...}`: see `protocol.md`.
