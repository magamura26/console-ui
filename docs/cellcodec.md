# Cell codec, format version 1

One byte format for cell rows, used in four places: the payload of the protocol message PANE_ROWS (diffs and keyframes), the DIFF and KEYFRAME records of a `.cmrec` recording, the flight-recorder ring, and anything else that has to move or keep a pane's grid. Reference implementation: `console_ui/cellcodec.py`. Standard library only; the codec never measures text.

The shapes it carries are those of the data contract shared with `console_ui.vt`: colours as tagged `int`s, attributes as a 16-bit `int`, a style as `(fg, bg, attrs, ul, link)`, a link table of URLs, a row as `[glyphs, styles, gen]` with one `str` per column and an `array('I')` of style ids.

The format version is not in the frame. The protocol negotiates it in HELLO/WELCOME; a `.cmrec` file states it in its JSON header. A receiver that sees a version it does not know does not decode.

## 1. Conventions

| Notation | Meaning |
|---|---|
| `u8` | one byte |
| `u16` | two bytes, little-endian |
| `v` | unsigned varint (below) |
| `col(k, c)` | a column of `k` unsigned integers with width code `c` (below) |
| `bytes(n)` | `n` raw bytes |

**Varint.** Unsigned LEB128: seven bits per byte, least significant group first, bit 7 set on every byte but the last. Value range 0 to 2^64 − 1, at most 10 bytes. Only the minimal form is valid: the last byte of a varint of two or more bytes is never `0x00`. `0` is `00`, `127` is `7f`, `128` is `80 01`, `300` is `ac 02`, 2^64 − 1 is `ff ff ff ff ff ff ff ff ff 01`.

**Columns.** A column holds `k` values of one field, all with the same byte width, little-endian, packed back to back. The width comes from a 2-bit code:

| Code | Bytes per value | Meaning |
|---|---|---|
| 0 | 0 | every value is 0; no bytes are sent |
| 1 | 1 | `u8` |
| 2 | 2 | `u16` |
| 3 | 4 | `u32` |

An encoder picks the smallest code that holds the largest value of the column. Columns are what keeps decoding at C speed in Python: one `array.frombytes` per column, no loop per value.

**Why columns and not a varint per value.** A frame of a pane that prints a truecolour gradient carries one style per cell, 12 000 for 200x60. As varints, each would be decoded by a Python loop. As columns, the 12 000 foregrounds are one 48 000-byte `u32` column decoded in one call, and the four other fields, all zero, cost nothing.

## 2. Values

| Thing | Encoding |
|---|---|
| Colour | `u32`. `0` = default. `0x01000000 \| n` = palette index `n` (0-255). `0x02000000 \| 0xRRGGBB` = RGB. Any other tag is invalid; a non-zero value below `0x01000000` is invalid. Bits 8-23 of an index colour are zero when encoded; a decoder does not check them and readers use the low 8 bits. |
| Attributes | 16 bits. Bits 0-6 are console_ui's `BOLD 1, UNDERLINE 2, ITALIC 4, REVERSE 8, DIM 16, BLINK 32, STRIKE 64`; `HIDDEN 0x80`, `UNDERLINE2 0x100`, `UNDERCURL 0x200`, `OVERLINE 0x400`. `UNDERLINE2` and `UNDERCURL` come with `UNDERLINE`. Bits 11-15 are reserved: carried, not interpreted. |
| Style | `(fg, bg, attrs, ul, link)`: colour, colour, attributes, underline colour (`0` = same as fg), link id (`0` = none). |
| Style table | List indexed by style id. Id 0 is always `(0, 0, 0, 0, 0)` and is never sent. Append-only between keyframes. |
| Link table | List of URL strings indexed by link id. Id 0 is always `""` and is never sent. Append-only between keyframes. |
| Glyph | A `str`: one narrow cluster per cell; a wide cluster in its first cell followed by `""` in the second; blank is `" "`. |

The codec never decides a width. "Wide" means, structurally, "a glyph followed by `""`". Whatever glyph list the encoder is given comes out of the decoder unchanged, including a lone `""` or a cluster of any length.

