# console-ui-core

The optional compiled accelerator for
[console-ui](https://pypi.org/project/console-ui/), a text-mode UI framework
for the terminal. It is written in Rust with PyO3.

console-ui works without this package. When it is installed, console-ui
loads it and runs its hot paths in compiled code. The output is the same
byte for byte; only the speed changes.

It needs nothing installed beside it: the crates it is built from
(`regex-automata`, `pyo3` and what they pull in) are compiled in. Their licence
texts are in the wheel, in `.dist-info/licenses/THIRD-PARTY.txt`.

## Install

```sh
python3 -m pip install "console-ui[fast]"
```

or next to an installed console-ui:

```sh
python3 -m pip install console-ui-core
```

There is nothing to import or configure. To see which backend runs:

```python
import console_ui
print(console_ui.core_backend())    # "rust" or "py"
```

The environment variable `CONUI_CORE` forces one: `py`, `rust` or `auto`
(the default).

## What it accelerates

- the renderer: colour and SGR building, `text`, `fill`, `cells`, the
  dirty-cell settle, character widths
- the terminal emulator and its history
- the syntax tokenizer
- the PNG, GIF and JPEG decoders and image scaling
- pictures on the screen: the cells of the `Image` widget and the sixel
  encoder

## Wheels

| platform | Python |
|---|---|
| Linux x86_64, glibc 2.28 or newer | CPython 3.9 to 3.14 |
| Windows x64 | CPython 3.9 to 3.14 |

On another platform pip builds from the source file; that needs a Rust
toolchain.

## Versions

A release of console-ui-core carries the number of the console-ui release it
belongs to. console-ui checks a marker (`CORE_ABI`) at import; when the two
do not match, it runs in pure Python and does not fail.

## Licence

LGPL-3.0-or-later.
