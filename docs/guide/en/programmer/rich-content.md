# Styled text, Markdown, images and charts

This page covers the content widgets that go beyond plain text: inline colour tags and ANSI colours (`console_ui.markup`), `TextView` regions, `MarkdownView`, the `Image` widget with its decoders (`console_ui.imagefmt`), and `LineChart`. Constructors for all of them are in the [Widgets](widgets.md) catalogue.

## Spans

`console_ui.markup` turns text into *spans*. A span is a tuple `(text, fg, bg, at)`:

- `fg` and `bg` are a theme role name, a `#rgb` or `#rrggbb` literal, or `None` for the colour the caller draws with.
- `at` is a set of `console_ui.screen` attribute bits (`BOLD`, `DIM`, `ITALIC`, `UNDERLINE`, `REVERSE`, `STRIKE`).

`Screen.text_spans(x, y, spans, fg=None, bg=None, at=0, clip=None)` draws a list of spans left to right. A `None` colour in a span falls back to the `fg` or `bg` argument, and the span's attributes are added to `at`. `clip` limits the total width in display columns. The call returns the columns drawn.

The module imports no widget and no screen state, so a widget of your own can build spans and draw them with `text_spans`.

## Inline tags

`markup.parse(text)` reads inline tags and returns spans.

```python
from console_ui.widgets import Label

Label(2, 2, "[accent]Name[-]: [danger::b]missing[-]", markup=True)
```

| Tag | Effect |
|---|---|
| `[fg]` | Sets the foreground for the text that follows |
| `[fg:bg]` | Sets foreground and background |
| `[fg:bg:flags]` | Sets foreground, background and attributes |
| `[-]` | Resets everything to the default |
| `[[` | A literal `[` |

The rules:

- A field is a theme role (`accent`, `danger`, `winBg2` and the other names in `themes.ROLE_KEYS`) or a hex colour, `#rgb` or `#rrggbb`.
- An empty field keeps what is set. `-` in a field puts that field back to the default.
- Flags are letters: `b` bold, `d` dim, `i` italic, `u` underline, `r` reverse, `s` strike.
- Anything in brackets that is not a valid tag stays text: `[OK]` and `list[0]` print as written.
- A bracketed role name is a tag. Write `[[title]` to print the word `[title]`.

Pass text you do not control through `markup.escape(text)`. It doubles every `[`, so the text cannot open a tag.

`Label(markup=True)` reads tags in its caption. `markup` on a `Label` is a boolean.

### Helpers

| Function | Returns |
|---|---|
| `parse(text)` | Spans from tagged text |
| `parse_regions(text)` | `(spans, regions)`, each region as `(id, start, end)` character offsets into the plain text |
| `from_ansi(text)` | Spans from text with ANSI colour sequences |
| `plain(spans)` | The text with the styling dropped |
| `strip(text)` | Tagged text with the tags removed and `[[` turned back into `[` |
| `escape(text)` | Text with every `[` doubled |
| `width(spans)` | Display columns the spans occupy |
| `cut(spans, start, end)` | The spans between two character offsets, end exclusive, styles kept |
| `wrap(spans, width)` | A list of span lists, broken where the plain-text wrapper breaks the same text |
| `wrap_offsets(spans, width)` | The `(start, end)` offsets of each wrapped row |
| `cut_regions(regions, start, end)` | The regions that reach into a stretch of characters, clipped and counted from `start` |

## ANSI colours

`markup.from_ansi(text)` reads SGR sequences:

- foreground and background in 16, 256 and 24-bit colour, including the colon form `38:2::r:g:b`;
- bold, dim, italic, underline, reverse and strike, and their resets.

Every other escape sequence and every control character is dropped. Command output shown this way cannot move the cursor, set the window title or otherwise drive the terminal. Tabs expand to spaces up to the next multiple of eight.

## TextView markup

`TextView(..., markup=...)` says how the lines are read:

| Value | Lines are read as |
|---|---|
| `"none"` (default) | Plain text |
| `"tags"` or `True` | Inline tags, as `markup.parse` reads them |
| `"ansi"` | ANSI colour sequences, as `markup.from_ansi` reads them |

`view.set_ansi(text)` sets `markup` to `"ansi"` and shows the text split into lines. Use it for the output of a command:

```python
import subprocess
from console_ui.widgets_ext import TextView

view = TextView(2, 4, 60, 12, markup="tags", lines=["[success]ok[-]  built in 3 s"])
view.set_ansi(subprocess.run(cmd, capture_output=True, text=True).stdout)
```

Wrapping, sideways scrolling, `highlight` and the `n` / `N` search all work on the visible text, not on the tags or escape sequences.

