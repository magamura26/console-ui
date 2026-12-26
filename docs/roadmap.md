# Roadmap

Work that is planned or under consideration. Nothing here is a promise or a
date. Finished work is in [`../CHANGELOG.md`](../CHANGELOG.md).

## Rust core: what to port next

The Rust core (`rust/`, loaded as `console_ui_core`) is optional. Every part
of it has a pure-Python twin that gives the same output, and the test suite
runs on both.

In Rust today:

- the terminal emulator (`console_ui.vt`), with history and snapshots;
- the lean renderer, colour and SGR building, `text`, `fill`, `cells`, the
  dirty-cell settle;
- character widths and cluster segmentation;
- image kernels: PNG unfilter, GIF LZW, JPEG decode, scaling;
- the syntax tokenizer;
- the PTY drain (POSIX).

The candidates below are ranked by the time the Python code takes today,
measured on 2026-12-27: Windows 11, Python 3.14.11, the Rust core loaded,
best of two or three runs on one machine. The gain of a port is not
measured. Time the code before starting one, and again after.

| # | Module | What moves to Rust | Measured in Python | Why | Benchmark |
|---|---|---|---|---|---|
| 1 | `widgets_image.py` | `Image._pixels` and `Image._cell_rows`: pixels to cells | A frame of 120 x 40 cells: 67 ms in `quad` mode, 25 ms in `braille`, 6 ms in `half` | A Python loop per pixel, run again for every frame of an animation. `quad` holds an animated GIF near 15 frames a second and blocks the loop meanwhile | none yet |
| 2 | `termgfx.py` | `sixel()` | 640 x 400 pixels: 48 ms | Run per frame in sixel mode. A port also makes a palette chosen per image affordable in place of the fixed 6 x 7 x 6 cube | none yet |
| 3 | `markdown.py`, `markup.py` | Parse and wrap | `markdown.render` of 269 KiB at width 100: 147 ms. `markup.parse` of 129 KiB: 29 ms; `markup.wrap` of the same: 8 ms | ConVU renders the preview again while the user types. The profile is flat (443 000 calls, no function above 10% of the time), so a port moves the whole parse and wrap, not one kernel. Rendering only the changed block in Python is the cheaper first step | none yet |
| 4 | `widgets_diff.py` | The diff itself (Myers or histogram) | 20 000 lines with 5% edits: 22 ms. 4 000 lines of 20 distinct values, no line unique: 319 ms; 1 500 such lines: 32 ms | The anchor cut makes the usual case fast. Input without unique lines goes to `difflib.SequenceMatcher` whole and grows with the square of its length | none yet |
| 5 | `cellcodec.py` | Frame encode and decode | A full frame of 200 x 60: encode 0.73 ms, decode 0.40 ms; with a style per cell 2.69 ms and 1.48 ms. A diff of one row: 0.013 ms | The speed gain is small. The reason to port is that the decoder reads frames from a remote server. `rust/conui-core/src/wire.rs` already holds the codec; it has no Python binding yet | `tests/bench/bench_cellcodec.py` |
| 6 | `bytesource.py`, `editbuf.py` | Regex search and replace-all | not timed | `Searcher` calls `bytes.find` and `re`, both C, so a port gains no speed. The Rust regex engine runs in linear time, so a pattern typed by the user cannot stall the editor | `tests/bench/bench_editor.py`, `bench_viewer.py` |
| 7 | `syntax/highlight.py` | The per-line state cache around the tokenizer | not timed | The tokenizer is in Rust, the bookkeeping loop is not. Gain only on long jumps and reloads | `tests/bench/syntax_bench.py` |

Not worth porting:

- `vt_history.py` compression: `zlib` is C already.
- `imagefmt.py` container parsing: the heavy kernels are in Rust, headers are cheap.
- `keyboard.py`: inputs are a few bytes. Dispatch of a key takes 5 to 11 microseconds.
- `widgets_data.py` sort and filter: works on Python objects and callbacks;
  the crossing costs what the port saves.
- `app.py` and the widget modules: layout and event code, no hot kernel. A
  frame of a `Tree` or a `DataTable` of 2 000 rows takes 2 to 3 ms
  (`tests/bench/pillars_bench.py --quick`).

Security side effect of 5 and 6: parsers of untrusted bytes (frames from a
remote server, file content) move to bounds-checked code.

Rules for any port:

- The Python implementation stays and remains the reference.
- The two must agree exactly; add a differential test like
  `tests/test_core_vt_parity.py`.
- A change of the binding's shape raises `CORE_ABI` in
  `console_ui/_accel.py` and `rust/conui-core/src/lib.rs`.

## Features under consideration

Found missing by a search of `console_ui/` on 2026-12-27. None is designed
yet. The order inside a group is the order of preference.

| Area | Missing | Note |
|---|---|---|
| Editor (`EditorView`) | Bracket matching, code folding, find in files, multi-cursor, minimap | ConVU gains the most |
| Terminal emulator (`console_ui.vt`) | Sixel and kitty graphics from the program in the pane | `TerminalView` shows nothing where such a program draws an image. The work is in the Rust emulator and its Python twin |
| Terminal output | Kitty Unicode placeholders and tmux passthrough for images; desktop notifications (OSC 9, 777, 99); pointer shape (OSC 22); bidirectional text | Without passthrough the kitty image mode does not reach the terminal through tmux |
| Widgets | Drag and drop between widgets; pie, scatter, heatmap and histogram charts; tag input; breadcrumb; big text | `Tree` drags only its scrollbar thumb. Big text exists only as the demo `demo/lab/bigtype.py` |
| App | Save and restore of the window layout and the session state | |

Order across the groups, with the Rust list above: the image ports (1 and
2), then bracket matching, folding and find in files, then graphics in the
emulator, then drag and drop, then the charts.

## Open security work

From the review of 2026-12-13. The HIGH and MED findings in the library and
the Rust core are fixed (see the changelog). Still open:

- Rust bindings: borrowed object pointers held across calls that can run
  Python code (`write.rs`, `render.rs`, `image.rs`); a size read before the
  type check in `write.rs`; `VtCore._import` trusts snapshot fields.
- Only the emulator object is marked failed after a panic. A panic in the
  render, image or syntax kernels reaches Python as `PanicException`.
- The accelerator is imported by the bare name `console_ui_core`; a file of
  that name earlier on `sys.path` is loaded instead.
- `TextInput(masked=True)` still gives its text to copy; only
  `PasswordInput` refuses. Macro recording records keys typed into masked
  fields.
- The prompt history file is written with the default mode.
- Bracketed paste is off by default.
- conmux has its own list (companion shell quoting for fish, unasked ssh to
  a host named by a remote server, 7z and rar extraction limits), with workarounds, in
  `apps/conmux/docs/security.md`, "Known open issues".