## 3. Frame

```
frame   = flags:u8 epoch:v gen:v top:v ack:v
          [cols:v height:v]                    if flags & FULL
          [cx:v cy:v cstate:u8]                if flags & CURSOR
          links styles rows
links   = count:v [base:v (len:v bytes(len)){count}]        base only if count > 0
styles  = count:v [base:v widths:u16 fg bg attrs ul link]   all but count only if count > 0
          fg     = col(count, widths & 3)
          bg     = col(count, widths >> 2 & 3)
          attrs  = col(count, widths >> 4 & 3)
          ul     = col(count, widths >> 6 & 3)
          link   = col(count, widths >> 8 & 3)
rows    = nrows:v row{nrows}
row     = y:v x0:v n:v runs text
runs    = k:v widths:u8 ids:col(k, widths & 3) [lens:col(k, widths >> 2 & 3)]   lens only if k > 1
text    = t:v e:v (gap:v val:v){e} len:v bytes(len)
```

### 3.1 Header

| Field | Meaning |
|---|---|
| `flags` | bit 0 `FULL` (0x01): keyframe. Bit 1 `CURSOR` (0x02): cursor state follows. Bits 2-7 reserved, must be 0. |
| `epoch` | The pane's epoch. A diff applies only to a mirror of the same epoch. |
| `gen` | The pane's generation when the frame was cut. Never smaller than the mirror's in a diff. |
| `top` | Absolute line number of the first visible row. In a diff, never smaller than the mirror's; the difference is the number of lines the rows moved up. |
| `ack` | The last INPUT sequence number written to the pane's PTY before the frame was cut; 0 = none. Carried, not checked. Recordings write 0. |
| `cols`, `height` | Keyframe only: the pane size. Diffs keep the mirror's size; a resize bumps the epoch and therefore sends a keyframe. |

### 3.2 Cursor

Decision: **the cursor rides in the frame header**, behind the `CURSOR` flag, and is not a separate message.

| Field | Meaning |
|---|---|
| `cx` | Column, 0 to `cols` (`cols` = pending wrap at the right margin, drawn in the last column). |
| `cy` | Row, counted from the frame's `top`, below `height`. |
| `cstate` | bit 0 visible (DECTCEM); bits 1-3 shape, DECSCUSR 0-6; bits 4-7 zero. |

Why in the frame:

- A key echo moves text and cursor together. In one frame the client paints both in one pass; as two messages it paints a frame with the cursor in the old place, or holds the first message until the second arrives. Key-to-frame latency (the `ack` field) then measures one message.
- The recorder counts a cursor change as a change and a keyframe must restore the cursor. With the cursor in the frame, DIFF and KEYFRAME records need no extra record type, and the flight-recorder ring replays it for free.
- Cost: 3 bytes in the common case (`cx` and `cy` below 128). A cursor-only change is a frame with no rows: 11 bytes with one-byte header values, a few more as `gen` and `top` grow.

The flag lets a sender leave the cursor out when it did not change (a recorder diff) and keeps the field optional for future senders. A keyframe should carry it; without it the mirror keeps its previous cursor. The reference sender sends it in every frame, so the protocol needs no separate cursor message for pane cursors.

### 3.3 Link definitions

`count` URLs for link ids `base`, `base + 1`, ... Each is `len` bytes of UTF-8. `base` must equal the number of links the receiver already holds (its link mark, 1 for a fresh table). Links come before styles because style definitions name link ids.

### 3.4 Style definitions

`count` styles for ids `base` upward, as five columns. `base` must equal the receiver's style mark (the length of its table, 1 for a fresh table). `widths` packs five 2-bit width codes; bits 10-15 are zero. A gradient frame with one RGB foreground per style is `count` × 4 bytes plus 4 to 6 bytes of header; a few styles of a shell prompt cost a handful of bytes.

Styles are sent once per receiver: a sender keeps, per receiver and pane, the length of the table it has sent (the mark) and sends `table[mark:]` in the next frame.

### 3.5 Rows