## Regions

With `markup="tags"`, `[@id]` starts a named stretch of text and `[@]` ends it.

```python
view = TextView(2, 4, 60, 12, markup="tags", lines=[
    "Failed: [@job-17][danger]job 17[-][@], [@job-22][danger]job 22[-][@]"])
view.on_region = lambda rid, app: open_job(rid)     # Enter, or a click on one
view.mark("job-17")                                 # drawn selected
view.scroll_to_region("job-22")
```

- The id is anything without brackets.
- A region ends at `[@]`, at the next `[@id]`, or at the end of the text. A region with no text is dropped.
- A region does not change how its text looks. Style it with colour tags.
- A region on several lines, or the same id used twice, is one region.
- A literal `[@` in tagged text is written `[[@`.

| Member | Meaning |
|---|---|
| `region_ids()` | The ids in reading order, each once |
| `mark(*ids)` | Draw the named regions selected. With no ids, none |
| `marked` | The list of marked ids |
| `scroll_to_region(id)` | Scroll as little as needed to show the region's first row. False when there is no such region |
| `region_at(lx, ly)` | The id at a widget-local position, or None |
| `on_region` | `on_region(id, app)`, called on Enter when a region is marked, and on a click on a region |

`]` marks the next region and `[` the previous one, and the view scrolls to it.

## MarkdownView

```python
from console_ui.widgets_ext import MarkdownView

view = MarkdownView(2, 2, 70, 24, text=open("README.md", encoding="utf-8").read(),
                    title="README", on_link=lambda url, app: app.flash(url))
```

`MarkdownView` is a `TextView`. It scrolls, searches (`highlight`, `n` / `N`) and draws frames like one. Its rows come from `console_ui.markdown.render(text, width)`, and it lays the text out again when its width changes. `set_text(text)` replaces the text and scrolls to the top.

