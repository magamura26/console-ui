"""
markdown.py — Markdown laid out as styled rows.

``render(text, width)`` reads Markdown and lays it out for ``width``
columns. The result is a ``Document``: the rows as ``markup`` span lists,
the link regions of every row, and the links and headings found.
``widgets_ext.MarkdownView`` shows one. No widget and no screen is imported
here.

What is read
------------
* headings, ``#`` to ``######`` and underlined with ``===`` or ``---``;
* paragraphs, with a forced line break at two trailing blanks, a trailing
  backslash or ``<br>``;
* emphasis ``*a*`` ``_a_``, strong ``**a**`` ``__a__``, both ``***a***``,
  strike ``~~a~~``, code spans, backslash escapes, entities (``&amp;``);
* links ``[text](address "title")``, reference links ``[text][ref]`` /
  ``[ref]`` with ``[ref]: address`` lines, ``<address>``, bare ``http://``
  and ``https://`` addresses, images (shown as their text, linked to the
  file);
* fenced code (three or more backticks or tildes) and code indented by four
  blanks: shown as written, long lines broken, never read for markup;
* block quotes, bullet and numbered lists, nested in each other, task items
  (``- [ ]``, ``- [x]``);
* rules (``---``, ``***``, ``___``);
* tables with a ``|---|:-:|--:|`` line under the header; a table wider than
  the view wraps the text in its cells.

HTML is shown as text, apart from ``<br>`` and comments (hidden). Footnotes,
definition lists and lazy block-quote lines are not read.

Hostile text
------------
Markdown usually comes from somewhere else, so three things hold for any
input. Control characters never reach a row or a link address, not from the
text and not through an entity (``&#27;``). Nesting is cut off: past
``MAX_NEST`` quotes and lists the text is shown as a paragraph, past
``MAX_INLINE`` emphasis and links as it was written. The time taken grows
with the length of the text, not faster.
"""
import re

from . import _lazy
from .screen import BOLD, ITALIC, STRIKE, UNDERLINE, display_width
from . import markup


def _unescape(s):
    """``html.unescape`` (the ``html`` package loads on first use)."""
    import html
    return html.unescape(s)


__all__ = ["render", "Document", "slug", "MAX_NEST", "MAX_INLINE", "MAX_COLUMNS"]

MAX_NEST = 16           # quotes and lists inside each other
MAX_INLINE = 12         # emphasis and links inside each other
MAX_COLUMNS = 64        # columns of a table
MAX_LABEL = 999         # characters of a reference name

BULLETS = "•◦▪"
QUOTE_BAR = "│"

# A style is (fg, bg, attributes, link index or None); a run is text + style.
_PLAIN = (None, None, 0, None)
_STRONG = (None, None, BOLD, None)
_CODE = ("inputFg", "inputBg", 0, None)
_BORDER = ("border", None, 0, None)
_MARKER = ("accent", None, 0, None)
_QUOTE = ("textMuted", None, 0, None)
_HEADING = ("accent", None, BOLD, None)
_LINK = "link"

_CONTROL = re.compile("[\\x00-\\x08\\x0b-\\x1f\\x7f-\\x9f]")    # tab and newline stay
_CONTROL_ALL = re.compile("[\\x00-\\x1f\\x7f-\\x9f]")
_PUNCT = frozenset("!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~")

_FENCE = re.compile(r"( {0,3})(`{3,}|~{3,})(.*)$")
_ATX = re.compile(r" {0,3}(#{1,6})(?: +|$)")
_SETEXT = re.compile(r" {0,3}(=+|-+)$")
_QUOTE_LINE = re.compile(r" {0,3}> ?")
_ITEM = re.compile(r"( {0,3})([-*+]|\d{1,9}[.)])( +|$)")
_TASK = re.compile(r"\[([ xX])\](?: +|$)")
_REF = re.compile(r" {0,3}\[([^\[\]]+)\]: *(\S+)(?: +(?:\"[^\"]*\"|'[^']*'|\([^()]*\)))?$")
_DELIM = re.compile(r":?-+:?$")
_PIPE = re.compile(r"(?<!\\)\|")

_NEXT = re.compile(r"[\\`*_~\[<&]|!\[|https?://")
_SCAN = re.compile(r"[\\`*_~]")
_TICKS = re.compile("`+")
_BRACKET = re.compile(r"\\.|[\[\]]", re.S)
_DEST = re.compile(r"""\(\s*(?:<([^<>\n]*)>|([^\s()]*(?:\([^\s()]*\)[^\s()]*)*))"""
                   r"""(?:\s+(?:"[^"]*"|'[^']*'|\([^()]*\)))?\s*\)""")
