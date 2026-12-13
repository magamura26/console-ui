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

The candidates below are ranked by expected gain. The ranking comes from
reading the code (2026-12-13), not from profiling. Run the named benchmark
before starting one, and again after.

| # | Module | What moves to Rust | Why | Benchmark |
|---|---|---|---|---|
| 1 | `cellcodec.py` | Frame encode and decode | Every frame a remote client draws goes through it, in both directions. `rust/conui-core/src/wire.rs` already holds the codec; it has no Python binding yet | `tests/bench/bench_cellcodec.py` |
| 2 | `editbuf.py`, `bytesource.py` | Search, replace-all, the line index of large files | Byte loops and `re` over whole files. The Rust regex engine runs in linear time, so a search pattern typed by the user cannot stall the editor | `tests/bench/bench_editor.py`, `bench_viewer.py` |
| 3 | `widgets_diff.py` | The diff itself (Myers or patience) | `difflib.SequenceMatcher` is quadratic on large inputs; the module cuts the input at anchors to live with that | none yet |
| 4 | `markup.py`, `markdown.py`, `widgets_view.wrap_bounds` | Parse and wrap | Width and wrap loops per character on every reflow. The width tables are already in Rust | none yet |
| 5 | `syntax/highlight.py` | The per-line state cache around the tokenizer | The tokenizer is in Rust, the bookkeeping loop is not. Gain only on long jumps and reloads | `tests/bench/syntax_bench.py` |

Not worth porting:

- `vt_history.py` compression: `zlib` is C already.
- `imagefmt.py` container parsing: the heavy kernels are in Rust, headers are cheap.
- `keyboard.py`: inputs are a few bytes.
- `widgets_data.py` sort and filter: works on Python objects and callbacks;
  the crossing costs what the port saves.
- `app.py` and the widget modules: layout and event code, no hot kernel.

Security side effect of 1 and 2: parsers of untrusted bytes (frames from a
remote server, file content) move to bounds-checked code.

Rules for any port:

- The Python implementation stays and remains the reference.
- The two must agree exactly; add a differential test like
  `tests/test_core_vt_parity.py`.
- A change of the binding's shape raises `CORE_ABI` in
  `console_ui/_accel.py` and `rust/conui-core/src/lib.rs`.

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