A fenced code block whose info string names a known language (` ```python `) is coloured token by token in the theme's colours; `code_highlight=False` turns that off. [Syntax highlighting](syntax.md) describes the engine, and `TextView(highlighter=..., line_numbers=True)` uses it for plain text.

### What is read

- Headings, `#` to `######`, and headings underlined with `===` or `---`.
- Paragraphs, with a forced line break at two trailing blanks, a trailing backslash or `<br>`.
- Emphasis, strong, both together, strike (`~~a~~`), code spans, backslash escapes and entities such as `&amp;`.
- Inline links, reference links with `[ref]: address` lines, `<address>`, and bare `http://` and `https://` addresses.
- Images, shown as their text and linked to the file.
- Fenced code (three or more backticks or tildes) and code indented by four blanks. Code is shown as written, never read for markup, and long lines are broken.
- Block quotes, bullet lists, numbered lists and task items (`- [ ]`, `- [x]`), nested in each other.
- Rules (`---`, `***`, `___`).
- Tables with a `|---|:-:|--:|` line under the header. A table wider than the view wraps the text in its cells.

Not read: HTML, which is shown as text (`<br>` breaks the line and comments are hidden), footnotes, definition lists and lazy block-quote lines.

### Links and headings

Every link is a region. `]` and `[` mark the next and previous link. Enter or a click follows it:

- A link to a heading in the same text, such as `[up](#the-heading)`, scrolls to the heading. Anchors are made the way GitHub makes them.
- Every other link calls `on_link(url, app)`. The view opens nothing itself.

| Member | Meaning |
|---|---|
| `links` | Every link address, in reading order. A region's id is the link's index in this list, as a string |
| `marked_link()` | The address of the marked link, or None |
| `headings` | `(level, text, row)` for every heading outside quotes and lists |
| `scroll_to_heading(ref)` | Puts a heading on the top row. `ref` is an index into `headings`, the heading text or its anchor (`"#the-heading"`). False when there is no such heading |
| `row_of_line(line)` | The row that shows line `line` (0-based) of the Markdown source at the current width. Exact where a block starts and inside code; an estimate inside a wrapped paragraph. Use it to keep a preview beside an editor |

### Untrusted text

The renderer holds three properties for any input:

- Control characters never reach a row or a link address, not from the text and not through an entity such as `&#27;`.
- Nesting is cut off. Past `markdown.MAX_NEST` (16) quotes and lists the text is shown as a paragraph. Past `markdown.MAX_INLINE` (12) emphasis and links it is shown as written. A table with more than `markdown.MAX_COLUMNS` (64) columns is not read as a table.
- The time taken grows linearly with the length of the text.

### The renderer on its own

`markdown.render(text, width)` returns a `Document` with no widget involved. No row is wider than `width`.

| Attribute | Content |
|---|---|
| `rows` | One span list per row |
| `regions` | For every row, its link pieces as `(id, start, end)` |
| `links` | The address of every link, in reading order |
| `headings` | `(level, text, row)` for every heading outside quotes and lists |

`markdown.slug(text)` gives the anchor name of a heading.

## Image

```python
from console_ui.widgets_image import Image

app.add(Image(2, 2, 40, 12, source="demo/assets/pngtest01.png", fit="contain"))
```

`source` is a path, the bytes of a picture file, or an `imagefmt.Bitmap`. `set_source(source)` swaps it later and returns True when the picture loaded. A source that cannot be read does not raise: `image.error` holds the reason, and the widget shows it as text in place of the picture.

The format is recognised by the file's signature, not by its name.

### Fit and alignment

| `fit` | Effect |
|---|---|
| `"contain"` (default) | As large as fits, aspect kept, the rest of the rect in the `bg` role |
| `"cover"` | Fills the rect, aspect kept, the overhang cropped |
| `"stretch"` | Fills the rect, aspect ignored |
| `"none"` | One picture pixel per screen pixel, cropped or padded |

`align` is `"center"`, `"start"` or `"end"`. It places a picture smaller than the rect, and picks the part kept when one is cropped, on both axes. Transparent pixels show the `bg` role. Partly transparent pixels are blended over the `bg` colour of the current theme.

`Image.stretch` is `"both"`, so `Flex` and `Grid` resize it. Each frame is scaled once per size, `fit`, `align` and `mode`, so a steady picture costs no scaling.

### Mode

`mode` decides how many pixels one cell shows:

| `mode` | Pixels per cell | Drawing |
|---|---|---|
| `"half"` (default) | 1 x 2 | `▀` with the top pixel as foreground and the bottom one as background. Exact colours |
| `"quad"` | 2 x 2 | A quadrant block. A cell still has two colours: the four pixels are split into two groups, each shown as its average |
| `"braille"` | 2 x 4 | A braille pattern in one colour. A dot is set where the pixel is brighter than `Image.threshold` (128) |

`pixel_size()` returns the `(w, h)` in pixels of the drawing area. A 40 x 12 widget in `"half"` mode shows 40 x 24 pixels.

`Image.cell_aspect` (class attribute, 2.0) is the height of a character cell over its width. Change it when pictures look squashed in your font.

Under `CONUI_PLAIN` the picture becomes a brightness ramp of ASCII characters.

### Animation

A GIF with several frames plays when `animate` is True, the default. The frame is picked from the clock on every draw and the picture loops. While it plays, the widget reports `animating`, so the app repaints at `App.ANIM_INTERVAL` (about 30 times a second) and every frame shows when its delay is over, also with `App.idle_repaint = "auto"`. A still picture reports nothing and costs nothing. `Image.smooth = False`, on the class or on one widget, gives the earlier playback: the frame changes on the app's regular tick, at most `1 / App.tick_interval` times a second. `frames` holds `(bitmap, delay)` for every frame and `frame_index` is the one showing.

### Zoom and pan

With `fit="contain"` a picture can be looked at closely. `Image.zoom` is in percent, and 100 is the size at which the whole picture fits the widget, whatever size that has. The widget binds no keys:

| Method | Effect |
|---|---|
| `zoom_step(1)`, `zoom_step(-1)` | The next of `Image.ZOOMS`, from 10 to 400 percent |
| `zoom_to(percent, at=None)` | Any size between the ends of `ZOOMS`. The point in the middle stays there, or the one at the cell `at` |
| `pan(dx, dy)` | Moves by that many cells over a picture that is larger than the widget, up to its edges |
| `can_pan()` | Whether the picture is larger than the widget |

All return False when nothing changed. Only the part in view is encoded for the terminal. A subclass whose source has more pixels than `bitmap` overrides `picture_at(w, h)`, which is asked for the bitmap to draw from when the whole picture is `w` by `h` pixels large.

### Protocol

`protocol` decides who draws the pixels:

| `protocol` | Drawing |
|---|---|
| `"cells"` (default) | The modes above, in any terminal |
| `"kitty"` | The terminal draws the picture at full resolution over the widget's cells, with the kitty graphics protocol |
| `"sixel"` | The same, with sixel |
| `"auto"` | The best one the terminal has: `App.graphics_protocol()` |

`App.run()` asks the terminal what it can draw, once in a process, before the first frame. `App.graphics_found` holds the answer and does not change while the app runs:

| Field | Meaning |
|---|---|
| `engines` | A tuple, the best first: `"kitty"` and `"sixel"` where the terminal has them, and always `"cells"` at the end |
| `sixel_colours` | How many colours a sixel picture may have, 256 when the terminal did not tell, or `None` without sixel |
| `cell_pixels` | `(width, height)` of a character cell in pixels, or `None` |

Offer the user only what is in `engines`. The start waits at most one second (`keyboard.ANSWERS_DEADLINE`) for a terminal that does not answer. What was not answered by then counts as not there, and a later answer is dropped, never typed. What the user types meanwhile is kept.

`CONUI_GRAPHICS` (`sixel`, `kitty` or `cells`) sets the choice by hand. A program that knows the terminal says so before `run()`, and nothing is asked:

```python
from console_ui import termgfx

termgfx.tell(termgfx.parse_engine("sixel:256"))    # kitty, sixel or blocks
```

Where there is no terminal to ask, as with `PipeTransport` or the test harness, the environment decides: kitty where it names kitty, WezTerm or Ghostty, else cells.

A sixel picture has a palette of its own, as large as `sixel_colours` says, from 16 to 1024. A picture with no more colours than that keeps them. Any other one gets the median cut of its colours and is dithered. The accelerator and the Python code give the same bytes for the same picture. A large picture is sent in squares of 2 x 2 pixels or more, so that the work stays bounded: above 4,000,000 pixels with the accelerator, above 262,144 (about 600 by 440) without it, and above an eighth of that while an animation plays.

Sixel needs the size of a character cell in pixels. That is `Image.cell_px` when you set it, else what the terminal answered, else 10 by 20. For kitty, a picture larger than `Image.max_upload` (1024) pixels on a side is scaled down before it is sent, an SVG drawn with up to twice as many.

With a pixel protocol, `mode` is not used and `fit="none"` behaves as `"contain"`. While a dialog, menu, tooltip or toast is up, and under `CONUI_PLAIN`, the widget draws with cells, because the terminal would put the picture on top of the overlay.

`python run_demo.py --page pictures` shows the fits, the modes and the protocols, so you can see what your terminal does with each.

### Decoders

`console_ui.imagefmt` decodes with the standard library only. SVG is the exception, see below.

| Format | Read |
|---|---|
| PNG | Colour types 0, 2, 3, 4, 6; bit depths 1 to 16 (16-bit samples keep their high byte); palette, `tRNS`; all five filters; interlaced (Adam7) or not |
| JPEG | Baseline and extended sequential Huffman, 8 bit, greyscale or YCbCr, any whole-number sampling, restart markers. Progressive, CMYK, arithmetic-coded and 12-bit files are refused with a message that says which |
| GIF | 87a and 89a, every frame, local colour tables, transparency, disposal, interlace |
| BMP | Uncompressed 24- and 32-bit, either row order |
| PNM | Binary PGM (`P5`) and PPM (`P6`) |
| SVG | With the optional module `console-ui-svg`. Known by its content, not by its name. Not `.svgz` |

| Function or name | Meaning |
|---|---|
| `load(source, size=None)` | A `Bitmap` from a `Bitmap`, file bytes or a path. The first frame of a GIF. `size=(w, h)` is the box an SVG is drawn into |
| `load_frames(source, size=None)` | `[(Bitmap, delay_seconds), ...]`: every frame of a GIF, one frame with delay 0 for anything else |
| `decode(data, size=None)` | A `Bitmap` from file bytes, chosen by signature |
| `is_svg(data)` | Is this the beginning of an SVG file? |
| `encode_png(bitmap, level=6)` | PNG bytes (RGBA, 8 bit) from a `Bitmap` |
| `ImageError` | Raised for every file a decoder cannot use. The message is printable ASCII |
| `MAX_PIXELS` | 16,000,000. A larger picture is refused before anything is allocated for it |
| `MAX_FRAMES` | 4096. An animation with more frames is refused |

A `Bitmap` is `w` x `h` pixels of 8-bit RGBA.

Decoding is plain Python. A megapixel PNG takes from a few hundredths of a second to about 0.7 s, depending on its row filters. A megapixel JPEG takes one to two seconds. Scaling to a screenful takes about 0.05 s. Load a large picture off the UI thread with `App.run_worker` and hand the `Bitmap` to `set_source`. See [Event loop and background work](event-loop.md).

### SVG

An SVG has no pixels of its own, so it is drawn for the place it is shown in. That takes the optional compiled module `console_ui_svg`, which is built from the source tree with `tools/build-svg.sh` (Windows: `tools\build-svg.ps1`). It works with and without the accelerator. It is made of the crate resvg and what that needs, compiled into one file; `rust/README.md` lists the crates. Without the module, or with one of another interface number, `load` raises `ImageError` with the text "SVG needs the module console-ui-svg", and `Image` shows that text.

```python
from console_ui.imagefmt import load

picture = load("plan.svg", size=(800, 600))   # as large as goes into the box
larger = picture.at(1600, 1200)               # the whole picture again, on these pixels
print(picture.own, picture.note)              # (400.0, 300.0) and what is not drawn
```

The result is a `Drawing`, a `Bitmap` with four more things. `own` is the size the file names. `note` says what of the file is not drawn: text when the system has no font, and pictures inside the SVG, which are never drawn. `at(w, h, deadline=None)` draws it at another size. `part(fw, fh, x, y, w, h, deadline=None)` draws only `w` x `h` pixels of the picture as it is on `fw` x `fh`. The `Image` widget calls `at` whenever its size changes, and `part` when it is zoomed, so the picture stays sharp at 400 %. A subclass that draws its pictures elsewhere overrides `Image.picture_at(w, h)`. When a drawing takes longer than `Image.draw_seconds` (0.2), the widget scales the pixels it has from then on. A first drawing without a deadline has `imagefmt.SVG_SECONDS` (3).

An SVG is drawn in a helper process, so a file that breaks the drawing costs that picture and not the app. It is your Python interpreter with a script of the library, and it opens nothing but the files of the interpreter and of the module and the font folders of the system. It starts with the first SVG and ends with the app, or after 5 minutes without an SVG; the next one starts it again. It also ends when a drawing passes its deadline or 1.75 GiB of memory. The start takes about a quarter of a second. A call with less than a second left does not wait for it: the widget scales the pixels it has, and asks for another frame when the helper is ready. A call whose time ends during a slow start leaves the helper starting and raises "the helper process for SVG is still starting", an `ImageError` whose `starting` is true: call it again later. `imagefmt.svg_missing()` says why no SVG can be drawn here, and `""` when one can. Without an interpreter to start, in a frozen program for example, that is "SVG needs to start a helper process, which is not possible here".

- **Drawn**: shapes, paths, gradients, patterns, clips, masks, filters, markers, style sheets inside the file, and text with the fonts of the system.
- **Not drawn or run**: pictures inside the file, the SVG letters of a colour font, animation, scripts, links and `foreignObject`.
- **Never opened**: anything the file names. That is another file, an address, a style sheet, a font or an entity.
- **Refused**: a file above 8 MiB, more than 250,000 elements, more than 200 levels with every reference counted as one, a filter that draws another element of the file, a filter matrix with more than 256 rows or columns, and work or memory past a bound. The message says which.
- **Limits of the helper**: on Windows a job object holds its memory and ends it with the app, and it cannot start another process. On Linux it sets its bound of the memory itself, and draws nothing where it cannot. macOS does not enforce such a bound: there only the count of the module holds the memory. On Linux and macOS the helper ends when the app closes its pipe, also after a crash. One that a file had taken over could ignore that, and outlive an app that is killed.

## LineChart

```python
from console_ui.widgets_data import LineChart

app.add(LineChart(2, 2, 60, 12, series=[cpu, memory], labels=["cpu", "mem"],
                  y_range=[0, 100]))
```

Lines are drawn on braille dots, 2 x 4 dots a cell, so a 60 x 12 chart plots 120 x 48 points.

- `series` is a list of values, for one line, or a list of such lists, for one line each.
- Each line takes the next colour role of `LineChart.ROLES`: `accent`, `success`, `warning`, `danger`, `info`, `secondary`.
- `None`, or anything that is not a finite number, is a gap. The line stops before it and starts again after.
- All lines share both scales. Point `i` of the longest series sits at `i / (n - 1)` of the plot width, so a shorter series ends early.
- The value axis spans the lowest to the highest value of all series. `y_range=[low, high]` fixes either end; `None` in either place fits the data. Values outside the range are drawn on the edge. A chart whose values are all equal is one line through the middle.
- `axis=True` (default) writes the highest and lowest value in a gutter on the left. A chart too narrow to keep two cells of plot beside the gutter drops it.
- `labels` names the series in a legend on the last row. The plot then has `h - 1` rows.
- `plot_rect()` returns the `(x, y, w, h)` left for the lines.

Assign `series` again to update the chart. `LineChart` is not focusable, and its `stretch` is `"both"`, so a layout resizes it both ways.

## Next

- [Dialogs and overlays](overlays.md): popups, message boxes and toasts.
- [Themes and localization](themes-i18n.md): the role names used in tags and spans.