_AUTOLINK = re.compile(r"<([A-Za-z][A-Za-z0-9+.-]{1,31}:[^\s<>]*)>")
_EMAIL = re.compile(r"<([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+)>")
_BREAK = re.compile(r"<br\s*/?>", re.I)
_BARE = re.compile(r"https?://[^\s<>]+")
_ENTITY = re.compile(r"&(?:#[0-9]{1,7}|#[xX][0-9a-fA-F]{1,6}|[A-Za-z][A-Za-z0-9]{1,31});")
_ESCAPED = re.compile(r"\\([!-/:-@\[-`{-~])")
_SLUG_DROP = re.compile(r"[^\w\- ]")


class Document:
    """What ``render`` made of a text.

    ``rows``      one span list (``console_ui.markup``) for every row
    ``regions``   for every row, its link pieces as ``(id, start, end)``;
                  the id is the link's index in ``links``, as a string
    ``links``     the address of every link, in reading order
    ``headings``  ``(level, text, row)`` for every heading outside quotes
                  and lists
    ``syntax``    True when some fenced code was coloured (``render(...,
                  syntax=True)``): the colours then depend on the palette
                  the text was laid out for
    ``blocks``    ``(line, row)`` where each top-level block starts: the
                  0-based line of the source text and its first row, in
                  order; ``row_of_line`` reads it
    """

    def __init__(self):
        self.syntax = False
        self.rows = []
        self.regions = []
        self.links = []
        self.headings = []
        self.blocks = []

    def row_of_line(self, line):
        """The row that shows line ``line`` (0-based) of the source text.
        Inside a block the rows are shared out evenly between its lines,
        so a wrapped paragraph gives an estimate, a code block the exact
        row."""
        return row_of_line(self.blocks, len(self.rows), line)


def row_of_line(blocks, nrows, line):
    """``Document.row_of_line`` over a ``Document.blocks`` list and the
    number of rows, for a caller that keeps only those two."""
    if not blocks or nrows <= 0:
        return 0
    lo, hi = 0, len(blocks)
    while lo < hi:
        mid = (lo + hi) // 2
        if blocks[mid][0] <= line:
            lo = mid + 1
        else:
            hi = mid
    if lo == 0:
        return 0
    l0, r0 = blocks[lo - 1]
    if lo < len(blocks):
        l1, r1 = blocks[lo]
        last = r1 - 1
    else:
        l1, r1, last = None, nrows, nrows - 1
    if l1 is None or l1 <= l0:
        row = r0 + (line - l0)
    else:
        row = r0 + (line - l0) * (r1 - r0) // (l1 - l0)
    return max(0, min(row, last, nrows - 1))


def slug(text):
    """The anchor name of a heading, the way GitHub makes it: lower case,
    punctuation dropped, blanks to hyphens."""
    return _SLUG_DROP.sub("", str(text).strip().lower()).replace(" ", "-")


def render(text, width, syntax=False, palette=None):
    """``text`` (Markdown) as a ``Document`` laid out for ``width`` columns.
    No row is wider than ``width``.

    With ``syntax=True`` a fenced code block whose info string starts with
    the name of a language ``console_ui.syntax`` knows (```` ```python ````)
    is coloured token by token: the runs keep the code background and take
    the token's colour from ``syntax.style_for(palette, role)``. Without a
    ``palette`` the colours are the palette-independent role names (a
    ``Screen`` resolves them on whatever theme is active); ``MarkdownView``
    passes the app's palette and lays the text out again when it changes
    (the tokens are cached, nothing is tokenized twice). Fences without an
    info string or with an unknown one, and indented code, are never
    coloured, and ``syntax=False`` (the default) leaves every row as it
    always was."""
    width = max(1, int(width))
    work = _Renderer(syntax)
    rows = work.blocks(work.prepare(text), width, 0, 0, top=True)
    doc = Document()
    if work.coloured:
        from .syntax import style_for
        doc.syntax = True
    for row in rows:
        spans, regions = _finish(_clip(row, width))
        if work.coloured:
            spans = _resolve(spans, style_for, palette)
        doc.rows.append(spans)
        doc.regions.append(regions)
    doc.links = work.links
    doc.headings = work.headings
    doc.blocks = [(work.origin[i], row) for i, row in work.marks
                  if i < len(work.origin) and row < len(doc.rows)]
    return doc


