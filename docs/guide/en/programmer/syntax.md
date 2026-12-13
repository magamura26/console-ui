# Syntax highlighting

`console_ui.syntax` colours source code. A definition file (JSON, 23 shipped) describes a language; a line-oriented tokenizer turns text into `(start, end, role)` spans; a theme layer turns each role into a colour from the active palette. `TextArea`, `TextView` and the fenced code of `MarkdownView` use it, and so can any widget you write. The package is standard library only, runs on Python 3.9, and is not imported by `import console_ui`. Writing a definition is covered in [Writing a syntax file](syntax-files.md).

What it does:

- one state stack per line, carried across lines, so strings, comments and heredocs that span lines colour correctly;
- an incremental cache: an edit re-tokenizes from the changed line down only as far as the line states differ from the old ones;
- only visible lines are tokenized, plus the walk needed to reach their start state;
- colours come from the palette's existing roles, so all 21 bundled themes and every user theme work with no extra keys;
- an optional Rust tokenizer, used when the accelerator has it.

## Quick start

A highlighted editor:

```python
from console_ui import syntax
from console_ui.widgets_input import TextArea

ta = TextArea(2, 2, 70, 20, text=open("tool.py", encoding="utf-8").read(), line_numbers=True)
ta.highlighter = syntax.Highlighter("python")
```

`syntax.for_file(filename=None, first_line=None, name=None)` picks the language the way `get_language` does and returns a `Highlighter`, or `None` for text it does not know:

```python
ta.highlighter = syntax.for_file("tool.py")                 # by extension
ta.highlighter = syntax.for_file("run", "#!/bin/sh -e")     # by shebang
ta.highlighter = syntax.for_file(name="yaml")               # by name, alias or extension
```

Setting `highlighter = None` (the default) draws exactly as before. A `Highlighter` is stateful: use one per text, never share it between widgets.

A read-only view takes a language name directly:

```python
from console_ui.widgets_ext import TextView

TextView(2, 2, 70, 20, lines=src.split("\n"), highlighter="python", line_numbers=True)
```

`MarkdownView` colours fenced code with no setup:

````python
from console_ui.widgets_ext import MarkdownView

MarkdownView(2, 2, 70, 20, text="```python\nprint('hi')\n```\n")
````

Without a widget, `syntax.highlight(text, lang)` returns one span list per line:

```python
from console_ui import syntax

lang = syntax.get_language(name="python")
for line in syntax.highlight("def f(x):\n    return x\n", lang):
    print(line)
# [(0, 3, 'syn.keyword'), (4, 5, 'syn.function'), (5, 6, 'syn.punctuation'), ...]
```

The demo has a page for this: `python run_demo.py --page syntax` (language list, an editable `TextArea` with line numbers, fenced Markdown, a status line that names the engine in use).

## API

