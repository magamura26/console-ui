# console-ui-core

The optional Rust accelerator of `console-ui`: the lean renderer, colour and
SGR building, the drawing primitives, the dirty-cell settle, character widths,
the PNG, GIF and JPEG decoders, image scaling, the cells of the `Image`
widget, the sixel encoder, the terminal-emulator kernels
used by conmux and the syntax tokenizer. Output is the same byte for byte as
the pure-Python code; `console-ui` uses it when it is installed and matches
`CORE_ABI`, and works without it.

- `conui-core/`: the kernels in plain Rust (no Python dependency; `cargo test`).
- `conui-py/`: the PyO3 module `console_ui_core` and its `pyproject.toml`
  (built with maturin).

Build and install into the running Python:

```sh
python3 -m pip install maturin
tools/build-core.sh            # from the repository root; Windows: tools\build-core.ps1
```

`CONUI_CORE=py` forces pure Python, `CONUI_CORE=rust` requires the extension.

License: LGPL-3.0-or-later (see `conui-py/COPYING.LESSER`).

# console-ui-svg

SVG pictures for `console_ui.imagefmt`, as a module of its own because of the
crates it brings, resvg and what that needs. `console-ui` uses it when it
is installed and matches `SVG_ABI`, and works without it. It is loaded in a
helper process only (`console_ui/_svg.py`), never in the app.

- `conui-svg/`: bytes of a file in, pixels out, in plain Rust (`cargo test`).
  It checks a file before the crate sees it, bounds the work of drawing, and
  closes every way out of the file.
- `conui-svg-py/`: the PyO3 module `console_ui_svg` and its `pyproject.toml`.

`tools/build-svg.sh` (Windows: `tools\build-svg.ps1`) builds and installs it.

License: LGPL-3.0-or-later (see `conui-svg-py/COPYING.LESSER`).

# What the modules are made of

The Python library has no third-party dependency. The compiled modules need
nothing installed beside them, because the crates they are built from are
compiled in: each is self-contained, and made from several sources.

- `console-ui-core`: `regex-automata` for search and `pyo3` for the binding,
  with what they pull in. Crates of others in the binary:
  <!-- crates:count:console-ui-core -->8 on Linux, 8 on Windows<!-- /crates -->.
- `console-ui-svg`: `resvg` for the pictures and `pyo3`, with what they pull in:
  <!-- crates:count:console-ui-svg -->58 on Linux, 58 on Windows<!-- /crates -->.