def _resolve(spans, style_for, palette):
    """``spans`` with the ``syn.<token>`` placeholders of coloured code
    replaced by the colours of ``palette``; runs that end up alike merge."""
    if not any(s[1] is not None and s[1].startswith("syn.") for s in spans):
        return spans
    out = []
    for text, fg, bg, at in spans:
        if fg is not None and fg.startswith("syn."):
            sfg, sat = style_for(palette, fg)
            fg, at = sfg or _CODE[0], at | sat
        if out and out[-1][1:] == (fg, bg, at):
            out[-1] = (out[-1][0] + text, fg, bg, at)
        else:
            out.append((text, fg, bg, at))
    return out


MAX_CODE_LINES = 5000   # longer fenced blocks are not coloured
_TOKENS = {}            # (language name, code) -> (language, spans per line)
_TOKENS_MAX = 32


def _code_tokens(body, info):
    """Token spans of the lines of ``body`` (one list of ``(start, end,
    role)`` per line) for the language an info string names, or None."""
    words = info.split()
    if not words or len(body) > MAX_CODE_LINES:
        return None
    from . import syntax
    lang = syntax.get_language(name=words[0])
    if lang is None:
        return None
    code = "\n".join(body)
    key = (lang.name, code)
    hit = _TOKENS.get(key)
    if hit is not None and hit[0] is lang:
        return hit[1]
    spans = syntax.highlight(code, lang)
    if len(spans) != len(body):
        return None
    if len(_TOKENS) >= _TOKENS_MAX:
        _TOKENS.pop(next(iter(_TOKENS)))
    _TOKENS[key] = (lang, spans)
    return spans


# --------------------------------------------------------------------------- #
# runs
# --------------------------------------------------------------------------- #
def _text(runs):
    return "".join(r[0] for r in runs)


def _width(runs):
    """Columns of the widest line of ``runs`` (a newline is a forced break)."""
    return max(display_width(part) for part in _text(runs).split("\n"))


def _split_breaks(runs):
    """``runs`` cut at every newline: a list of run lists."""
    pieces, cur = [], []
    for run in runs:
        if "\n" not in run[0]:
            cur.append(run)
            continue
        for k, part in enumerate(run[0].split("\n")):
            if k:
                pieces.append(cur)
                cur = []
            if part:
                cur.append((part,) + run[1:])
    pieces.append(cur)
    return pieces


def _slices(runs, bounds):
    """``runs`` cut into the character ranges ``bounds`` (rising pairs), in
    one pass over the runs."""
    out, k, pos = [], 0, 0              # pos: offset of runs[k] in the text
    for start, end in bounds:
        row = []
        while k < len(runs):
            text = runs[k][0]
            nxt = pos + len(text)
            if nxt > start and pos < end:
                piece = text[max(0, start - pos):end - pos]
                if piece:
                    row.append((piece,) + runs[k][1:])
            if nxt > end:               # this run reaches into the next row
                break
            k += 1
            pos = nxt
        out.append(row)
    return out


def _wrap(runs, width):
    """``runs`` as rows of at most ``width`` columns, broken between words
    and at every newline. Always at least one row."""
    out = []
    for piece in _split_breaks(runs):
        out.extend(_slices(piece, markup.wrap_offsets(piece, width)))
    return out


def _clip(row, width):
    """``row`` cut to ``width`` columns."""
    if display_width(_text(row)) <= width:
        return row
    out, used = [], 0
    for run in row:
        keep = []
        for ch in run[0]:
            w = display_width(ch)
            if used + w > width:
                break
            keep.append(ch)
            used += w
        if keep:
            out.append(("".join(keep),) + run[1:])
        if len(keep) < len(run[0]):
            break
    return out


def _finish(row):
    """``(spans, regions)`` of a row of runs."""
    spans, regions, pos = [], [], 0
    for text, fg, bg, at, link in row:
        if not text:
            continue
        if spans and spans[-1][1:] == (fg, bg, at):
            spans[-1] = (spans[-1][0] + text, fg, bg, at)
        else:
            spans.append((text, fg, bg, at))
        if link is not None:
            rid = str(link)
            if regions and regions[-1][0] == rid and regions[-1][2] == pos:
                regions[-1] = (rid, regions[-1][1], pos + len(text))
            else:
                regions.append((rid, pos, pos + len(text)))
        pos += len(text)
    return spans, regions