| Name | Meaning |
|---|---|
| `get_language(name=None, filename=None, first_line=None)` | The `Language` for a name or alias (an extension works too: `"py"`), then a file name, then a first line; `None` for plain text |
| `languages()` | Sorted names of every known language |
| `register_language(path_or_dict)` | Validate and register a definition; replaces a language of the same name. Returns the `Language` |
| `unregister_language(name)` | Remove a registered language. A shipped one loads again on next use |
| `highlight(text, lang)` | One span list per line of `text.split("\n")`; a trailing `"\r"` is dropped |
| `tokenize_line(lang, text, state=None)` | `(spans, end_state)` for one line; `end_state` is hashable and goes in as `state` for the next line |
| `Highlighter(lang, ...)` | The incremental hook object for widgets |
| `for_file(filename=None, first_line=None, name=None, **kw)` | `get_language`, then a `Highlighter`; `None` for plain text. `kw` goes to `Highlighter` |
| `LineSourceHighlighter(lang, get_line, line_count, ...)` | A `Highlighter` for sources that are not lists; see [Large sources](#large-sources) |
| `style_for(palette, role)` | `(fg, attrs)` of a role under a palette |
| `styled(text, spans, palette, fg, bg)` | Spans as `(text, fg, bg, at)` runs for `Screen.text_spans` |
| `TOKENS` | The fixed token vocabulary |

A span is `(start, end, role)`: `start` and `end` are indices into the line's `str` (end exclusive), `role` is `"syn." + token`, for example `"syn.keyword"`. Spans are sorted, do not overlap, and omit text with no token. Detection rules for `get_language` are in [Writing a syntax file](syntax-files.md#detection).

`from console_ui import syntax` loads the tokenizer and the registry only. `Highlighter`, `LineSourceHighlighter`, `for_file`, `style_for` and `styled` load on first use (they need the theme module).

## The hook protocol

A widget that shows code has a `highlighter` attribute, `None` by default. When it is set, the widget talks to it through four calls. `TextArea` and `TextView` implement the widget side; this is what to copy into your own widget.

| Call | Who | Meaning |
|---|---|---|
| `attach(get_line, line_count)` | widget, once, when `highlighter` is assigned | `get_line(i) -> str`; `line_count() -> int` is a **callable**. Optional: lets the highlighter read earlier lines to find a line's start state. Resets the cache |
| `spans(index, text)` | widget, per visible logical line, at draw time | `[(start, end, role), ...]` for line `index` whose text is `text`. The list is shared with the cache: do not change it |
| `invalidate(index)` | widget, after every change to line `index` | Later lines may change state. O(1); the work happens in the next `spans` call |
| `style(role)` | widget, at draw time | `(fg, attrs)`; see below |

Optional pieces the widgets use when present: `reset()` (a new text: forget everything; `TextArea.set_text` calls it) and the `palette` attribute.

Rules for `invalidate`:

- Call it after the buffer changed. When the edit inserted or deleted lines, `line_count()` now differs from the last call, and the highlighter moves its stored states with the lines. Pass the first touched line.
- An edit that touches several lines needs an `invalidate` for the first one and then one for each other changed line. `TextArea` compares the lines before and after instead and invalidates only the changed run.
- A line that changed without an `invalidate` is noticed when `spans` sees different text, but the lines after it are not re-walked. Do not rely on that.

Without `attach`, the highlighter assumes `spans` is called top-down, and uses the root state for a line whose predecessor it never saw.

### Colours

`highlighter.style(role)` returns `(fg, attrs)`. With no palette known it returns the palette-independent answer: `fg` is a palette role name (`"accent"`, `"textMuted"`), never a hex colour, so a cell that holds it is right on whatever theme is active. When `highlighter.palette` is set, it returns `syntax.style_for(palette, role)`, with contrast fix-ups and per-theme tuning (see [Themes](#themes)). `fg` may be `None`: use the widget's own text colour. `attrs` is an OR of the `console_ui.screen` attribute bits.

`TextArea.draw` sets `highlighter.palette = app.palette` before it draws, so colours follow a theme switch with no re-tokenizing: tokens are cached, colours are looked up per draw. A widget of your own does the same:

```python
from console_ui import syntax

class CodeLines(Widget):
    def draw(self, scr, t, app, focused):
        pal = app.palette
        for r in range(self.h):
            i = self.top + r
            if i >= len(self.lines):
                break
            text = self.lines[i]
            runs = syntax.styled(text, self.highlighter.spans(i, text), pal, "inputFg", "winBg2")
            scr.text_spans(self.x, self.y + r, runs, clip=self.w)
```

`styled` returns runs that cover `text` exactly. Gaps and tokens with no colour of their own get `fg` and `bg`; neighbouring runs with the same style are merged. Cut the runs with `markup.cut(runs, a, b)` for wrapped rows or sideways scrolling.

Never write a `syn.*` string into a `Screen`. Cells hold palette role names or `#rrggbb`; the renderer resolves an unknown role to black. Always go through `style`, `style_for` or `styled` first.

## Widgets

### TextArea

`TextArea(..., line_numbers=False)` and the `highlighter` property.

- Assigning `highlighter` attaches it to the widget's lines. Every mutation path tells it what changed: typing, Enter, Backspace and Delete joins and splits, selection delete, paste, undo and redo, `set_text`, and assigning `lines` directly (checked at the next draw).
- The selection and the caret draw over the token colours.
- `line_numbers=True` draws a `console_ui.gutter.LineGutter` left of the text: right-aligned numbers, wrapped continuation rows blank, the caret's line bold. The gutter is left out while the widget is too narrow for it and some text.
- No highlighter: the frames are the ones the widget always drew.

### TextView

`TextView(..., highlighter=None, line_numbers=False)`.

- `highlighter` is a `Highlighter` or a language name. It applies to `markup="none"` (plain text); the `"tags"` and `"ansi"` modes ignore it.
- Assigning `lines` tells the highlighter which lines changed. `highlight` matches and marked regions draw over the token colours.
- `line_numbers=True` shows the number of each logical line on its first row; the text is that much narrower.

### MarkdownView

A fenced code block whose info string starts with a language name, alias or extension (` ```python `, ` ```py `, ` ```sh `) is coloured token by token over the code background. `MarkdownView(..., code_highlight=True)` is the switch; `False` leaves every row as before. Unknown info strings, fences without one, and indented code stay plain. A block longer than 5 000 lines is not coloured. A theme switch lays the text out again; tokens are cached by `(language, code)`, so nothing is tokenized twice. `console_ui.markdown.render(text, width, syntax=False, palette=None)` has the same switch for code that renders Markdown on its own.

### Line-number gutter

`console_ui.gutter.LineGutter(first=1, markers=None, min_digits=3)` draws the number column of any widget:

```python
from console_ui.gutter import LineGutter

gutter = LineGutter(markers={3: "+", 7: "~"})
w = gutter.width(len(lines))                 # digits + 1 separator (+ 1 marker column)
gutter.draw(scr, x, y, rows, current=caret_line, width=w)   # rows: line index or None per screen row
text_x = x + w
```

`rows` has one entry per screen row: a logical line index, or `None` for a wrapped continuation row or an empty row. Numbers are `textMuted` on `winBg2`, the current line `text` and bold. `markers` is a dict or a callable `line_index -> char`; giving either reserves a marker column. `+` is drawn in `success`, `-` in `danger`, `~` in `warning`, any other character in `hotkey`. `first=0` numbers from zero.

### EditorView and FileViewer

`EditorView(..., syntax="auto")` takes `"auto"` (language from the file name and a first line such as a shebang), any language name, alias or extension, or `None` for no colouring; `set_syntax(name)` changes it later. `FileViewer(..., syntax=None)` is off unless asked and never colours in hex mode. Both address lines by byte offset, so they attach a `Highlighter` through a private line map that learns line starts as it scans; every buffer edit (insert, delete, undo, redo, replace-all) calls `invalidate` with the line-count change. A far jump into an unscanned part colours from up to 200 lines above in the root state (`approximate`) and turns exact in idle slices. On a 100 000-line file a re-tokenized 37-line screen takes 0.56 ms in Python and 0.15 ms with the Rust tokenizer (conmux's earlier colourer: 0.70 / 0.90 ms).

## Themes

`style_for(palette, role)` builds a table per palette in three layers, strongest first:

1. a user theme's `"syntax"` object;
2. `console_ui/syntax/tuning.json`, overrides for bundled themes the derived colours serve badly (mono, amber, green, turbovision and others);
3. the derived default, built from roles the palette already has.

A dotted token with no entry at a layer takes its parent's (`string.escape` takes `string`). The default mapping is in [Writing a syntax file](syntax-files.md#token-vocabulary): `keyword` is `accent`, `string` is `success`, `number` is `warning`, `comment` is `textMuted` in italics, and so on. When a derived colour has less than 3.0 contrast against `winBg2` or `inputBg` (2.2 for comments), it is blended toward the text colour, or the next candidate role is used. Roles with no colour of their own (`operator`, `punctuation`, `variable`) draw in the widget's text colour. `docs/syntax-bench/contrast.md` lists the ratio of every token on every bundled theme.

The palette-keys rule stays as it was: no `syn.*` key is added to any palette, and `load_theme` still pins 35 roles. Syntax colours live outside them.

### User theme syntax colours

A theme file (see [Themes and localization](themes-i18n.md)) may carry one extra key, `"syntax"`: a map from token to a palette role name or a `#rrggbb` colour.

```json
{
  "name": "Night",
  "desktopBg": "#0b0e14",
  "...": "the other 34 roles as usual",
  "syntax": {
    "comment": "#5c6773",
    "keyword": "#ff8f40",
    "keyword.control": "#ff8f40",
    "string": "success",
    "number": "#d2a6ff"
  }
}
```

`load_theme` checks the object and keeps it out of the 35 palette keys: an unknown token, an unknown role or a malformed colour raises `ValueError` naming the file and the token. The loaded palette still equals the plain dict; the overrides sit in its `.syntax` attribute. Only colours are overridable here; attributes (bold, italic, underline) come from the derived table.

`style_for` caches one table per palette object and rebuilds it when one of the roles it was derived from changes, so editing `palette["accent"]` at run time is picked up.

## Large sources

A text that is not a Python list (a memory-mapped file, a piece table, a line index over a file) uses `LineSourceHighlighter`:

```python
from console_ui import syntax

hl = syntax.LineSourceHighlighter("python", source.get_line, source.line_count, app=app)

rows = hl.visible(top, height)         # one span list per visible line
runs = syntax.styled(text, rows[0], app.palette, "inputFg", "winBg2")
```

`get_line(i) -> str` and `line_count() -> int`. `visible(first, n)` reads exactly the `n` visible lines when their start states are known, and never reads the whole source. It keeps one end-state id per line walked (4 bytes a line) and the spans of at most `window` lines (default 4 000) around the last request.

- **Read-only sources** never call `invalidate`. For a growing file, pass `follow=True` (`visible` then notices a larger `line_count`) or call `appended()` when the index grows. A smaller `line_count` resets the cache.
- **Editors** call `invalidate(i)` after every edit of line `i`, after the buffer changed. They never call `appended()`.
- **Wrapped rows**: highlight the logical line, then cut the spans per row.

### Jumps: approximate, then exact

Reaching the first screen of line 90 000 needs the state at the end of line 89 999, and the only exact way is to tokenize everything before it. A walk longer than the scan budget (`budget_lines=20000` lines or `budget_ms=5.0` ms) is not done at once. The line is highlighted from the nearest earlier line matching the language's optional `"resync"` pattern (searched back `resync_scan=2000` lines), or from the root state, and `highlighter.approximate` becomes `True`. A short stretch may be coloured wrongly (for example text inside a multi-line string taken for code); everything is exact again once the walk arrives.

The exact walk continues after the screen is drawn:

- **With `app=app`**: in idle slices of `budget_ms` through `app.call_later`. When the exact states arrive, `on_refined()` is called (default `app.invalidate()`) and the approximate lines re-highlight.
- **Without an app**: one slice at the start of each later `visible` call (at most one per `3 * budget_ms`), or call `hl.refine(ms=None)` yourself. It returns `True` when nothing is approximate any more.

Pass `app` for any source where a jump is possible. `Highlighter` takes the same arguments (`app`, `on_refined`, `window`, `budget_lines`, `budget_ms`, `resync_scan`); a `TextArea` over a large list can pass `app=` to `Highlighter` the same way.

## The Rust tokenizer

The accelerator (`console_ui_core`, see the README) may contain a tokenizer, `syntax_tokenize`. It is optional and detected by name: wheels with and without it load, and `CORE_ABI` is unchanged. When it is present the engine tokenizes lines through it and returns the same spans and end states as the Python tokenizer; the Python code stays the reference.

- `CONUI_SYNTAX_RUST=0` (read once, at import) keeps the Python tokenizer even when the kernel is there.
- Compatibility is decided per program (one per state, per param value, per embed guard). A pattern the kernel cannot take exactly (lookbehind, a lookahead that is not at the end of a rule, conditionals, the `x`, `a`, `L`, `u` flags) sends the lines that reach that state to Python. So do lines with a newline or a lone surrogate, and some non-ASCII lines under case-insensitive or `\b` patterns, where Python's and Rust's Unicode rules differ. A definition never gets different colours from the fallback; only the speed changes.
- `python tools/syntax_check.py --rust` reports, per language, which programs run in Rust and why the others do not. `--strict` exits 1 when any program is Python-only.
- A differential fuzz in the test suite compares both tokenizers on every shipped language, over its sample and thousands of random mutations: zero differences.

To check which engine a process uses: `from console_ui.syntax import _rust; _rust.available(), _rust.enabled()` (the module is not public API; the demo page's status line uses it).

## Performance

Tokenizer throughput, lines per second per line of the sample, Windows 11, Python 3.12, Python tokenizer and Rust tokenizer (the F2 table):

| Language | Python | Rust |
|---|---:|---:|
| python | 54 283 | 298 603 |
| json | 131 975 | 458 096 |
| c | 68 434 | 373 023 |
| javascript | 54 472 | 394 332 |
| markdown | 74 713 | 569 667 |
| bash | 53 056 | 390 333 |
| sql | 116 053 | 516 407 |

Tokenizing the 60-line batches a screen needs is 4.4 to 16 times faster in Rust than in Python.

`Highlighter`, measured on the same box:

| Case | Time |
|---|---:|
| Warm 60-line screen, spans cached | 0.02 ms |
| Warm 60-line screen, start states known, spans not cached | 0.4 to 0.9 ms |
| 100 000-line source, jump to the end, first screen (approximate) | 0.6 to 0.9 ms |
| Same, exact states through `refine`, in idle slices | about 0.7 to 1.3 s in total |
| Memory, 100 000 lines walked, default window | about 0.42 MB |

Measured 2026-12-11, Python -> Rust tokenizer:

| Metric | Windows 3.12 | WSL 3.9.21 |
|---|---|---|
| Cold 60x80 screen (programs compiled) | 0.513 -> 0.210 ms | 0.692 -> 0.248 ms |
| Keystroke, state unchanged | 0.024 -> 0.016 ms | 0.034 -> 0.022 ms |
| Opening a multi-line string, 60 lines | 0.200 -> 0.120 ms | 0.337 -> 0.171 ms |
| 100 000-line file, warm screen | 0.587 -> 0.186 ms | 0.657 -> 0.240 ms |
| 100 000-line file, jump to end (approximate) | 0.705 -> 0.220 ms | 0.843 -> 0.270 ms |
| 100 000-line file, jump to end (exact) | 811.6 -> 123.9 ms | 889.6 -> 105.6 ms |
| Python source, lines/s | 122 084 -> 554 386 | 97 328 -> 382 317 |
| Memory per cached line | 296 B | 296 B |
| Highlighted TextArea frame, 200x60, extra cost | +0.48 / +0.32 ms | +0.70 / +0.42 ms |

The Rust tokenizer is on by default whenever the loaded core has it: it is faster for all 23 languages (1.6x to 7.8x per line, 3.6x to 14.6x in 60-line calls). The first use of a language in a process costs a few milliseconds of regex compilation either way.

`tests/bench/syntax_bench.py` measures these numbers, including the frame-cost baselines for `TextArea`, `TextView` and `MarkdownView` at 200x60; its results go to `bench-results/syntax/`.

Costs to keep in mind:

- A frame with a highlighter costs the spans lookup per visible line plus `styled`/`text_spans` per row. A warm screen adds well under a millisecond.
- Only visible lines are tokenized. A line longer than 20 000 characters is tokenized up to that length; the rest gets the state's default token.
- The state stack holds at most 32 frames; a deeper push is ignored.
- Pathological patterns (nested quantifiers over overlapping classes) can make one line slow: that is the regex engine, not the highlighter. See [Writing a syntax file](syntax-files.md#limits).

## Next

- [Writing a syntax file](syntax-files.md): the definition format, vocabulary, testing and installing.
- [Styled text, Markdown, images and charts](rich-content.md): `text_spans`, `markup.cut` and `MarkdownView`.
- [Themes and localization](themes-i18n.md): theme files and the 35 roles.
- [Terminals inside an app](terminal.md): another module that loads no UI code until used.
