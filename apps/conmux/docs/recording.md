# Recording, rewind and replay

conmux keeps what a pane showed in two ways, and plays both back with the same player.

| | Flight recorder | Recording |
|---|---|---|
| Where | a ring in memory, per pane | a `.cmrec` file in `<state dir>/recordings` |
| When | always on (2 MiB per pane) | when you start it (or always, with `CONMUX_ALWAYS_RECORD`) |
| Reaches back | the last few minutes, as far as 2 MiB hold | from the start to the stop |
| Use | rewind a live pane; save the past after the fact | keep a session; share it; export it |
| Survives | detach, a client that dies, `conmux upgrade`, a server crash (the screens, not the scrollback) | everything, it is a file |

Neither writes anything while the pane is idle. A pane that changes nothing writes no bytes and arms no timer. The format of the file is in [cmrec.md](cmrec.md); this page is how to use it.

## Rewind: what was on the screen a minute ago

**Rewind** (`Ctrl+B U`, menu Record > Rewind, also in the pane's right-click menu) opens the player's scrub bar over the live pane and steps back through the flight recorder while the program keeps running underneath. It shows what scrollback cannot: the screen of vim, htop or `less` you have left, and anything the program erased. `Esc` or `q` returns to the live pane. The bar shows `REWIND 00:12` in the status line while it is open.

The player's keys (the same in rewind, in "open recording" and in `conmux replay`):

| Key | Does |
|---|---|
| `Space` | play or pause |
| `Left`, `Right` | back or forward 5 s |
| `PgUp`, `PgDn` | back or forward 60 s |
| `Home`, `End` | start, end |
| `+`, `-` | speed: 0.25, 0.5, 1, 2, 4, 8, 16 times |
| `.` | one record forward |
| `n`, `p` | next, previous mark |
| `/`, `N` | search text, search again |
| `q`, `Esc` | leave |
| click or drag on the bar | scrub; the wheel steps 5 s |

Waits between two records longer than the idle cap (2 s by default) are shortened to it, as asciinema's `idle_time_limit` does.

**Save replay** (`Ctrl+B Y`, Record > Save replay...) writes the ring, or its last N minutes (it asks; empty means all of it), as a normal `.cmrec` in the recordings directory, and shows the path. Use it when you notice a second too late that you wanted the last ten minutes.

**Flight recorder on/off** (`Ctrl+B F`, Record > Flight recorder on/off) toggles the ring of the active pane. At server start, `CONMUX_FLIGHT_RECORDER=<KiB>` sets its size per pane and `CONMUX_FLIGHT_RECORDER=0` (or `off`) turns it off for every pane. With the default of 2 MiB per pane, ten busy panes hold 20 MiB. A pane that has not changed holds none of it; pages are allocated as blocks are written.

A secret a program prints is in the ring and in any recording, because output is recorded as it is shown. Turn the ring off for a pane that will show one.

## Recording to a file

**Start recording** (`Ctrl+B R`, Record > Start recording...) offers four choices:

| Choice | Meaning |
|---|---|
| This pane, diff (default) | the rows that changed, at most 30 records a second (4 while the pane floods); a redraw that leaves the grid as it was writes nothing. Small for chatty programs |
| This pane, stream | the exact bytes the program wrote, with their timing. Exports to asciicast without loss |
| Whole session, diff | every pane of the session, panes created later too; the files go in the recordings directory |
| Whole session, stream | the same, in stream mode |

**Stop recording** is `Ctrl+B E`. **Bookmark** (`Ctrl+B M`) sets a mark with a text of your own; marks show in the player's bar and `n` and `p` jump between them. With shell integration (`conmux shell-init`, see [shell-integration.md](shell-integration.md)) the prompt marks of OSC 133 are recorded too. The status line shows `REC` while a pane of the session is recorded.

Files are named `<server>-<session>-p<pane>-<date>-<time>.cmrec` in `<state dir>/recordings` (mode 0600). A crash loses at most the last second: the file is written in compressed blocks flushed every second or at 64 KiB, and a missing footer index is rebuilt by a scan.

**Keystrokes.** By default only output is recorded. The commands that start a recording take `input: true` (`conmux control`, see [protocol.md](protocol.md)) to record the keys sent to the pane too; the client's dialog does not offer it. Input is never written while the pane has echo off with the line discipline on, which is what a password prompt looks like, whatever the setting.

**Always record.** `CONMUX_ALWAYS_RECORD=diff` or `stream` in the server's environment records every new pane from its start. The same switch is the server option `always-record`.

## Open a recording and replay it

- Inside a session: **Open recording...** (`Ctrl+B O`, Record menu) picks a `.cmrec` or an asciicast `.cast` file and shows it in the active pane, read-only, with the player's bar. The pane keeps running underneath.
- On its own: `conmux replay FILE` plays a file in the terminal. `--speed N` sets the speed (0.25 to 16), `--idle-cap SECS` the longest wait between two records (default 2; 0 means none).

Seeking goes through keyframes written every 30 s of activity or 2 MB: a keyframe needs nothing before it. A synthetic one-hour recording at 120x40 seeked in 2.4 ms on average and 25 ms at worst on WSL.

## Export and import

| Task | Command |
|---|---|
| asciicast v2 | `conmux replay FILE --export-cast OUT.cast` |
| asciicast v3 | `conmux replay FILE --export-cast OUT.cast --v3` |
| Plain text (the lines as they scrolled off, then the last screen) | `conmux replay FILE --export-text OUT.txt` |
| Replay an asciicast file | `conmux replay FILE.cast` (or Open recording...); it is converted to a stream recording in a temporary file |

A stream recording exports to asciicast without loss; the first event paints the screen the recording started on. A diff recording exports each change as the ANSI sequence that turns the previous screen into the next, so the cast is faithful to what was shown, not to the bytes the program wrote. asciicast v2 and v3 headers and event codes follow the asciinema specification. Files are read and written in pieces: no recording is loaded whole.

## Searching recordings

`conmux search PATTERN --recordings` searches the recordings in the state dir as well as the history of every pane. A hit in a recording opens the recording at its start, not at the line.

## Cost

Measured on WSL (Python 3.9.21): a record of a full 100x60 scrolled screen costs 0.22 ms on the server's loop thread, a key echo 9 microseconds. Compression and file writes run on a worker thread. An idle pane wrote 0 bytes in 60 s. `yes` for 30 s at 200x60 left 10 278 bytes in a 2 MiB ring. A 20 MB `cat` gave a 1 400-byte diff recording and a 279 KB stream recording. Measured at load 12 to 16 on a shared machine.

## Limits

- File recordings end at `conmux upgrade`; start a new one afterwards. The flight recorder survives it.
- After a server crash the screens come back from the ring, but the scrollback is lost, and so is up to about one second of output the dead server had read. A pane whose ring was toggled off and on comes back blank.
- The recording dialog offers diff and stream and the pane or the session; a directory or a file name of your own, and input recording, need `conmux control` or the commands in [commands.md](commands.md) (`record-start`).
- A diff recording is not a byte-exact record: if you need the bytes, use stream.