def _hard_wrap(line, width):
    """``line`` in pieces of at most ``width`` columns, cut anywhere."""
    if display_width(line) <= width:
        return [line]
    out, cur, used = [], [], 0
    for ch in line:
        w = display_width(ch)
        if used + w > width and cur:
            out.append("".join(cur))
            cur, used = [], 0
        cur.append(ch)
        used += w
    out.append("".join(cur))
    return out


def _shrink(natural, room):
    """Column widths that add up to ``room`` when they can: the widest
    columns give way first, none goes below three columns (or its own
    width, when that is less)."""
    if sum(natural) <= room:
        return list(natural)
    floor = [min(w, 3) for w in natural]
    lo, hi, cap = 1, max(natural), 1
    while lo <= hi:                     # the largest cap that still fits
        mid = (lo + hi) // 2
        if sum(max(f, min(w, mid)) for f, w in zip(floor, natural)) <= room:
            cap, lo = mid, mid + 1
        else:
            hi = mid - 1
    return [max(f, min(w, cap)) for f, w in zip(floor, natural)]


# --------------------------------------------------------------------------- #
# lines
# --------------------------------------------------------------------------- #
def _fence(line):
    """``(indent, marker, rest)`` when ``line`` opens or closes a fence."""
    m = _FENCE.match(line)
    if not m or (m.group(2)[0] == "`" and "`" in m.group(3)):
        return None
    return len(m.group(1)), m.group(2), m.group(3)


def _closes(line, marker):
    f = _fence(line)
    return bool(f and f[1][0] == marker[0] and len(f[1]) >= len(marker)
                and not f[2].strip())


def _is_rule(line):
    s = line.strip()
    if len(line) - len(line.lstrip(" ")) > 3 or not s or s[0] not in "-*_":
        return False
    marks = s.replace(" ", "")
    return len(marks) >= 3 and marks == s[0] * len(marks)


def _heading(line):
    """``(level, text)`` of a ``#`` heading line, else None."""
    m = _ATX.match(line)
    if not m:
        return None
    text = line[m.end():].strip()
    bare = text.rstrip("#")
    if bare != text and (not bare or bare.endswith(" ")):
        text = bare.rstrip()            # closing hashes
    return len(m.group(1)), text


def _cells(line):
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    return [c.replace("\\|", "|").strip() for c in _PIPE.split(s)]


def _aligns(line):
    """The column alignments of a table's rule line, or None when it is not
    one."""
    if "-" not in line or len(line) - len(line.lstrip(" ")) > 3:
        return None
    cells = _cells(line)
    if len(cells) > MAX_COLUMNS or not all(_DELIM.match(c) for c in cells):
        return None
    return ["c" if c[0] == ":" == c[-1] else "r" if c[-1] == ":" else "l"
            for c in cells]


def _dedent(line, count):
    lead = len(line) - len(line.lstrip(" "))
    return line[min(lead, count):]


def _label(ref):
    return " ".join(ref.split()).lower()


def _address(raw):
    """A link address as written, cleaned: escapes and entities resolved,
    control characters dropped."""
    raw = _ESCAPED.sub(r"\1", raw.strip())
    return _CONTROL_ALL.sub("", _unescape(raw))