`y` is the row index counted from the frame's `top` (absolute line `top + y`). The row writes cells `x0` to `x0 + n − 1`; `n` ≥ 1.

**Runs.** `k` runs of style ids over the `n` cells, as two columns: the style id of each run and its length in cells. Lengths are ≥ 1 and add up to `n`. The length column is absent, with width code 0, in two cases: `k = 1` (the run covers `n`) and `k = n` (every run is one cell: a style per cell, the truecolour gradient case, where the column would be `n` bytes of `01`). Width code 0 with any other `k` is invalid. A row in the default style is `k = 1`, `widths = 0`: two bytes. An encoder merges equal neighbours and leaves the length column out whenever it may; a decoder accepts equal neighbours and a length column of ones.

The run list and the text are kept apart (runs of `(style id, cell count)`, then the row's text once) rather than as `(style id, text)` pairs: one UTF-8 decode and one list build per row instead of one per run, and no text length per run. The information is the same.

**Text.** The `n` cells are, in order: `n − t` cells described by the text, then `t` blank cells (`" "`) that are not in the text. Of the first `n − t` cells, every cell holds one code point except `e` exception cells. An exception is `(gap, val)`:

- its cell index is `gap` cells after the end of the previous exception (after cell 0 for the first);
- `val = cps << 1 | wide`: the glyph has `cps` code points; with `wide` set, it is followed by a `""` cell that is not otherwise encoded (the continuation is implicit), so the exception covers two cells;
- `val` 1 (no code point, wide) and 2 (one code point, not wide: an ordinary cell) are invalid; `val` 0 is a lone `""`, `val` 3 a one-code-point wide glyph (most CJK and emoji), `val` 4 or more even a cluster, odd a wide cluster.

`bytes(len)` is the UTF-8 of the concatenated glyphs of the first `n − t` cells. Its code points must fill those cells exactly: `(n − t − e − wides) + Σ cps` code points, where `wides` counts the exceptions with `wide` set, and every exception must end at or before cell `n − t`.

Decoding is C-level in the common case: with `e = 0` the glyph list is `list(text)` and the blanks are `[" "] * t`. Each exception costs one slice.

An encoder sets `t` to the number of trailing cells that hold exactly `" "`. Trailing blanks cost nothing whatever their style: the styles are in the runs.

### 3.6 Keyframe

A frame with `FULL` set. It carries `cols` and `height`, the complete link table from id 1 (`base` 1), the complete style table from id 1 (`base` 1), the cursor, and every row whole (`x0` = 0, `n` = `cols`, each `y` at most once). It needs no prior state: the receiver drops its mirror, its tables and its marks. A row the keyframe does not carry is blank (`" "`, style 0); the reference encoder sends every row it is given and the server gives all of them.

### 3.7 Applying a frame

A receiver ("mirror": rows of `[glyphs, styles, gen]`, a style table, a link table, `epoch`, `gen`, `top`, `ack`, cursor) applies a frame in this order:

1. Header checks. A diff needs a valid mirror of the same `epoch`, with `gen` and `top` not going back.
2. Keyframe: the mirror becomes `height` rows of `cols` blank cells (row objects may be reused when the size is unchanged) and both tables are reset to their id-0 entry. Diff with `top` grown by `d`: the rows move up by `d` (the first `d` rows are dropped) and `d` blank rows are appended at the bottom; `d` ≥ `height` blanks every row.
3. Cursor, when flagged.
4. Link definitions are appended, then style definitions (checked against the tables as they stand after the appends).
5. Rows are written in frame order (a diff may name a `y` twice; the later one wins). Every row written, and every blank row from step 2, gets `gen` of the frame.
6. `epoch`, `gen`, `top`, `ack` take the header's values.

A frame that fails any check is rejected as a whole. Rows already written stay written, so the receiver treats the mirror as void until the next keyframe (the reference decoder sets `valid` false and refuses diffs).

## 4. Sender and receiver state

A sender keeps, per receiver and pane: epoch, generation seen, top seen, style mark, link mark. That is five integers; the link mark is needed because the link table is sent incrementally. A receiver keeps its mirror.

Frames per receiver: attach and every epoch change send a keyframe; afterwards each frame carries the new `top`, `table[mark:]` for both tables, and the rows whose generation is newer than the one seen, trimmed to the changed span and to `cols`.

## 5. Limits a decoder enforces

Every malformed frame raises one exception type (`cellcodec.CodecError`, a `ValueError`); no other exception escapes, and no byte past the end of the buffer is read. Counts are checked against the remaining bytes or the table limits before anything is allocated.

| What | Limit |
|---|---|
| Varint | at most 10 bytes, minimal form, below 2^64 |
| `flags` | bits 2-7 zero |
| Size | 1 ≤ `cols` ≤ 4096, 1 ≤ `height` ≤ 4096, `cols × height` ≤ 1 048 576 |
| Diff | needs a valid mirror; `epoch` equal; `gen` and `top` not smaller |
| Cursor | `cx` ≤ `cols`, `cy` < `height`, shape ≤ 6, `cstate` bits 4-7 zero |
| Links | `base` = receiver's link count; table at most 65 536 entries (id 0 included); `count` ≤ remaining bytes; URL at most 8192 bytes, valid UTF-8 |
| Styles | `base` = receiver's style count; table at most 1 048 576 entries (id 0 included); `widths` bits 10-15 zero; colours 0 or `0x01000000`-`0x02FFFFFF`; attributes ≤ `0xFFFF`; link id below the link count |
| Rows | `nrows × 7` ≤ remaining bytes; `y` < `height`; `n` ≥ 1; `x0 + n` ≤ `cols`; keyframe rows whole and not repeated |
| Runs | 1 ≤ `k` ≤ `n`; `widths` bits 4-7 zero; length code 0 when `k = 1`, and otherwise only when `k = n`; every style id below the style count; lengths ≥ 1, summing to `n`; columns inside the buffer |
| Text | `t` ≤ `n`; `e` ≤ `n − t`; `val` not 1 or 2; exceptions inside the first `n − t` cells; `len` inside the buffer; valid UTF-8; code points fill the cells exactly |
| End | no byte after the last row |

There is no separate limit on the length of one glyph: it is bounded by the row's text, which is bounded by the buffer (the protocol caps a frame at 16 MiB).

## 6. What an encoder produces

The reference encoder's output is canonical for its input: smallest width codes, equal runs merged, no length column for `k = 1` or `k = n`, `t` maximal, exceptions only where a cell is not one code point, a `""` after a glyph folded into a wide exception, varints minimal. Decoders accept equal neighbouring runs and any width code that holds the values; everything else listed in section 5 is rejected. Two encoders given the same rows, tables and header produce the same bytes, which lets the recorder and tests compare frames as bytes.

The encoder clamps a span to the row and, when it knows the pane size, to `cols` (a row longer than the pane after a shrink sends only the visible cells). An empty span is not sent.

## 7. Where the frames go

| Use | Payload |
|---|---|
| Protocol PANE_ROWS | one frame (the message adds the pane id around it) |
| `.cmrec` DIFF record | one frame without `FULL`, the tables' new entries included; `ack` 0 |
| `.cmrec` KEYFRAME record | one frame with `FULL`; modes and title are other fields of the record |
| Flight-recorder ring | the same DIFF and KEYFRAME records |

A recording keeps its own marks: its tables restart at every keyframe, so a reader that seeks to a keyframe needs nothing before it.

## 8. Worked example

A 10x2 pane. Styles: id 1 = palette green, bold; id 2 = RGB `#ff8000`, curly underline (`UNDERLINE | UNDERCURL` = `0x202`), link 1. Link 1 = `https://x.io`. Row 0 = `$ ls` with `$` in style 1, rest blank. Row 1 = `a`, `漢` + its continuation, `e` + U+0301 (combining acute), `b`, five blanks; cells 1-3 in style 2. Cursor at (4, 0), visible, shape 2 (steady block). Epoch 1, generation 7, top 0.

Keyframe, 86 bytes:

```
03                      flags FULL | CURSOR
01 07 00 00             epoch 1, gen 7, top 0, ack 0
0a 02                   cols 10, height 2
04 00 05                cursor x 4, y 0, state 0b101 (visible, shape 2)
01 01                   1 link, base 1
0c 68 74 74 70 73 3a 2f 2f 78 2e 69 6f      12 bytes "https://x.io"
02 01                   2 styles, base 1
23 01                   widths 0x0123: fg code 3, bg 0, attrs 2, ul 0, link 1
02 00 00 01  00 80 ff 02                    fg: 0x01000002, 0x02ff8000
01 00  02 02                                attrs: 0x0001, 0x0202
00 01                                       link: 0, 1
02                      2 rows
00 00 0a                row 0: y 0, x0 0, n 10
02 05 01 00 01 09       runs: k 2, widths 0x05 (ids u8, lens u8), ids 1 0, lens 1 9
06 00 04 24 20 6c 73    text: t 6 blanks, e 0, 4 bytes "$ ls"
01 00 0a                row 1: y 1, x0 0, n 10
03 05 00 02 00 01 03 06 runs: k 3, ids 0 2 0, lens 1 3 6
05 02                   text: t 5, e 2
01 03                   exception: gap 1 -> cell 1, val 3: 1 code point, wide (cell 2 = "")
00 04                   exception: gap 0 -> cell 3, val 4: 2 code points
08 61 e6 bc a2 65 cc 81 62                  8 bytes "a漢éb"
```

Then the pane scrolls one line, `ok` is typed on the new bottom row, and the input with sequence number 5 is acknowledged. Diff, 21 bytes:

```
02                      flags CURSOR
01 08 01 05             epoch 1, gen 8, top 1 (mirror moves up 1 row), ack 5
02 01 05                cursor x 2, y 1, visible, shape 2
00                      no links
00                      no styles
01                      1 row
01 00 02                y 1, x0 0, n 2 (the changed span)
01 00                   runs: k 1, widths 0 (style 0)
00 00 02 6f 6b          text: t 0, e 0, 2 bytes "ok"
```

After it, mirror row 0 is the old row 1 (generation 7) and row 1 is `o k` and eight blanks (generation 8: the blank row appended by the shift, then the two written cells). `tests/test_conui_cellcodec.py` checks both byte strings against the encoder.

## 9. Reference implementation

`console_ui/cellcodec.py`, imports `array`, `itertools`, `operator`, `re`, `sys` and nothing else.

| Name | What |
|---|---|
| `CODEC_VERSION` | 1 |
| `COLOR_DEFAULT`, `COLOR_INDEX`, `COLOR_RGB`, `COLOR_TAG`, `COLOR_MAX` | `0`, `0x01000000`, `0x02000000`, `0xFF000000` (tag mask), `0x02FFFFFF` |
| `BOLD` ... `STRIKE`, `HIDDEN`, `UNDERLINE2`, `UNDERCURL`, `OVERLINE` | the attribute bits of section 2; `SCREEN_ATTRS = 0x7F`, `ATTRS_MAX = 0xFFFF` |
| `DEFAULT_STYLE` | `(0, 0, 0, 0, 0)` |
| `FLAG_FULL`, `FLAG_CURSOR`, `SHAPE_MAX` | `0x01`, `0x02`, `6` |
| `MAX_COLS`, `MAX_HEIGHT`, `MAX_CELLS`, `MAX_STYLES`, `MAX_LINKS`, `MAX_URL` | the limits of section 5 |
| `color_index(n)`, `color_rgb(r, g, b)` | build colour ints |
| `CodecError(ValueError)` | the one exception type, from the decoder and the encoder |
| `encode_varint(n)`, `decode_varint(data, pos=0) -> (value, pos)` | section 1 |
| `encode_frame(rows=(), epoch=0, gen=0, top=0, ack=0, full=False, size=None, cursor=None, styles=(), style_base=1, links=(), link_base=1) -> bytes` | `rows`: `(y, row)` or `(y, row, x0, x1)` with `row = [glyphs, styles, gen]`, `x1` exclusive; `cursor`: `(x, y, visible, shape)`; `styles`, `links`: definitions from `style_base`, `link_base` (the receiver's marks); a keyframe needs `size = (cols, height)` and bases 1 |
| `Mirror()` | `.apply(data) -> [y, ...]` (rows written; every row for a keyframe); attributes `rows`, `cols`, `height`, `styles`, `links`, `epoch`, `gen`, `top`, `ack`, `cursor`, `shift` (lines moved up by the last frame), `full`, `valid` |
| `decode(data, mirror=None) -> Mirror` | `mirror.apply(data)`, with a new mirror when None |
| `blank_row(cols, gen=0)` | `[[" "] * cols, array('I') of zeros, gen]` |
| `xterm_palette()` | the 256 xterm default colours as `"#rrggbb"` (equal to `screen.XTERM_256`) |
| `color_hex(c, palette=None, default=None)` | colour int to `"#rrggbb"`, the palette entry (low 8 bits) or `default` |
| `screen_attrs(a)` | attributes onto console_ui's 7 bits: `UNDERLINE2` and `UNDERCURL` become `UNDERLINE`; `HIDDEN`, `OVERLINE` and bits 11-15 are dropped |
| `screen_table(styles, palette=None, default_fg=None, default_bg=None, table=None) -> (fgs, bgs, ats)` | per style id, Screen vocabulary; extends `table` from its length (incremental, once per new style); `HIDDEN` gives `fg = bg`; rebuild on a keyframe or a palette change |
| `expand_row(glyphs, ids, table) -> (ch, fg, bg, at)` | new lists, mapped in C (`list(map(fgs.__getitem__, ids))`); the caller caches them per row generation. `vt.Vt.row` and the client mirrors use it |

Hot paths: the encoder finds runs with `itertools.compress` over `map(operator.ne, s[1:], s[:-1])` (C-level, no loop per cell), writes columns as `array` buffers into one `bytearray`, and copies the result to `bytes` once. The decoder reads a `memoryview`, decodes each column with one `array.frombytes`, each row's text with one UTF-8 decode, expands runs with `itertools.repeat` chained into one `array('I')`, and writes a row with two slice assignments. Python code runs per row, per run only inside C iterators, and per exception cell.

Measured (`tests/bench/bench_cellcodec.py 7`, best of 7; WSL Oracle Linux 9.5, Python 3.9.21, pure Python; 200x60 pane; ns per cell = time / cells the frame carries):

| Scenario | Bytes | Encode | Decode |
|---|---|---|---|
| a. Keyframe, shell-like text, 4 styles (12 000 cells) | 5 188 (0.43 B/cell) | 0.539 ms, 44.9 ns/cell | 0.342 ms, 28.5 ns/cell |
| b. Keyframe, a distinct truecolour style per cell (12 000 cells, 12 000 style definitions in the frame) | 76 425 (6.4 B/cell) | 1.916 ms, 159.7 ns/cell | 1.202 ms, 100.1 ns/cell |
| c. Diff, one row changed (200 cells) | 66 | 10 us, 52.1 ns/cell | 8 us, 39.7 ns/cell |
| d. Diff, 3-line scroll: `top` + 3 and 3 new rows (600 cells) | 304 | 29 us, 48.1 ns/cell | 21 us, 35.2 ns/cell |

In (b) the style definitions are 48 000 bytes (one `u32` foreground column; the other four columns are zero and cost nothing), the style ids 24 000 (`u16` column, no length column), the text the rest. Leaving out the length column for `k = n` took (b) from 88 425 to 76 425 bytes (-13.6 %) and its decode from 1.346 to 1.202 ms (-10.7 %), same machine.

## 10. Other implementations

- `console_ui/vt.py` carries the colour and attribute constants under the same names and values as `cellcodec.py`; `tests/test_conui_vt_contract.py` compares them.
- Any other implementation of the codec (a native one included) is held to this text and to the round-trip fuzz of `tests/test_conui_cellcodec.py`.