- ConNAV's engine: the hash, archive, secret-store, FTP and TLS crates of
  `connav-core/Cargo.toml`, `regex-automata`, `pyo3`, with what they pull in:
  <!-- crates:count:connav -->52 on Linux, 54 on Windows<!-- /crates -->. The
  [list is in the ConNAV README](../apps/connav/README.md#what-the-engine-is-made-of).

`ring`, through `rustls` in ConNAV's engine, is the one part with C and
assembly.

The build needs Rust from rustup. On Windows: the MSVC toolchain and the
Visual Studio Build Tools (linker, and the C compiler for `ring`). On Linux:
`cc`, for example `gcc`, as linker and as the compiler for `ring`; the release
wheels are built with `zig` instead (`tools/build-wheels-linux.sh`).

## Licence texts

`tools/rust_licenses.py` lists the crates of each module from
`cargo metadata` and `cargo tree` (both `--locked --offline`), stops on a
licence that is not on its list, and puts the texts into the wheels, which the
build scripts call it for. `--check` tests licences and the numbers and tables
in the READMEs; `--write` writes these anew. A new module is one line in its
`MODULES` and one call in its build script.

## Crates of console-ui-core

<!-- crates:table:console-ui-core -->
| crate | version | licence | in the binary |
|---|---|---|---|
| `aho-corasick` | 1.1.5 | Unlicense OR MIT | yes |
| `heck` | 0.5.0 | MIT OR Apache-2.0 | no, build only |
| `libc` | 0.2.191 | MIT OR Apache-2.0 | yes |
| `memchr` | 2.8.4 | Unlicense OR MIT | yes |
| `once_cell` | 1.21.4 | MIT OR Apache-2.0 | yes |
| `proc-macro2` | 1.0.107 | MIT OR Apache-2.0 | no, build only |
| `pyo3` | 0.30.1 | MIT OR Apache-2.0 | yes |
| `pyo3-build-config` | 0.30.1 | MIT OR Apache-2.0 | no, build only |
| `pyo3-ffi` | 0.30.1 | MIT OR Apache-2.0 | yes |
| `pyo3-macros` | 0.30.1 | MIT OR Apache-2.0 | no, build only |
| `pyo3-macros-backend` | 0.30.1 | MIT OR Apache-2.0 | no, build only |
| `quote` | 1.0.47 | MIT OR Apache-2.0 | no, build only |
| `regex-automata` | 0.4.19 | MIT OR Apache-2.0 | yes |
| `regex-syntax` | 0.8.12 | MIT OR Apache-2.0 | yes |
| `syn` | 3.0.10 | MIT OR Apache-2.0 | no, build only |
| `target-lexicon` | 0.13.6 | Apache-2.0 WITH LLVM-exception | no, build only |
| `unicode-ident` | 1.0.27 | (MIT OR Apache-2.0) AND Unicode-3.0 | no, build only |
<!-- /crates -->

## Crates of console-ui-svg

<!-- crates:table:console-ui-svg -->
| crate | version | licence | in the binary |
|---|---|---|---|
| `adler2` | 2.0.1 | 0BSD OR MIT OR Apache-2.0 | yes |
| `arrayref` | 0.3.9 | BSD-2-Clause | yes |
| `arrayvec` | 0.7.9 | MIT OR Apache-2.0 | yes |
| `base64` | 0.23.1 | MIT OR Apache-2.0 | yes |
| `bitflags` | 2.13.4 | MIT OR Apache-2.0 | yes |
| `bytemuck` | 1.25.2 | Zlib OR Apache-2.0 OR MIT | yes |
| `bytemuck_derive` | 1.12.1 | Zlib OR Apache-2.0 OR MIT | no, build only |
| `cfg-if` | 1.0.5 | MIT OR Apache-2.0 | yes |
| `crc32fast` | 1.5.6 | MIT OR Apache-2.0 | yes |
| `data-url` | 0.3.2 | MIT OR Apache-2.0 | yes |
| `fdeflate` | 0.3.7 | MIT OR Apache-2.0 | yes |
| `fearless_simd` | 1.4.0 | Apache-2.0 OR MIT | yes |
| `filtra` | 0.1.1 | Apache-2.0 OR MIT | yes |
| `filtra_core` | 0.1.1 | Apache-2.0 OR MIT | yes |
| `filtra_kernels` | 0.1.1 | Apache-2.0 OR MIT | yes |
| `filtra_types` | 0.1.1 | Apache-2.0 OR MIT | yes |
| `flate2` | 1.2.0 | MIT OR Apache-2.0 | yes |
| `float-cmp` | 0.9.0 | MIT | yes |
| `foldhash` | 0.2.0 | Zlib | yes |
| `font-types` | 0.12.7 | MIT OR Apache-2.0 | yes |
| `fontdb` | 0.24.0 | MIT | yes |
| `harfrust` | 0.16.2 | MIT | yes |
| `heck` | 0.5.0 | MIT OR Apache-2.0 | no, build only |
| `imagesize` | 0.15.0 | MIT | yes |
| `kurbo` | 0.13.2 | Apache-2.0 OR MIT | yes |
| `libc` | 0.2.191 | MIT OR Apache-2.0 | yes |
| `log` | 0.4.35 | MIT OR Apache-2.0 | yes |
| `memchr` | 2.8.4 | Unlicense OR MIT | yes |
| `memmap2` | 0.9.12 | MIT OR Apache-2.0 | yes |
| `miniz_oxide` | 0.8.9 | MIT OR Zlib OR Apache-2.0 | yes |
| `miniz_oxide` | 0.9.1 | MIT OR Zlib OR Apache-2.0 | yes |
| `once_cell` | 1.21.4 | MIT OR Apache-2.0 | yes |
| `pico-args` | 0.5.0 | MIT | yes |
| `png` | 0.18.1 | MIT OR Apache-2.0 | yes |
| `polycool` | 0.4.0 | MIT OR Apache-2.0 | yes |
| `proc-macro2` | 1.0.107 | MIT OR Apache-2.0 | no, build only |
| `pyo3` | 0.30.1 | MIT OR Apache-2.0 | yes |
| `pyo3-build-config` | 0.30.1 | MIT OR Apache-2.0 | no, build only |
| `pyo3-ffi` | 0.30.1 | MIT OR Apache-2.0 | yes |
| `pyo3-macros` | 0.30.1 | MIT OR Apache-2.0 | no, build only |
| `pyo3-macros-backend` | 0.30.1 | MIT OR Apache-2.0 | no, build only |
| `quote` | 1.0.47 | MIT OR Apache-2.0 | no, build only |
| `read-fonts` | 0.47.0 | MIT OR Apache-2.0 | yes |
| `resvg` | 0.51.0 | Apache-2.0 OR MIT | yes |
| `rgb` | 0.8.53 | MIT | yes |
| `roxmltree` | 0.21.3 | MIT OR Apache-2.0 | yes |
| `simd-adler32` | 0.3.10 | MIT | yes |
| `simplecss` | 0.2.2 | Apache-2.0 OR MIT | yes |
| `siphasher` | 1.0.6 | MIT OR Apache-2.0 | yes |
| `skrifa` | 0.50.0 | MIT OR Apache-2.0 | yes |
| `slotmap` | 1.1.1 | Zlib | yes |
| `smallvec` | 1.16.7 | MIT OR Apache-2.0 | yes |
| `stable_deref_trait` | 1.2.1 | MIT OR Apache-2.0 | yes |
| `strict-num` | 0.1.1 | MIT | yes |
| `svgtypes` | 0.16.2 | Apache-2.0 OR MIT | yes |
| `syn` | 3.0.10 | MIT OR Apache-2.0 | no, build only |
| `synstructure` | 0.14.0 | MIT | no, build only |
| `target-lexicon` | 0.13.6 | Apache-2.0 WITH LLVM-exception | no, build only |
| `tiny-skia` | 0.12.0 | BSD-3-Clause | yes |
| `tiny-skia-path` | 0.12.0 | BSD-3-Clause | yes |
| `tinyvec` | 1.13.3 | Zlib OR Apache-2.0 OR MIT | yes |
| `unicode-bidi` | 0.3.18 | MIT OR Apache-2.0 | yes |
| `unicode-ident` | 1.0.27 | (MIT OR Apache-2.0) AND Unicode-3.0 | no, build only |
| `unicode-script` | 0.5.9 | MIT OR Apache-2.0 | yes |
| `unicode-vo` | 0.1.0 | MIT OR Apache-2.0 | yes |
| `usvg` | 0.51.0 | Apache-2.0 OR MIT | yes |
| `version_check` | 0.9.5 | MIT OR Apache-2.0 | no, build only |
| `xmlwriter` | 0.1.0 | MIT | yes |
| `yoke` | 0.8.4 | Unicode-3.0 | yes |
| `yoke-derive` | 0.8.4 | Unicode-3.0 | no, build only |
| `zerofrom` | 0.1.8 | Unicode-3.0 | yes |
| `zerofrom-derive` | 0.1.8 | Unicode-3.0 | no, build only |
<!-- /crates -->

# The ConNAV engine

Three further crates of this workspace are the file engine of
[ConNAV](../apps/connav/README.md), not part of `console-ui-core`:

- `connav-core/`: the engine in plain Rust (listing, jobs, archives, find,
  compare); `cargo test`.
- `connav-py/`: the PyO3 module `connav._core`, built with maturin from
  `apps/connav`.
- `connav-askpass/`: the program `ssh` starts for its questions (standard
  library only); it hands each question to the ConNAV that started that
  `ssh`. Its tests run the engine against a stand-in for `ssh`.

`tools/build-connav.sh` (Windows: `tools\build-connav.ps1`) builds it.
ConNAV does not run without it. The list of crates it pulls in, with their
licences, is in the ConNAV README.