# --------------------------------------------------------------------------- #
class _Renderer:
    def __init__(self, syntax=False):
        self.syntax = syntax        # colour fenced code of a known language
        self.coloured = False       # some code was
        self.refs = {}
        self.links = []
        self.headings = []
        self.origin = []            # the source line of each prepared line
        self.marks = []             # (prepared line, row) of top-level blocks

    def prepare(self, text):
        """The lines of ``text``: line ends unified, tabs expanded, control
        characters dropped, ``[ref]: address`` lines taken out."""
        raw = str(text).replace("\r\n", "\n").replace("\r", "\n").split("\n")
        lines, fence = [], None
        for number, line in enumerate(raw):
            line = _CONTROL.sub("", line).expandtabs(4)
            if fence is None:
                f = _fence(line)
                if f:
                    fence = f[1]
                else:
                    m = _REF.match(line.rstrip())
                    if m and len(m.group(1)) <= MAX_LABEL:
                        self.refs.setdefault(_label(m.group(1)),
                                             _address(m.group(2).strip("<>")))
                        continue
            elif _closes(line, fence):
                fence = None
            lines.append(line)
            self.origin.append(number)
        return lines

    # ---- blocks ---------------------------------------------------------- #
    def starts_block(self, line):
        """Does ``line`` end the paragraph before it?"""
        if _fence(line) or _heading(line) or _QUOTE_LINE.match(line) or _is_rule(line):
            return True
        m = _ITEM.match(line)
        if not m or not line[m.end():].strip():
            return False
        return not m.group(2)[0].isdigit() or m.group(2)[:-1] == "1"

    def blocks(self, lines, width, depth, level, top=False, tight=False):
        """Rows for ``lines``. ``depth`` counts the quotes and lists around
        them, ``level`` the bullet lists; ``tight`` leaves out the blank row
        between blocks."""
        width = max(1, width)
        rows = []
        i, n = 0, len(lines)

        def gap():
            if rows and not tight:
                rows.append([])

        while i < n:
            line = lines[i]
            if not line.strip():
                i += 1
                continue
            if top:
                # where gap() puts the block's first row
                self.marks.append((i, len(rows) + (1 if rows and not tight else 0)))
            if depth > MAX_NEST:                    # too deep: plain text
                j = i
                while j < n and lines[j].strip():
                    j += 1
                gap()
                rows.extend(self.paragraph(lines[i:j], width))
                i = j
                continue
            f = _fence(line)
            if f:
                j, body = i + 1, []
                while j < n and not _closes(lines[j], f[1]):
                    body.append(_dedent(lines[j], f[0]))
                    j += 1
                gap()
                rows.extend(self.code(body, width, f[2]))
                i = j + 1
                continue
            if line.startswith("    "):
                j, body = i, []
                while j < n and (lines[j].startswith("    ") or not lines[j].strip()):
                    body.append(lines[j][4:])
                    j += 1
                while body and not body[-1].strip():
                    body.pop()
                gap()
                rows.extend(self.code(body, width))
                i = j
                continue
            if line.lstrip().startswith("<!--"):
                while i < n and "-->" not in lines[i]:
                    i += 1
                i += 1
                continue
            h = _heading(line)
            if h:
                gap()
                self.heading(rows, h[0], h[1], width, top)
                i += 1
                continue
            if _is_rule(line):
                gap()
                rows.append([("─" * width,) + _BORDER])
                i += 1
                continue
            if _QUOTE_LINE.match(line):
                j, body = i, []
                while j < n and _QUOTE_LINE.match(lines[j]):
                    body.append(_QUOTE_LINE.sub("", lines[j], 1))
                    j += 1
                gap()
                for row in self.blocks(body, width - 2, depth + 1, level):
                    bar = QUOTE_BAR + " " if row else QUOTE_BAR
                    rows.append([(bar,) + _QUOTE] + row)
                i = j
                continue
            if _ITEM.match(line):
                gap()
                i = self.items(rows, lines, i, width, depth, level)
                continue
            if "|" in line and i + 1 < n:
                aligns = _aligns(lines[i + 1])
                header = _cells(line) if aligns else None
                if aligns and len(header) == len(aligns):
                    j, body = i + 2, []
                    while j < n and lines[j].strip() and not self.starts_block(lines[j]):
                        body.append(_cells(lines[j]))
                        j += 1
                    gap()
                    rows.extend(self.table(header, aligns, body, width))
                    i = j
                    continue
            j, level_found = i + 1, 0
            while j < n and lines[j].strip():
                m = _SETEXT.match(lines[j].rstrip())
                if m:
                    level_found = 1 if m.group(1)[0] == "=" else 2
                    break
                if self.starts_block(lines[j]):
                    break
                j += 1
            gap()
            if level_found:
                self.heading(rows, level_found,
                             " ".join(part.strip() for part in lines[i:j]), width, top)
                i = j + 1
            else:
                rows.extend(self.paragraph(lines[i:j], width))
                i = j
        return rows

    def paragraph(self, lines, width):
        parts = []
        for k, line in enumerate(lines):
            raw = line.lstrip()
            hard = raw.endswith("  ") or raw.endswith("\\")
            body = raw.rstrip()
            if hard and body.endswith("\\"):
                body = body[:-1]
            parts.append(body)
            if k < len(lines) - 1:
                parts.append("\n" if hard else " ")
        return _wrap(self.inline("".join(parts), _PLAIN), width)

    def heading(self, rows, level, text, width, top):
        runs = self.inline(text, _HEADING if level <= 3 else _STRONG)
        lines = _wrap(runs, width)
        if top:
            self.headings.append((level, _text(runs).replace("\n", " "), len(rows)))
        rows.extend(lines)
        if level <= 2:
            size = max(1, min(width, max(_width(r) for r in lines)))
            rows.append([(("═" if level == 1 else "─") * size, "accent", None, 0, None)])

    def code(self, body, width, info=""):
        """Rows of a code block. ``info`` is the info string of a fence: with
        ``syntax`` on and a language it names, the tokens are coloured (the
        run colour is a ``syn.<token>`` role until ``render`` resolves it)."""
        pad = 1 if width >= 4 else 0
        inner = max(1, width - 2 * pad)
        lines = body or [""]
        tokens = _code_tokens(lines, info) if self.syntax and info else None
        if tokens is not None:
            self.coloured = True
        rows = []
        for k, line in enumerate(lines):
            off = 0
            for piece in _hard_wrap(line, inner):
                fill = max(0, width - pad - display_width(piece))
                if tokens is None:
                    rows.append([(" " * pad + piece + " " * fill,) + _CODE])
                else:
                    rows.append(self._code_row(pad, piece, off, tokens[k], fill))
                off += len(piece)
        return rows

    @staticmethod
    def _code_row(pad, piece, off, spans, fill):
        """One row of a coloured code line: ``piece`` starts at character
        ``off`` of its line, ``spans`` are the line's token spans."""
        runs = [(" " * pad,) + _CODE]
        pos, end = 0, len(piece)
        for a, b, role in spans:
            a -= off
            b -= off
            if b <= 0:
                continue
            if a >= end:
                break
            a, b = max(a, pos), min(b, end)
            if b <= a:
                continue
            if a > pos:
                runs.append((piece[pos:a],) + _CODE)
            runs.append((piece[a:b], role, _CODE[1], 0, None))
            pos = b
        if pos < end:
            runs.append((piece[pos:],) + _CODE)
        runs.append((" " * fill,) + _CODE)
        return runs

    def items(self, rows, lines, i, width, depth, level):
        """Read the list that starts at ``lines[i]`` into ``rows``; the index
        of the first line after it."""
        n = len(lines)
        first = _ITEM.match(lines[i])
        ordered = first.group(2)[0].isdigit()
        found, loose = [], False
        while i < n:
            m = _ITEM.match(lines[i])
            if not m or m.group(2)[0].isdigit() != ordered or _is_rule(lines[i]):
                break
            marker, rest = m.group(2), lines[i][m.end():]
            if not rest.strip():
                indent, rest = len(m.group(1)) + len(marker) + 1, ""
            elif len(m.group(3)) > 4:               # the rest is indented code
                indent = len(m.group(1)) + len(marker) + 1
                rest = " " * (len(m.group(3)) - 1) + rest
            else:
                indent = m.end()
            body, blank = [rest], False
            i += 1
            while i < n:
                line = lines[i]
                if not line.strip():
                    blank = True
                    body.append("")
                elif len(line) - len(line.lstrip(" ")) >= indent:
                    blank = False
                    body.append(line[indent:])
                elif (not blank and body[-1].strip() and not _ITEM.match(line)
                      and not self.starts_block(line)):
                    body.append(line.strip())       # the item's text goes on
                else:
                    break
                i += 1
            while body and not body[-1].strip():
                body.pop()
            if any(not part.strip() for part in body):
                loose = True
            found.append((marker, body))
            if blank and i < n and _ITEM.match(lines[i]):
                loose = True
        if ordered:
            begin = int(first.group(2)[:-1])
            names = ["%d%s" % (begin + k, marker[-1]) for k, (marker, _b) in enumerate(found)]
            size = max(len(name) for name in names)
        glyph = BULLETS[min(level, len(BULLETS) - 1)]
        for k, (marker, body) in enumerate(found):
            if k and loose:
                rows.append([])
            task = _TASK.match(body[0]) if body else None
            if task:
                label = "[x] " if task.group(1) != " " else "[ ] "
                body = [body[0][task.end():]] + body[1:]
            elif ordered:
                label = names[k].rjust(size) + " "
            else:
                label = glyph + " "
            inner = self.blocks(body, width - len(label), depth + 1,
                                level + (0 if ordered else 1),
                                tight=all(part.strip() for part in body))
            if not inner:
                rows.append([(label.rstrip(),) + _MARKER])
                continue
            for r, row in enumerate(inner):
                if r == 0:
                    rows.append([(label,) + _MARKER] + row)
                elif row:
                    rows.append([(" " * len(label),) + _PLAIN] + row)
                else:
                    rows.append([])
        return i

    def table(self, header, aligns, body, width):
        count = len(header)
        grid = [[self.inline(cell, _STRONG) for cell in header]]
        for cells in body:
            cells = (cells + [""] * count)[:count]
            grid.append([self.inline(cell, _PLAIN) for cell in cells])
        natural = [max(1, max(_width(row[c]) for row in grid)) for c in range(count)]
        widths = _shrink(natural, width - 3 * (count - 1))
        out = []
        for r, row in enumerate(grid):
            cells = [_wrap(row[c], widths[c]) for c in range(count)]
            for k in range(max(len(cell) for cell in cells)):
                line = []
                for c in range(count):
                    if c:
                        line.append((" │ ",) + _BORDER)
                    part = cells[c][k] if k < len(cells[c]) else []
                    free = max(0, widths[c] - display_width(_text(part)))
                    left = (free if aligns[c] == "r"
                            else free // 2 if aligns[c] == "c" else 0)
                    if left:
                        line.append((" " * left,) + _PLAIN)
                    line.extend(part)
                    if free - left and c < count - 1:
                        line.append((" " * (free - left),) + _PLAIN)
                out.append(line)
            if r == 0:
                out.append([("─┼─".join("─" * w for w in widths),) + _BORDER])
        return out

    # ---- inline ---------------------------------------------------------- #
    def inline(self, s, style, depth=0):
        """Runs for the text ``s`` drawn in ``style``. A newline in the
        result is a forced line break."""
        if depth > MAX_INLINE:
            return [(s,) + style] if s else []
        out, buf = [], []
        dead = set()                # closers known not to come any more
        pairs = None                # matching square brackets, made when needed
        i, n = 0, len(s)

        def flush():
            if buf:
                out.append(("".join(buf),) + style)
                del buf[:]

        while i < n:
            m = _NEXT.search(s, i)
            if not m:
                buf.append(s[i:])
                break
            buf.append(s[i:m.start()])
            i = m.start()
            c = s[i]
            if c == "\\":
                if i + 1 < n and s[i + 1] in _PUNCT:
                    buf.append(s[i + 1])
                    i += 2
                else:
                    buf.append(c)
                    i += 1
            elif c == "`":
                j = i
                while j < n and s[j] == "`":
                    j += 1
                end = self._code_end(s, j, j - i, dead)
                if end < 0:
                    buf.append(s[i:j])
                    i = j
                    continue
                code = s[j:end].replace("\n", " ")
                if len(code) > 1 and code[0] == " " == code[-1] and code.strip():
                    code = code[1:-1]
                flush()
                out.append((code, _CODE[0], _CODE[1], style[2], style[3]))
                i = end + (j - i)
            elif c in "*_~":
                j = i
                while j < n and s[j] == c:
                    j += 1
                run = j - i
                opens = (run <= 3 and (c != "~" or run == 2) and j < n
                         and not s[j].isspace()
                         and (c != "_" or i == 0 or not s[i - 1].isalnum()))
                end = self._closer(s, j, c, run, dead) if opens else -1
                if end < 0:
                    buf.append(s[i:j])
                    i = j
                    continue
                at = (STRIKE if c == "~" else ITALIC if run == 1
                      else BOLD if run == 2 else BOLD | ITALIC)
                flush()
                out.extend(self.inline(s[j:end], (style[0], style[1], style[2] | at,
                                                  style[3]), depth + 1))
                i = end + run
            elif c == "[" or c == "!":
                image = c == "!"
                start = i + 1 if image else i
                if pairs is None:
                    pairs = _brackets(s)
                found = self._link(s, start, pairs)
                if found is None:
                    buf.append(c)
                    i += 1
                    continue
                label, url, end = found
                flush()
                self.links.append(url)
                inner = (_LINK, style[1],
                         style[2] | UNDERLINE | (ITALIC if image else 0),
                         len(self.links) - 1)
                runs = [] if image else self.inline(label, inner, depth + 1)
                if image and label:
                    runs = [(_CONTROL_ALL.sub("", _unescape(label)),) + inner]
                out.extend(runs or [(url or "?",) + inner])
                i = end
            elif c == "<":
                m = _AUTOLINK.match(s, i) or _EMAIL.match(s, i)
                if m:
                    shown = m.group(1)
                    url = shown if m.re is _AUTOLINK else "mailto:" + shown
                    flush()
                    self.links.append(_address(url))
                    out.append((shown, _LINK, style[1], style[2] | UNDERLINE,
                                len(self.links) - 1))
                    i = m.end()
                    continue
                m = _BREAK.match(s, i)
                if m:
                    buf.append("\n")
                    i = m.end()
                else:
                    buf.append(c)
                    i += 1
            elif c == "&":
                m = _ENTITY.match(s, i)
                if m:
                    buf.append(_CONTROL_ALL.sub("", _unescape(m.group())))
                    i = m.end()
                else:
                    buf.append(c)
                    i += 1
            else:                                   # a bare http(s) address
                url = (_bare(_BARE.match(s, i).group())
                       if i == 0 or not s[i - 1].isalnum() else "")
                if not url:
                    buf.append(c)
                    i += 1
                    continue
                flush()
                self.links.append(_address(url))
                out.append((url, _LINK, style[1], style[2] | UNDERLINE,
                            len(self.links) - 1))
                i += len(url)
        flush()
        return out

    def _code_end(self, s, start, size, dead):
        """Where the run of ``size`` backticks that ends a code span begins,
        from ``start`` on; -1 when there is none."""
        if ("`", size) in dead:
            return -1
        for m in _TICKS.finditer(s, start):
            if m.end() - m.start() == size:
                return m.start()
        dead.add(("`", size))
        return -1

    def _closer(self, s, start, c, size, dead):
        """Where the ``size`` characters ``c`` that close an emphasis begin,
        from ``start`` on; -1 when nothing closes it."""
        if (c, size) in dead:
            return -1
        i, n = start, len(s)
        while True:
            m = _SCAN.search(s, i)
            if not m:
                break
            i = m.start()
            ch = s[i]
            if ch == "\\":
                i += 2
            elif ch == "`":                         # step over a code span
                j = i
                while j < n and s[j] == "`":
                    j += 1
                end = s.find("`" * (j - i), j)
                i = end + (j - i) if end >= 0 else j
            else:
                j = i
                while j < n and s[j] == ch:
                    j += 1
                if (ch == c and j - i >= size and not s[i - 1].isspace()
                        and (c != "~" or j - i == size)
                        and (c != "_" or j >= n or not s[j].isalnum())):
                    return j - size
                i = j
        dead.add((c, size))
        return -1

    def _link(self, s, start, pairs):
        """``(label, address, end)`` for the link whose ``[`` is at
        ``start``, or None when the brackets are just text."""
        close = pairs.get(start, -1)
        if close < 0:
            return None
        j, n = close + 1, len(s)
        if j < n and s[j] == "(":
            m = _DEST.match(s, j)
            if m:
                return s[start + 1:close], _address(m.group(1) or m.group(2) or ""), m.end()
        if not self.refs:
            return None
        if j < n and s[j] == "[":
            end = pairs.get(j, -1)
            if 0 <= end - j - 1 <= MAX_LABEL:
                ref = s[j + 1:end] or s[start + 1:close][:MAX_LABEL + 1]
                url = self.refs.get(_label(ref))
                if url is not None:
                    return s[start + 1:close], url, end + 1
        if close - start - 1 <= MAX_LABEL:
            url = self.refs.get(_label(s[start + 1:close]))
            if url is not None:
                return s[start + 1:close], url, close + 1
        return None


def _brackets(s):
    """``{open: close}`` for the matching square brackets of ``s``; escaped
    ones do not count."""
    pairs, stack = {}, []
    for m in _BRACKET.finditer(s):
        token = m.group()
        if token == "[":
            stack.append(m.start())
        elif token == "]" and stack:
            pairs[stack.pop()] = m.start()
    return pairs


def _bare(url):
    """A bare address without what the sentence put after it: closing
    punctuation, and closing brackets that were never opened."""
    end = len(url)
    opened, closed = url.count("("), url.count(")")
    while end:
        ch = url[end - 1]
        if ch in ".,;:!?\"'":
            end -= 1
        elif ch == ")" and closed > opened:
            end -= 1
            closed -= 1
        else:
            break
    url = url[:end]
    return url if len(url) > url.index("://") + 3 else ""


# Imported at the top of this file before; resolves on first access (see ``_lazy``).
_lazy.install(globals(), {"html": ("html", None)})
