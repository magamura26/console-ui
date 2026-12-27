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
