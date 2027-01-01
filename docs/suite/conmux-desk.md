# CONMUX desk

`conmux desk` shows every session of a CONMUX server as a live window on one screen. You open, move, resize, maximize and close the windows with the mouse and the menus, the way a desktop's window manager works. Each window is a normal CONMUX client, so every CONMUX key works inside it.

It runs on Linux, in a terminal, like the rest of CONMUX. It is built from ConsoleUI widgets: the menu bar, the windows, the taskbar and the dialogs.

## Start it

```sh
conmux desk               # the desk, on the default server
conmux desk -L NAME       # the desk, on the server named NAME
conmux desk --force       # allowed inside a CONMUX pane; the session it runs in is left out
```

Without `--force` the desk refuses to start inside a CONMUX pane. With `--force` the session that the desk runs in is hidden everywhere on the desk: it has no window and no taskbar entry, and it is not listed in Open.

With no server running, the desk opens empty. **New session** starts the server, as `conmux new` does, and creates a session.

## The screen

| Part | Content |
|---|---|
| Row 0 | The menu bar: the `≡` system menu, **Session**, **Window**, **Desk**. The desk key (F12), a click on a menu label, or a click on the `≡` at the left of the taskbar opens it |
| Desktop | The windows, one per open session |
| Taskbar (bottom) | One entry per open window, then a dim entry `·` for each session that has no window (a click opens it). The bottom row also holds the `≡` |

A window's title is what the program in it sets (`session: pane title`), or the session name when nothing is set. A rename of the session changes the name in the title.

## Keys

| Key | Action |
|---|---|
| F12 | Opens the menu bar. It is the only key the desk keeps for itself |
| Every other key | Goes to the active window, including Tab, Ctrl+C, F6, F8, F9, F10 and Alt+letter |
| While a menu or dialog is open | Keys go to the menu or dialog |

Each window action is also a menu item, so the desk needs no key of its own beyond F12.

Inside a window the CONMUX keys work as usual. The prefix is `Ctrl+B`, so `Ctrl+B d` detaches the window's client, `Ctrl+B %` splits its pane, and `Ctrl+B [` starts copy mode. See the [keys reference](../../apps/conmux/docs/keys.md).

## Mouse

| Action | Effect |
|---|---|
| Drag a title bar | Move the window |
| Drag the `◢` corner | Resize the window |
| Double-click a title bar, or click `□` | Maximize, or restore |
| Click `×` | Close the window. This detaches; the session keeps running |
| Click a taskbar entry | Raise the window; click the active window's entry to minimize it |
| Click a dim taskbar entry (`·`) | Open that session in a window |
| Right-click a title bar, a taskbar entry or the desktop | Opens a menu for it |
| Right-click inside a window | Goes to the program in the window, not to the desk |
| Click the menu bar | Opens the menu bar |

## Menus

**Session**

| Item | Effect |
|---|---|
| New session | Creates a session in the home directory and opens a window on it |
| New session named... | As above, with a name you type |
| Open session... | Choose a session that has no window; the count of such sessions is shown |
| Open all | Opens a window for every session that has none |
| Rename session... | Renames the session of the active window |
| Close window | Closes the active window (detaches) |
| Kill session... | Ends the session of the active window, after asking |

**Window**

| Item | Effect |
|---|---|
| Tile | Arranges the open windows in a grid |
| Cascade | Stacks the open windows, one over another |
| Maximize, or Restore | For the active window |
| Minimize | Minimizes the active window |
| Next window, Previous window | Cycles the open windows |
| `1 name` to `9 name` | Raises the window of that session; a minimized one is marked |

**Desk**

| Item | Effect |
|---|---|
| Keys and mouse... | Shows a help box with the desk keys and mouse actions |
| Quit desk | Saves the window positions, detaches every client, and ends the desk. The sessions keep running |

**Window menu** (right-click on a title bar or taskbar entry): Show, Maximize or Restore, Minimize, Rename session..., Close window (detach), Kill session....

**Desktop menu** (right-click on the desktop or an empty taskbar): New session, Open session..., Tile, Cascade, Keys and mouse....

**Taskbar entry for a session with no window**: Open, Rename session..., Kill session....

## Windows and sessions

- There is one window per session. A window is tied to the session's id, so renaming the session keeps the window.
- Opening a window attaches a client to the session with `conmux attach -t NAME --no-status`. The session takes the size of the window's client, and the client last used sets it.
- At the start, at most **nine** windows open: first the windows that were on top when the desk last closed, then the oldest sessions. The others wait in the taskbar and in **Session > Open session**.
- Closing a window detaches its client. The session keeps running, and the window becomes a dim taskbar entry.
- When a client ends by itself (for example `Ctrl+B d` inside the window, `kill-session`, or the server stopping), its window leaves the desk and a toast says why, with the last line the client printed.

## Sessions made elsewhere

The server does not announce a session when one is created, renamed or killed. The desk asks the server for its session list once a second. A session created in another terminal appears on the desk within about a second, as a taskbar entry. A rename or a kill made elsewhere is picked up the same way.

If the server stops answering for five seconds, the desk drops the connection and tries again every second. A server started elsewhere is found without a restart.

## No server, and the last session

- The desk opens empty when no server is running.
- Killing the last session makes the server exit, and the desk shows an empty desk.
- A session the desk creates starts in the home directory. It gets only the environment that any client passes: `CONMUX`, `CONMUX_PANE`, `TERM`, and the size variables are never passed from the desk.

## Saved positions

Window positions are kept in `desk.json` under `$XDG_STATE_HOME/conmux/` (default `~/.local/state/conmux/`), mode 0600, per server and per session name. The file holds each window's position and size in cells, whether it is maximized, and the stacking order. A rename moves the position to the new name.

The file is read as empty when it is missing, damaged, larger than 256 KB, a link, or not owned by you. A desk never fails to start because of it. At most 256 windows are kept per server.

With no saved position, windows are tiled. A window alone on the desk takes four fifths of it, so it can still be dragged.

## Quit

**Desk > Quit desk**, or a SIGTERM or SIGHUP to the desk process:

1. The window positions are saved.
2. Every client is hung up.
3. The desk waits up to 3 seconds for the clients to exit. After that, a client still running gets SIGKILL one second later.
4. The desk ends. The sessions keep running; only the clients are gone.

A dialog open at that moment is closed.

## Limits and notes

- Linux only, as CONMUX.
- Each window's terminal keeps 200 lines of history. The client draws on the alternate screen, so the scrollback you read is the server's (see [copy mode](../../apps/conmux/README.md#copy-mode-and-search)).
- The desk's tests are in `apps/conmux/tests/test_desk.py`. They cover the menus, dialogs, drag and resize, closing and reopening windows, saved positions, quit, the no-server case and the session poll.
- The CONMUX-wide limits in the [CONMUX README](../../apps/conmux/README.md#known-limits) apply here too.

## Source

The desk is `apps/conmux/conmux/desk.py` (the module and its keys), `desk_menu.py` (menus and key help), `desk_poll.py` (the session poll) and `desk_store.py` (saved positions). `conmux desk` is defined in `conmux/cli.py`. Its command reference is in the [CLI reference](../../apps/conmux/docs/cli.md#conmux-desk).
