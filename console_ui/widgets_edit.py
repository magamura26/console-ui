"""
widgets_edit.py -- a text editor that opens huge files without reading them
whole (conmux plan U10.2, U10.3).

``EditorView`` edits an ``EditBuffer`` (``console_ui.editbuf``: a piece
table over a ``ByteSource``, with undo groups and an operation log). The
buffer works in bytes in the file's encoding; the view reads only the lines
it shows and never builds a ``str`` of the whole text. Opening a 1 GB file
reads its first 64 KiB (to guess the encoding and line ending) and the
first screen. A remote file (``BlockSource``) works the same: rows whose
bytes are not at hand are blank and the status line says so; a command that
needs bytes that are not here yet (a cursor move, Backspace, a search)
waits, and keys typed meanwhile wait behind it in order, until the source's
"data" notice (handed to ``App.post``) brings them.

Lines. A line ends after ``\\n`` (its text excludes ``\\r\\n``) and, as in
``FileViewer``, a line longer than ``2 * LINE_MAX`` bytes without a newline
is shown in pieces. The cursor never stops inside a character, between a
``\\r`` and its ``\\n``, or before a UTF-8 BOM (kept as it is). Tabs expand
to ``tab_size`` columns, wide glyphs take two, control characters and bytes
that are not valid in the encoding show as the viewer shows them (each byte
keeps its column). Lines are not wrapped: the view scrolls sideways.

Encoding and line endings. ``encoding`` is one of the viewer's
``ENCODINGS`` (guessed: UTF-8 when the first 64 KiB decode, else Latin-1;
``F8`` cycles). Typed and pasted text is encoded in it (a character it
cannot hold is refused with a message). ``newline`` is the file's more
common line ending ("\\n" or "\\r\\n"); Enter and pasted line breaks use it.
Bytes that were not edited are saved as they were, so a CRLF, LF or mixed
file and its encoding come back unchanged. A UTF-16 file opens read-only.

Editing. Typing inserts (``INSERT`` toggles overwrite), Enter breaks the
line and copies the indentation (auto-indent), Tab inserts a tab or spaces
to the next ``indent_size`` stop (``use_tabs``, guessed from the file) or,
with a selection over several lines, indents them; Shift+Tab unindents.
Backspace in leading spaces goes back to the previous stop. ``CTRL_Z`` /
``CTRL_Y`` (or ``CTRL_SHIFT_Z``) undo and redo: a run of typed characters,
of Backspaces or of Deletes is one step; a cursor move ends it.
``read_only`` keeps navigation, selection, copy and search.

Selection. Shift with a cursor key selects a stream; Alt+Shift with a cursor
key (Far's keys; Alt alone too) selects a column block. ``CTRL_A`` selects
all. Typing or Delete replaces a stream selection; with a column block they
work on every line of it (typing inserts on each line, so a zero-width block
types down a column). Clipboard: ``copy_text()`` is the selection (what
``App.copy_key``, Ctrl+Insert, copies through OSC 52 with ``App.copy``) and
it also goes to the editor's own clipboard, shared by the editors of the
process; ``CTRL_X`` / ``SHIFT_DELETE`` cut, ``CTRL_V`` / ``SHIFT_INSERT``
paste from it (a column block pastes as a block), a bracketed paste
(``on_paste``) inserts the terminal's clipboard. A selection larger than
``copy_limit`` bytes is not copied (a message says so).

Search and replace. ``F7`` (``CTRL_F``) asks for text, ``hex:de ad`` or
``re:pattern``; ``SHIFT_F7`` / ``ALT_F7`` find the next / previous match and
select it. ``CTRL_F7`` (``CTRL_R``) asks for the text and its replacement
and whether to replace all or step by step (``replace_next``: replaces the
selected match, selects the next). The search is the viewer's ``Searcher``
over the buffer, run in slices of ``slice_budget`` seconds on the loop
thread (``call_later``); replace-all is an ``editbuf.ReplaceAllJob``, sliced
the same way with its progress on the status line and Escape to cancel, and
lands as one undo group; editing waits while it runs. ``ALT_F8``
(``CTRL_G``) goes to a line (``"120"``), a line and column (``"120:8"``), a
percentage (``"50%"``) or an offset (``"0x1F00"``, ``"@8000"``); in a huge
file the lines are counted first, in slices. The status line shows the
cursor's line number when it is known (a line-count query reads at most
``editbuf.COUNT_BUDGET`` bytes); a file up to ``auto_count`` bytes (64 MiB)
is counted in the background when it is not, a larger one shows "?" until
a go-to has counted it.

Saving. ``save(sink)`` streams the text to a writer (``editbuf.SaveJob``:
a callable or an object with ``write``, optional ``close`` / ``abort``;
conmux passes one that sends FS_WRITE chunks) in slices, from a snapshot,
so editing may go on; afterwards the buffer is marked saved (``modified``
False until the next change). ``save_path(path)`` saves to a local file
through ``editbuf.FileSink`` (private random-named temp file beside the
real file, the old file's mode set before the first byte, fsync, rename). ``F2`` calls
``on_save(view)`` when given (nothing is written otherwise).

Colouring. ``syntax`` ("auto": the language from the file name and the
first line, ``console_ui.syntax.get_language``; a language name, alias or
extension of ``console_ui.syntax``; or None) colours the visible lines with
the syntax engine (``console_ui.syntax.Highlighter``), in the theme's
colours (``Highlighter.style`` under ``app.palette``). The state a line
starts in (inside a triple-quoted string, a block comment, a here-document)
comes from the states of the lines above it, found by walking them once and
kept per line; an edit re-colours from the edited line down only as far as
the states really change. Lines are numbered for the highlighter as they
are learnt from the top, so nothing reads the whole file: after a jump far
into a huge file the lines shown are coloured from a guess (a few hundred
lines above, in the root state) until the exact walk catches up in idle
slices (see ``widgets_view._SyntaxLines``).

Keys. ``TAB`` / ``BACKTAB`` reach the editor only through ``capture``
(install it as ``App.key_capture`` while the editor has focus, as for
``TerminalView``): ``app.key_capture = editor.capture``.
"""
import os
import re
import time

from . import _timelimit, bytesource, i18n
from .bytesource import (PENDING, LINE_MAX, ByteSource, LocalSource, BytesSource,
                         BlockSource, PageCache, LineIndex, Searcher)
from .editbuf import (EditBuffer, BufferSource, ReplaceAllJob, SaveJob, FileSink,
                      UNCOUNTED, sniff)
from .screen import display_width
from .widgets import Widget, _theme_part, draw_caret, draw_scrollbar, split_shift, word_left, word_right
from .widgets_view import (ENCODINGS, FileViewer, layout_line, _ENC_NAMES, _num,
                           _SyntaxLines, _char_styles, _pick_language)

__all__ = ["EditorView", "EditBuffer", "BufferSource", "SaveJob", "FileSink", "PENDING",
           "ByteSource", "LocalSource", "BytesSource", "BlockSource", "LINE_MAX"]

_NAV = ("LEFT", "RIGHT", "UP", "DOWN", "PGUP", "PGDN", "HOME", "END", "CTRL_HOME",
        "CTRL_END", "CTRL_LEFT", "CTRL_RIGHT")
_EDIT_KEYS = frozenset(("ENTER", "BACKSPACE", "DELETE", "TAB", "BACKTAB", "CTRL_Z",
                        "CTRL_Y", "CTRL_SHIFT_Z", "CTRL_X", "SHIFT_DELETE", "CTRL_V",
                        "SHIFT_INSERT"))
_OTHER_KEYS = frozenset(("CTRL_A", "INSERT", "CTRL_INSERT", "F7", "CTRL_F", "SHIFT_F7",
                         "ALT_F7", "CTRL_F7", "CTRL_R", "ALT_F8", "CTRL_G", "F2", "F8"))

#: The editor's clipboard, shared by every editor of the process.
_CLIP = {"text": None, "block": False}


class _Pending(Exception):
    """A read a command needs is pending (internal: never escapes)."""


class _ES(object):
    """The editor's working state, kept off the widget's attributes so a
    frame does not count as a widget write."""

    __slots__ = ("reader", "index", "bsrc", "lays", "bounds", "app", "job", "job_kind",
                 "job_done", "job_timer", "gen", "rows_key", "rows", "progress_t",
                 "queue", "goal", "last_kind", "last_search", "last_repl", "owns", "sub",
                 "syn", "memo", "drawing", "deferred", "want_reveal",
                 "retry", "fix_top", "rect", "version", "roles", "caret_at", "trail")

    def __init__(self):
        self.reader = self.index = self.bsrc = None
        self.lays = {}
        self.bounds = {}
        self.app = None
        self.job = self.job_kind = self.job_done = self.job_timer = None
        self.gen = 0
        self.rows_key = self.rows = None
        self.progress_t = 0.0
        self.queue = []
        self.goal = None
        self.last_kind = None
        self.last_search = None
        self.last_repl = None
        self.owns = False
        self.sub = None
        self.syn = None
        self.memo = None
        self.drawing = False
        self.deferred = []
        self.want_reveal = False
        self.retry = None
        self.fix_top = False
        self.rect = None            # [anchor column, cursor column] of a block
        self.version = -1
        self.roles = {}             # (start, end) -> roles of a visible line
        self.caret_at = None        # ((col, row), buffer version) of the last caret
        self.trail = None           # (cells, start time) of a running jump trail


class _Rows(object):
    __slots__ = ("rows", "lines", "end", "pending")

    def __init__(self):
        self.rows = []
        self.lines = []
        self.end = 0
        self.pending = False


class EditorView(Widget):
    """A text editor over a ``ByteSource`` (see the module text).

    ``EditorView(x, y, w, h, source=None, path=None, buffer=None, ...)``:
    give a source, a ``path`` to open as a ``LocalSource`` (closed by
    ``close()``), or an ``EditBuffer`` (for instance one rebuilt from a
    log). The bottom row inside the frame is the status line: line and
    column of the cursor, encoding, line ending, insert or overwrite,
    language, modified, read-only, and a message or a job's progress."""

    kind = "editorview"
    stretch = "both"
    min_wh = (12, 4)
    hint = "hint.editorview"

    PROPS = Widget.PROPS + (
        ("source", "str", None, "The ByteSource edited (its bytes are the original)."),
        ("path", "str", None, "A local file to open when no source is given."),
        ("buffer", "str", None, "An EditBuffer to show instead (e.g. replayed from a log)."),
        ("encoding", "enum:utf-8|latin-1|cp1250|cp437", None, "How bytes are decoded (None: guess)."),
        ("read_only", "bool", False, "Navigation, selection, copy and search only."),
        ("tab_size", "int", 8, "Columns between tab stops."),
        ("indent_size", "int", 4, "Columns one indent level takes."),
        ("use_tabs", "bool", None, "Tab inserts a tab (None: guess from the file)."),
        ("syntax", "str", "auto", "Language to colour: auto, a console_ui.syntax name, or None."),
        ("title", "str", None, "Caption on the top border (default: the file name)."),
        ("on_save", "callable", None, "on_save(view) for F2."),
        ("on_change", "callable", None, "on_change(view, app) after the text changed."),
    )

    #: Seconds a search, replace, count or save slice may take.
    slice_budget = 0.008
    #: First chunk size of a search.
    search_chunk = 65536
    #: The largest selection copied to the clipboard, in bytes.
    copy_limit = 8 << 20
    #: Rows one wheel step scrolls.
    wheel_rows = 3
    #: Files up to this size get their lines counted in the background
    #: when the status line needs a line number that is not known yet.
    auto_count = 64 << 20
    #: Caret in insert mode: "block" (as in overwrite mode) or "underline"
    #: (the small caret). Overwrite mode always shows the block.
    insert_caret = "block"
    #: Draw a fading trail along the straight line from where the caret was
    #: to where it lands, when a jump with no edit moves it two rows or more,
    #: or eight columns or more on its row.
    trail = False
    #: The trail from head to tail; its length is the number of glyphs.
    trail_glyphs = "\u2588\u2593\u2592\u2591\u00b7"
    #: Seconds the trail takes to run from the old caret to the new one.
    trail_time = 0.08
    #: The clock the trail is timed with.
    clock = staticmethod(time.monotonic)

    def __init__(self, x, y, w, h, source=None, path=None, buffer=None, encoding=None,
                 read_only=False, tab_size=8, indent_size=4, use_tabs=None, syntax="auto",
                 title=None, on_save=None, on_change=None, name=None, tooltip=None,
                 hidden=False):
        super().__init__(x, y, w, h, focusable=True, name=name, tooltip=tooltip,
                         hidden=hidden)
        object.__setattr__(self, "_st", _ES())
        self.buffer = None
        self.source = None
        self.path = path
        self.encoding = "utf-8"
        self.read_only = bool(read_only)
        self.tab_size = max(1, int(tab_size))
        self.indent_size = max(1, int(indent_size))
        self.use_tabs = False
        self.newline = "\n"
        self.mixed = False
        self.bom = 0
        self.syntax = None
        self.title = title
        self.on_save = on_save
        self.on_change = on_change
        self.top = 0
        self.hscroll = 0
        self.overwrite = False
        self.match = None
        self.message = None
        self._want = (encoding, use_tabs, syntax)
        if buffer is not None:
            self.set_buffer(buffer, title=title)
        elif source is not None:
            self.set_source(source, title=title)
        elif path is not None:
            self.open(path, title=title)

    # ---- opening ------------------------------------------------------------
    def open(self, path, title=None, use_mmap=True):
        """Edit the local file ``path``. False with a message when it cannot
        be opened."""
        try:
            src = LocalSource(path, use_mmap=use_mmap)
        except OSError as e:
            self.set_buffer(None)
            self.path = path
            self.title = title if title is not None else os.path.basename(path)
            self.message = i18n.t("editor.err.open", error=e.strerror or str(e))
            return False
        self.set_source(src, title=title if title is not None else os.path.basename(path))
        self.path = path
        self._st.owns = True
        self._pick_syntax()
        return True

    def set_source(self, source, title=None):
        """Edit ``source`` (its current bytes are the original)."""
        self.set_buffer(EditBuffer(source) if source is not None else None, title=title)

    def set_buffer(self, buf, title=None):
        """Show the ``EditBuffer`` ``buf`` (its cursor and undo history
        included)."""
        st = self._st
        self.cancel(quiet=True)
        if self.buffer is not None:
            self.buffer.unlisten(self._buf_changed)
            if st.bsrc is not None:
                st.bsrc.unsubscribe(st.sub)
                st.bsrc.close()
            if st.owns:
                self.buffer.original.close()
        st.owns = False
        self.buffer = buf
        self.source = buf.original if buf is not None else None
        if title is not None:
            self.title = title
        st.queue = []
        st.retry = None
        st.last_kind = None
        st.goal = None
        st.rect = None
        self.top = self.hscroll = 0
        self.match = None
        self.message = None
        if buf is None:
            st.bsrc = st.reader = st.index = None
            self._drop_syn()
            return
        enc, tabs, syn = self._want
        head = buf.original.read(0, min(65536, buf.orig_size)) if buf.orig_size else b""
        info = sniff(head if head is not PENDING else b"")
        self.encoding = enc if enc in ENCODINGS else info["encoding"]
        self.bom = info["bom"]
        self.newline = info["newline"]
        self.mixed = info["mixed"]
        self.use_tabs = info["tabs"] if tabs is None else bool(tabs)
        if info["utf16"]:
            self.read_only = True
            self.message = i18n.t("editor.utf16")
        st.bsrc = BufferSource(buf)
        if st.sub is None:
            st.sub = self._source_event
        st.bsrc.subscribe(st.sub)
        st.reader = PageCache(st.bsrc)
        st.index = LineIndex(st.reader, utf8=self.encoding == "utf-8")
        buf.listen(self._buf_changed)
        st.version = buf.version
        self._clear_caches()
        self.top = self.bom
        if buf.cursor < self.bom:
            buf._set_cur(max(buf.cursor, self.bom), max(buf.anchor, self.bom), buf.mode)
        self.syntax = None
        self._pick_syntax()
        self._reveal()

    def _pick_syntax(self):
        want = self._want[2]
        first = None
        if want == "auto" and self.buffer is not None:
            try:
                s = self.bom
                ce, _ns, _nl = self._next(s)
                first = self._lay(s, min(ce, s + 256)).text
            except _Pending:
                first = None
        try:
            lang = _pick_language(want, self.path or self.title, first)
        except Exception:  # noqa: BLE001 - a broken user definition: no colours
            lang = None
        self.set_syntax(lang)

    def set_syntax(self, name):
        """Colour as language ``name`` (a name, alias or extension known to
        ``console_ui.syntax``, or a ``Language``), as detected ("auto"), or
        not at all (None). ``syntax`` becomes the language's name (None for
        plain text). ValueError for an unknown name."""
        st = self._st
        if name == "auto":
            self._want = self._want[:2] + ("auto",)
            self._pick_syntax()
            return
        lang = None
        if name is not None:
            lang = _pick_language(name)
            if lang is None:
                raise ValueError("unknown language %r" % (name,))
        self._drop_syn()
        self.syntax = lang.name if lang is not None else None
        if lang is not None and st.index is not None:
            st.syn = _SyntaxLines(lang, st.index, st.reader, first=self.bom,
                                  encoding=self.encoding, app=st.app,
                                  on_refined=self._syn_refined)
        st.roles.clear()
        st.gen += 1

    def _drop_syn(self):
        st = self._st
        if st.syn is not None:
            st.syn.close()
            st.syn = None

    def _syn_refined(self):
        """The exact colours of lines shown from a guess arrived."""
        st = self._st
        st.roles.clear()
        st.gen += 1
        self.invalidate(st.app)

    def close(self):
        """Stop jobs, stop listening, and close the source when the editor
        opened it."""
        st = self._st
        self.cancel(quiet=True)
        if st.syn is not None:
            st.syn.close()
        if self.buffer is not None:
            self.buffer.unlisten(self._buf_changed)
            if st.bsrc is not None:
                st.bsrc.unsubscribe(st.sub)
                st.bsrc.close()
            if st.owns:
                self.buffer.original.close()
        st.owns = False

    # ---- state --------------------------------------------------------------
    @property
    def cursor(self):
        return self.buffer.cursor if self.buffer is not None else 0

    @property
    def anchor(self):
        return self.buffer.anchor if self.buffer is not None else 0

    @property
    def modified(self):
        return self.buffer is not None and self.buffer.modified

    @property
    def size(self):
        return self.buffer.size if self.buffer is not None else 0

    def selection(self):
        """``(start, end)`` of a stream selection, or None (none, or a
        column block: see ``block()``)."""
        b = self.buffer
        if b is None or b.anchor == b.cursor or b.mode == 1:
            return None
        return (min(b.anchor, b.cursor), max(b.anchor, b.cursor))

    def block(self):
        """``(first line start, last line start, col0, col1)`` of a column
        block (display columns, ``col1`` excluded), or None; PENDING while
        its lines are not at hand."""
        if not self._in_block():
            return None
        try:
            return self._block_rect()
        except _Pending:
            return PENDING

    def text(self, a, b):
        """The text of bytes [a, b) decoded (for tests and small ranges);
        PENDING while not at hand."""
        d = self.buffer.read(a, b - a)
        if d is PENDING:
            return PENDING
        return d.decode(self.encoding, "surrogateescape")

    def _clear_caches(self):
        st = self._st
        if st.reader is not None:
            st.reader.clear()
        st.lays.clear()
        st.bounds.clear()
        st.roles.clear()
        st.memo = None
        st.gen += 1

    def _buf_changed(self, pos, removed, inserted):
        st = self._st
        self._clear_caches()
        if st.syn is not None:
            st.syn.edited(pos, removed, inserted)
        self.match = None
        if pos < self.top:
            if pos + removed <= self.top:
                self.top += inserted - removed
            else:
                self.top = pos
            st.fix_top = True
        if st.job_kind == "search":
            self.cancel(quiet=True)

    def _source_event(self, src, what):
        app = self._st.app
        if app is not None:
            app.post(self._apply_source_event, src, what)
        else:
            self._apply_source_event(src, what)

    def _apply_source_event(self, src, what):
        st = self._st
        if st.bsrc is None or src is not st.bsrc:
            return
        if st.drawing:
            st.deferred.append((src, what))
            return
        st.gen += 1
        if what == "error":
            err = st.bsrc.error
            if err is not None:
                self.message = i18n.t("viewer.err." + err[0], error=err[1] or "")
        if what in ("data", "size"):
            if st.reader is not None:
                st.reader.clear()
            st.lays.clear()
            st.bounds.clear()
            st.roles.clear()
            if st.syn is not None:
                if what == "size":
                    st.syn.reset()          # the original changed under the edits
                else:
                    st.syn.kick()
            self._drain()
            retry, st.retry = st.retry, None
            if retry is not None:
                retry[0](*retry[1])
            job = st.job
            if job is not None and job.waiting:
                self._schedule_job()
            if st.want_reveal:
                st.want_reveal = False
                self._reveal()
        self.invalidate(st.app)

    # ---- settings -----------------------------------------------------------
    def set_encoding(self, encoding):
        """Read the bytes as ``encoding`` from now on (nothing is
        converted)."""
        if encoding not in ENCODINGS:
            raise ValueError("unknown encoding %r" % (encoding,))
        self.encoding = encoding
        if self._st.index is not None:
            self._st.index.utf8 = encoding == "utf-8"
        syn = self._st.syn
        if syn is not None:
            syn.encoding = encoding
            syn.reset()
        self._clear_caches()
        self._reveal()

    def cycle_encoding(self):
        i = ENCODINGS.index(self.encoding)
        self.set_encoding(ENCODINGS[(i + 1) % len(ENCODINGS)])

    def set_read_only(self, on):
        self.read_only = bool(on)

    # ---- geometry -----------------------------------------------------------
    def _inner_w(self):
        cw = self.frame_inset()[2]
        return max(1, cw if self.frame == "box" else cw - 1)

    def _vis(self):
        ch = self.frame_inset()[3]
        return max(1, ch - 1) if ch >= 2 else max(1, ch)

    # ---- reading (raise _Pending) -------------------------------------------
    def _start(self, p):
        s = self._st.index.start_of(p)
        if s is PENDING:
            raise _Pending()
        return self.bom if s < self.bom else s

    def _next(self, s):
        r = self._st.index.next_start(s)
        if r is PENDING:
            raise _Pending()
        return r

    def _line(self, p):
        """``(start, content_end, next_start, newline)`` of the line holding
        ``p``."""
        s = self._start(p)
        ce, ns, nl = self._next(s)
        return s, ce, ns, nl

    def _lay(self, s, ce):
        st = self._st
        key = (s, ce)
        lay = st.lays.get(key)
        if lay is not None:
            return lay
        data = st.reader.read(s, ce - s) if ce > s else b""
        if data is PENDING:
            raise _Pending()
        lay = layout_line(data, s, self.encoding, self.tab_size)
        if len(st.lays) > 256:
            st.lays.clear()
        st.lays[key] = lay
        return lay

    def _bounds(self, s, ce):
        """Offsets the cursor may stop at in the line [s, ce)."""
        st = self._st
        key = (s, ce)
        b = st.bounds.get(key)
        if b is None:
            lay = self._lay(s, ce)
            off = lay.off
            seen = set()
            b = []
            for c in range(len(lay.cells)):
                o = off(c)
                if o not in seen:
                    seen.add(o)
                    b.append(o)
            b.sort()
            if not b or b[-1] != ce:
                b.append(ce)
            if b[0] != s:
                b.insert(0, s)
            if len(st.bounds) > 64:
                st.bounds.clear()
            st.bounds[key] = b
        return b

    def _col(self, s, ce, off):
        """Display column of ``off`` in the line [s, ce)."""
        return self._lay(s, ce).col_of(off)

    def _off_at(self, s, ce, col):
        lay = self._lay(s, ce)
        if col >= len(lay.cells):
            return ce
        return lay.off(max(0, col))

    def _prev_pos(self, c):
        """The cursor position left of ``c`` (crossing line ends)."""
        s, ce, ns, nl = self._line(c)
        if c > s:
            b = self._bounds(s, ce)
            i = _bisect_lt(b, min(c, ce))
            return b[i] if i >= 0 else s
        if c <= self.bom:
            return c
        ps, pce, pns, pnl = self._line(c - 1)
        if pnl:
            return pce
        b = self._bounds(ps, pce)
        i = _bisect_lt(b, c)
        return b[i] if i >= 0 else ps

    def _next_pos(self, c):
        """The cursor position right of ``c``."""
        s, ce, ns, nl = self._line(c)
        if c < ce:
            b = self._bounds(s, ce)
            for o in b:
                if o > c:
                    return o
            return ce
        if nl and ns > c:
            return ns
        return c

    # ---- the screen ---------------------------------------------------------
    def _screen(self, focused=True):
        st = self._st
        buf = self.buffer
        iw, vis = self._inner_w(), self._vis()
        key = (self.top, self.hscroll, iw, vis, buf.version if buf else -1, st.gen,
               self.encoding, self.tab_size, self.match, buf.cursor if buf else 0,
               buf.anchor if buf else 0, buf.mode if buf else 0,
               tuple(st.rect) if st.rect else None, self.syntax)
        if key == st.rows_key and st.rows is not None:
            return st.rows
        out = _Rows()
        if buf is not None:
            if st.fix_top:
                try:
                    self.top = self._start(self.top)
                    st.fix_top = False
                except _Pending:
                    pass
            self._text_rows(out, iw, vis)
        st.rows_key, st.rows = key, out
        return out

    def _text_rows(self, out, iw, vis):
        buf = self.buffer
        size = buf.size
        s = self.top
        exists = True
        try:
            rect = self._block_rect() if self._in_block() else None
        except _Pending:
            rect = None
            out.pending = True
        sel = self.selection()
        while len(out.rows) < vis:
            if s > size or (s == size and not exists):
                break
            try:
                ce, ns, nl = self._next(s)
                lay = self._lay(s, ce)
                roles = self._roles(s, lay)
            except _Pending:
                out.pending = True
                break
            out.rows.append(self._paint_row(s, ce, ns, nl, lay, roles, iw, sel, rect))
            out.lines.append((s, ce, ns))
            out.end = ns
            if ns <= s:
                break
            exists = nl
            s = ns

    def _roles(self, s, lay):
        """``(fg per character, attrs per character)`` of the line's
        syntax colours, or None (plain). Kept until the text, the palette or
        the colouring changes (a cursor move does not colour again)."""
        st = self._st
        syn = st.syn
        if syn is None or not lay.text:
            return None
        key = (s, lay.base + len(lay.text))
        roles = st.roles.get(key, False)
        if roles is not False:
            return roles
        spans = syn.spans(s, lay.text)
        if spans is PENDING:
            raise _Pending()
        roles = _char_styles(len(lay.text), spans, syn.style) if spans else None
        if len(st.roles) > 512:
            st.roles.clear()
        st.roles[key] = roles
        return roles

    def _paint_row(self, s, ce, ns, nl, lay, roles, iw, sel, rect):
        h = self.hscroll
        cells = lay.cells[h:h + iw]
        n = len(cells)
        if n and cells[0] == "":
            cells[0] = " "
        if iw - n > 0:
            cells.extend(" " * (iw - n))
        plain = lay.plain and roles is None
        at = 0
        hit = None
        if sel is not None and sel[0] <= ns and sel[1] > s:
            hit = sel
        m = self.match
        mhit = m is not None and m[0] <= ce and m[1] > s
        boxed = rect is not None and rect[0] <= s <= rect[1]
        if plain and hit is None and not mhit and not boxed:
            return cells, "text", "winBg2", 0
        fg = ["text"] * iw
        bg = ["winBg2"] * iw
        cidx = lay.cidx
        if roles is not None:
            fgs, ats = roles
            at = [0] * iw
            if cidx is None:
                part = fgs[h:h + n]
                fg[:len(part)] = part
                at[:len(part)] = ats[h:h + n]
            else:
                lim = len(fgs)
                for k in range(n):
                    ci = cidx[h + k]
                    if ci < lim:
                        fg[k] = fgs[ci]
                        at[k] = ats[ci]
        if not lay.plain:
            role = lay.role
            for k in range(n):
                rr = role(h + k)
                if rr != "text":
                    fg[k] = rr
        off = lay.off
        if hit is not None or mhit:
            a, b = hit if hit is not None else m
            role_bg = "selBg"
            for k in range(n):
                o = off(h + k)
                if a <= o < b:
                    fg[k] = "selFg"
                    bg[k] = role_bg
            # the line break, when selected, shows as one cell after the text
            if hit is not None and nl and a <= ce < b:
                k = len(lay.cells) - h
                if 0 <= k < iw:
                    bg[k] = "selBg"
        if boxed:
            c0, c1 = rect[2], rect[3]
            for k in range(max(0, c0 - h), min(iw, c1 - h)):
                fg[k] = "selFg"
                bg[k] = "selBg"
        return cells, fg, bg, at

    def visible_range(self):
        """``(first, end)`` offsets shown."""
        rows = self._screen()
        return self.top, rows.end

    # ---- cursor and scrolling -----------------------------------------------
    def _reveal(self):
        """Scroll so the cursor shows (later, when a read is pending)."""
        st = self._st
        if self.buffer is None:
            return
        try:
            self._reveal_now()
            st.want_reveal = False
        except _Pending:
            st.want_reveal = True

    def _reveal_now(self):
        st = self._st
        buf = self.buffer
        c = buf.cursor
        vis = self._vis()
        iw = self._inner_w()
        if st.fix_top:
            self.top = self._start(self.top)
            st.fix_top = False
        s, ce, ns, nl = self._line(c)
        top = self.top
        if s < top:
            top = s
        elif s > top:
            x = top
            n = 0
            while x < s and n < vis:
                ce2, ns2, nl2 = self._next(x)
                if ns2 <= x:
                    break
                x = ns2
                n += 1
            if x != s or n >= vis:
                top = s
                for _ in range(vis - 1):
                    if top <= self.bom:
                        break
                    top = self._start(top - 1)
        self.top = top
        col = self._col(s, ce, c)
        if col < self.hscroll:
            self.hscroll = max(0, col - iw // 4) if col else 0
        elif col >= self.hscroll + iw:
            self.hscroll = col - iw + 1 + iw // 4

    def _move(self, c, select=False, goal=None):
        """Put the cursor at ``c``; with ``select`` keep (or start) a
        stream selection."""
        st = self._st
        buf = self.buffer
        c = max(self.bom, min(c, buf.size))
        if select:
            anchor = buf.anchor if (buf.anchor != buf.cursor and buf.mode == 0) else buf.cursor
        else:
            anchor = c
        st.rect = None
        buf.set_cursor(c, anchor, 0)
        st.last_kind = None
        if goal is not None:
            st.goal = goal

    def _in_block(self):
        buf = self.buffer
        return (buf is not None and buf.mode == 1
                and (buf.anchor != buf.cursor or self._st.rect is not None))

    def _block_nav(self, base, c):
        """A cursor key with Alt+Shift: grow the column block. Left / right
        move a column (past the end of a line too)."""
        st = self._st
        buf = self.buffer
        active = self._in_block()
        s, ce, ns, nl = self._line(c)
        here = self._col(s, ce, c)
        cur_col = st.rect[1] if active and st.rect else here
        if base in ("LEFT", "RIGHT"):
            g = max(0, cur_col + (1 if base == "RIGHT" else -1))
            new = self._off_at(s, ce, g)
        elif base in ("UP", "DOWN", "PGUP", "PGDN"):
            st.goal = cur_col
            new, _v = self._nav(base, c)
            g = cur_col
        else:
            new, _v = self._nav(base, c)
            s2, ce2, _ns, _nl = self._line(new)
            g = self._col(s2, ce2, new)
        if active:
            anchor = buf.anchor
            acol = st.rect[0] if st.rect else self._col(*self._line(anchor)[:2], anchor)
        else:
            anchor, acol = c, here
        buf.set_cursor(new, anchor, 1)
        st.rect = [acol, g]
        st.goal = g
        st.last_kind = None
        if base in ("PGUP", "PGDN"):
            self._page_scroll(base == "PGDN")

    def _goal(self, c):
        st = self._st
        if st.goal is None:
            s, ce, ns, nl = self._line(c)
            st.goal = self._col(s, ce, c)
        return st.goal

    def _nav(self, base, c):
        """``(new offset, vertical)`` for a navigation key, raising
        ``_Pending``."""
        if base == "LEFT":
            return self._prev_pos(c), False
        if base == "RIGHT":
            return self._next_pos(c), False
        if base in ("UP", "DOWN", "PGUP", "PGDN"):
            n = 1 if base in ("UP", "DOWN") else max(1, self._vis() - 1)
            up = base in ("UP", "PGUP")
            goal = self._goal(c)
            s = self._start(c)
            for _ in range(n):
                if up:
                    if s <= self.bom:
                        if base == "PGUP":
                            break
                        return c if n == 1 else s, True
                    s = self._start(s - 1)
                else:
                    ce, ns, nl = self._next(s)
                    if ns <= s or (ns >= self.buffer.size and not nl):
                        if base == "PGDN":
                            break
                        return c, True
                    s = ns
            ce, ns, nl = self._next(s)
            return self._off_at(s, ce, goal), True
        if base == "HOME":
            s, ce, ns, nl = self._line(c)
            lay = self._lay(s, ce)
            ind = len(lay.text) - len(lay.text.lstrip(" \t"))
            if ind >= len(lay.text):
                first = ce
            else:
                first = s + (ind if lay.coff is None else lay.coff[ind])
            return (s if c == first else first), False
        if base == "END":
            s, ce, ns, nl = self._line(c)
            return ce, False
        if base == "CTRL_HOME":
            return self.bom, False
        if base == "CTRL_END":
            return self.buffer.size, False
        if base in ("CTRL_LEFT", "CTRL_RIGHT"):
            s, ce, ns, nl = self._line(c)
            lay = self._lay(s, ce)
            text = lay.text
            coff = lay.coff
            ci = self._char_index(lay, s, c)
            if base == "CTRL_LEFT":
                if ci == 0:
                    return self._prev_pos(c), False
                ci = word_left(text, ci)
            else:
                if ci >= len(text):
                    return self._next_pos(c), False
                ci = word_right(text, ci)
            if ci >= len(text):
                return ce, False
            return s + (ci if coff is None else coff[ci]), False
        return None

    @staticmethod
    def _char_index(lay, s, c):
        coff = lay.coff
        rel = c - s
        if coff is None:
            return max(0, min(rel, len(lay.text)))
        lo, hi = 0, len(coff)
        while lo < hi:
            mid = (lo + hi) // 2
            if coff[mid] < rel:
                lo = mid + 1
            else:
                hi = mid
        return lo

    # ---- edits --------------------------------------------------------------
    def _can_edit(self):
        if self.buffer is None:
            return False
        if self.read_only:
            self.message = i18n.t("editor.read_only_msg")
            return False
        if self._st.job_kind == "replace":
            self.message = i18n.t("editor.busy")
            return False
        return True

    def _edit(self, pos, dellen, data, cursor=None, anchor=None, mode=0, kind=None):
        st = self._st
        new_group = not (kind is not None and kind == st.last_kind)
        self.buffer.edit(pos, dellen, data, cursor=cursor, anchor=anchor, mode=mode,
                         new_group=new_group)
        st.last_kind = kind
        if mode == 0:
            st.rect = None

    def _multi(self, spans, data, cursor=None, anchor=None, mode=0):
        st = self._st
        self.buffer.replace_many(spans, data, cursor=cursor, anchor=anchor, mode=mode,
                                 new_group=True)
        st.last_kind = None

    def _encode(self, text):
        """``text`` in the file's encoding, or None (with a message)."""
        try:
            return text.encode(self.encoding)
        except UnicodeEncodeError:
            self.message = i18n.t("editor.cannot_encode",
                                  encoding=_ENC_NAMES.get(self.encoding, self.encoding))
            return None

    def _norm_newlines(self, text):
        return text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", self.newline)

    def insert_text(self, text, kind=None):
        """Insert ``text`` (a str; line breaks become the file's) at the
        cursor, replacing a selection. False when refused."""
        if not self._can_edit():
            return False
        data = self._encode(self._norm_newlines(text))
        if data is None:
            return False
        buf = self.buffer
        if self._in_block():
            return self._block_type(data)
        a, b = self.selection() or (buf.cursor, buf.cursor)
        if a == b and self.overwrite and kind == "type":
            s, ce, ns, nl = self._line(a)
            if a < ce:
                b = self._next_pos(a)
        self._edit(a, b - a, data, kind=kind if a == b or kind == "type" else None)
        self._st.goal = None
        return True

    def _type(self, ch):
        if not self._can_edit():
            return False
        st = self._st
        kind = "type"
        if self.selection() is not None:
            st.last_kind = None
        return self.insert_text(ch, kind=kind)

    def _enter(self):
        if not self._can_edit():
            return False
        buf = self.buffer
        a, b = self.selection() or (buf.cursor, buf.cursor)
        s, ce, ns, nl = self._line(a)
        lay = self._lay(s, ce)
        text = lay.text
        ind = text[:len(text) - len(text.lstrip(" \t"))]
        ci = self._char_index(lay, s, a)
        ind = ind[:ci]
        data = self._encode(self.newline + ind)
        if data is None:
            return False
        self._edit(a, b - a, data, kind=None)
        self._st.goal = None
        return True

    def _backspace(self):
        if not self._can_edit():
            return False
        buf = self.buffer
        if self._in_block():
            return self._block_delete(back=True)
        sel = self.selection()
        if sel is not None:
            self._edit(sel[0], sel[1] - sel[0], b"")
            return True
        c = buf.cursor
        if c <= self.bom:
            return False
        p = self._prev_pos(c)
        if not self.use_tabs:
            s, ce, ns, nl = self._line(c)
            if s < c <= ce:
                lay = self._lay(s, ce)
                ci = self._char_index(lay, s, c)
                head = lay.text[:ci]
                if head and head.strip(" ") == "" and "\t" not in head:
                    k = len(head) % self.indent_size or self.indent_size
                    p = c - min(k, len(head))
        self._edit(p, c - p, b"", cursor=p, kind="back")
        self._st.goal = None
        return True

    def _delete(self):
        if not self._can_edit():
            return False
        buf = self.buffer
        if self._in_block():
            return self._block_delete(back=False)
        sel = self.selection()
        if sel is not None:
            self._edit(sel[0], sel[1] - sel[0], b"")
            return True
        c = buf.cursor
        n = self._next_pos(c)
        if n <= c:
            return False
        self._edit(c, n - c, b"", cursor=c, kind="del")
        self._st.goal = None
        return True

    def _sel_lines(self):
        """Line starts of the lines a selection (or the cursor) covers."""
        buf = self.buffer
        a, b = self.selection() or (buf.cursor, buf.cursor)
        s = self._start(a)
        out = []
        while True:
            out.append(s)
            ce, ns, nl = self._next(s)
            if ns <= s or ns >= b or not nl and ns >= buf.size:
                break
            s = ns
        return out

    def _tab(self):
        if not self._can_edit():
            return False
        buf = self.buffer
        unit = "\t" if self.use_tabs else None
        sel = self.selection()
        if sel is not None:
            s0 = self._start(sel[0])
            s1 = self._start(sel[1] - 1) if sel[1] > sel[0] else s0
            if s1 > s0:
                return self._indent(+1)
        c = buf.cursor
        if unit is None:
            s, ce, ns, nl = self._line(c)
            col = self._col(s, ce, c)
            unit = " " * (self.indent_size - col % self.indent_size)
        return self.insert_text(unit, kind=None)

    def _indent(self, d):
        """Indent (``d`` > 0) or unindent the lines of the selection."""
        if not self._can_edit():
            return False
        buf = self.buffer
        starts = self._sel_lines()
        unit = b"\t" if self.use_tabs else b" " * self.indent_size
        spans = []
        if d > 0:
            for s in starts:
                ce, ns, nl = self._next(s)
                if ce > s:
                    spans += [s, 0]
            data = unit
        else:
            for s in starts:
                ce, ns, nl = self._next(s)
                head = self._st.reader.read(s, min(ce - s, self.indent_size))
                if head is PENDING:
                    raise _Pending()
                if head[:1] == b"\t":
                    spans += [s, 1]
                else:
                    k = len(head) - len(head.lstrip(b" "))
                    if k:
                        spans += [s, k]
            data = b""
        if not spans:
            return False
        c, a = buf.cursor, buf.anchor
        nc = _shift(c, spans, len(data))
        na = _shift(a, spans, len(data))
        self._multi(spans, data, cursor=nc, anchor=na, mode=0)
        return True

    # ---- column blocks ------------------------------------------------------
    def _block_rect(self):
        """``(first line start, last line start, col0, col1)`` of the
        column block."""
        buf = self.buffer
        sa, cea, _n, _l = self._line(buf.anchor)
        sc, cec, _n2, _l2 = self._line(buf.cursor)
        rect = self._st.rect
        if rect:
            ca, cc = rect
        else:
            ca = self._col(sa, cea, buf.anchor)
            cc = self._col(sc, cec, buf.cursor)
        return (min(sa, sc), max(sa, sc), min(ca, cc), max(ca, cc))

    def _block_lines(self, rect):
        """``[(start, content_end, off at col0, off at col1, cells)]`` of
        the lines of ``rect``."""
        l0, l1, c0, c1 = rect
        out = []
        s = l0
        while True:
            ce, ns, nl = self._next(s)
            lay = self._lay(s, ce)
            out.append((s, ce, self._off_at(s, ce, c0), self._off_at(s, ce, c1),
                        len(lay.cells)))
            if s >= l1 or ns <= s:
                break
            s = ns
        return out

    def _block_text(self):
        parts = []
        for s, ce, a, b, n in self._block_lines(self._block_rect()):
            d = self._st.reader.read(a, b - a) if b > a else b""
            if d is PENDING:
                raise _Pending()
            parts.append(d.decode(self.encoding, "surrogateescape"))
        return "\n".join(parts)

    def _block_edit(self, data, rect=None):
        """Replace the block on each of its lines with ``data`` (b""
        deletes; a line too short to reach the block gets no insert)."""
        st = self._st
        buf = self.buffer
        rect = rect or self._block_rect()
        l0, l1, c0, c1 = rect
        lines = self._block_lines(rect)
        spans = []
        for s, ce, a, b, n in lines:
            if data and n < c0:
                continue
            if b > a or data:
                spans += [a, b - a]
        if not spans:
            return False

        def corner(line):
            s, ce, a, b, n = line
            if data and n < c0:
                return _after_span(ce, spans, len(data))
            return _after_span(a, spans, len(data))

        pf, pl = corner(lines[0]), corner(lines[-1])
        if self._start(buf.anchor) == l0:
            cur, anc = pl, pf
        else:
            cur, anc = pf, pl
        w = display_width(data.decode(self.encoding, "surrogateescape")) if data else 0
        self._multi(spans, data, cursor=cur, anchor=anc, mode=1)
        st.rect = [c0 + w, c0 + w]
        st.goal = c0 + w
        return True

    def _block_type(self, data):
        if b"\n" in data or b"\r" in data:
            self._st.rect = None
            self.buffer.set_cursor(self.buffer.cursor)
            return self.insert_text(data.decode(self.encoding, "surrogateescape"))
        return self._block_edit(data)

    def _block_delete(self, back=False):
        """Delete the block; a zero-width block deletes the column left
        (Backspace) or right (Delete) of it on every line."""
        l0, l1, c0, c1 = self._block_rect()
        if c1 == c0:
            if back:
                if c0 == 0:
                    return False
                c0 -= 1
            else:
                c1 += 1
        return self._block_edit(b"", (l0, l1, c0, c1))

    # ---- clipboard ----------------------------------------------------------
    def copy_text(self):
        """The selection as text (stream or column block), also put on the
        editor's clipboard; "" when nothing is selected or the selection is
        larger than ``copy_limit``."""
        buf = self.buffer
        if buf is None or (buf.anchor == buf.cursor and not self._in_block()):
            return ""
        try:
            if buf.mode == 1:
                text = self._block_text()
                block = True
            else:
                a, b = self.selection()
                if b - a > self.copy_limit:
                    self.message = i18n.t("editor.too_big", size=_num(b - a))
                    return ""
                d = buf.read(a, b - a)
                if d is PENDING:
                    self.message = i18n.t("editor.loading")
                    return ""
                text = d.decode(self.encoding, "surrogateescape")
                block = False
        except _Pending:
            self.message = i18n.t("editor.loading")
            return ""
        _CLIP["text"] = text
        _CLIP["block"] = block
        return text

    def copy(self, app=None):
        """Copy the selection to the editor's clipboard and, with an app,
        to the terminal's (OSC 52)."""
        text = self.copy_text()
        app = app or self._st.app
        if text and app is not None:
            app.copy(text)
        return bool(text)

    def cut(self, app=None):
        if not self._can_edit():
            return False
        if not self.copy(app):
            return False
        if self.buffer.mode == 1:
            return self._block_delete()
        a, b = self.selection()
        self._edit(a, b - a, b"")
        return True

    def paste(self):
        """Insert the editor's clipboard (a block as a block)."""
        text = _CLIP["text"]
        if not text or not self._can_edit():
            return False
        if _CLIP["block"]:
            return self._paste_block(text)
        return self.insert_text(text)

    def _paste_block(self, text):
        """Paste rows as a block at the cursor's column on the lines from
        the cursor's down (short lines padded with spaces, new lines added
        at the end when the text runs out of lines)."""
        buf = self.buffer
        rows = text.split("\n")
        c = buf.cursor
        s, ce, ns, nl = self._line(c)
        col = self._col(s, ce, c)
        spans, datas, extra = [], [], []
        line = s
        nlb = self._encode(self.newline)
        for r in rows:
            enc = self._encode(r)
            if enc is None:
                return False
            if line is None:
                extra.append(nlb + b" " * col + enc)
                continue
            lce, lns, lnl = self._next(line)
            n = len(self._lay(line, lce).cells)
            if n >= col:
                spans += [self._off_at(line, lce, col), 0]
                datas.append(enc)
            else:
                spans += [lce, 0]
                datas.append(b" " * (col - n) + enc)
            line = lns if lnl else None
        if extra:
            tail = b"".join(extra)
            if spans and spans[-2] == buf.size:
                datas[-1] = datas[-1] + tail
            else:
                spans += [buf.size, 0]
                datas.append(tail)
        self._multi(spans, datas, cursor=c, anchor=c, mode=0)
        return True

    def on_paste(self, text, app):
        """A bracketed paste: insert it (one undo step)."""
        if app is not None:
            self._st.app = app
        if self.buffer is None:
            return False
        if self.read_only:
            self.message = i18n.t("editor.read_only_msg")
            return True
        st = self._st
        st.last_kind = None
        try:
            self.insert_text(str(text))
        except _Pending:
            return True
        self._after(app)
        return True

    def select_all(self):
        buf = self.buffer
        buf.set_cursor(buf.size, self.bom, 0)
        self._st.rect = None

    # ---- undo ---------------------------------------------------------------
    def undo(self):
        if not self._can_edit():
            return False
        ok = self.buffer.undo()
        self._st.last_kind = None
        self._st.goal = None
        self._st.rect = None
        return ok

    def redo(self):
        if not self._can_edit():
            return False
        ok = self.buffer.redo()
        self._st.last_kind = None
        self._st.goal = None
        self._st.rect = None
        return ok

    # ---- keys ---------------------------------------------------------------
    def capture(self, app, key):
        """``App.key_capture`` that gives the editor Tab and Shift+Tab while
        it has focus (the app would move the focus). Other keys go on."""
        if self.hidden or app.focused() is not self or key not in ("TAB", "BACKTAB"):
            return key
        return None if self.on_key(key, app) else key

    def _takes(self, key):
        base, _shift_ = split_shift(key)
        if base.startswith("ALT_") and base[4:] in _NAV:
            return True
        if base in _NAV:
            return True
        if key in _EDIT_KEYS or key in _OTHER_KEYS:
            return True
        return len(key) == 1 and key.isprintable()

    def on_key(self, key, app):
        st = self._st
        if app is not None:
            st.app = app
        if not isinstance(key, str) or self.buffer is None:
            return False
        if key == "ESCAPE":
            if self.cancel():
                return True
            if st.queue:
                st.queue = []
                return True
            buf = self.buffer
            if buf.anchor != buf.cursor or st.rect is not None:
                st.rect = None
                buf.set_cursor(buf.cursor)
                self.invalidate(app)
                return True
            return False
        if not self._takes(key):
            return False
        if st.queue:
            st.queue.append(key)
            return True
        self.message = None
        try:
            self._key(key, app)
        except _Pending:
            st.queue.append(key)
        self._after(app)
        return True

    def _after(self, app=None):
        st = self._st
        buf = self.buffer
        self._reveal()
        if buf is not None and buf.version != st.version:
            st.version = buf.version
            if self.on_change is not None:
                self.on_change(self, app or st.app)
        self.invalidate(app or st.app)

    def _drain(self):
        """Run keys that waited for a pending read, in order."""
        st = self._st
        while st.queue:
            key = st.queue[0]
            try:
                self._key(key, st.app)
            except _Pending:
                break
            st.queue.pop(0)
        self._after()

    def _key(self, key, app):
        st = self._st
        buf = self.buffer
        base, shift = split_shift(key)
        column = False
        if base.startswith("ALT_") and base[4:] in _NAV:
            base, shift, column = base[4:], True, True
        if base in _NAV:
            c = buf.cursor
            if column:
                self._block_nav(base, c)
                return
            sel = self.selection()
            if not shift and sel is not None and base in ("LEFT", "RIGHT"):
                # an arrow on a selection goes to its edge
                self._move(sel[0] if base == "LEFT" else sel[1])
                st.goal = None
                return
            new, vertical = self._nav(base, c)
            goal = st.goal if vertical else None
            self._move(new, select=shift)
            st.goal = goal
            if base in ("PGUP", "PGDN"):
                self._page_scroll(base == "PGDN")
            return
        if key == "ENTER":
            self._enter()
        elif key == "BACKSPACE":
            self._backspace()
        elif key == "DELETE":
            self._delete()
        elif key == "TAB":
            self._tab()
        elif key == "BACKTAB":
            self._indent(-1)
        elif key == "CTRL_Z":
            self.undo()
        elif key in ("CTRL_Y", "CTRL_SHIFT_Z"):
            self.redo()
        elif key in ("CTRL_X", "SHIFT_DELETE"):
            self.cut(app)
        elif key in ("CTRL_V", "SHIFT_INSERT"):
            self.paste()
        elif key == "CTRL_INSERT":
            self.copy(app)
        elif key == "CTRL_A":
            self.select_all()
        elif key == "INSERT":
            self.overwrite = not self.overwrite
        elif key in ("F7", "CTRL_F"):
            self.prompt_search(app)
        elif key == "SHIFT_F7":
            self.find_next()
        elif key == "ALT_F7":
            self.find_prev()
        elif key in ("CTRL_F7", "CTRL_R"):
            self.prompt_replace(app)
        elif key in ("ALT_F8", "CTRL_G"):
            self.prompt_goto(app)
        elif key == "F2":
            if self.on_save is not None:
                self.on_save(self)
            else:
                self.message = i18n.t("editor.no_save")
        elif key == "F8":
            self.cycle_encoding()
        elif len(key) == 1 and key.isprintable():
            self._type(key)

    def _page_scroll(self, down):
        """PgUp / PgDn also move the view by a page."""
        vis = self._vis()
        try:
            if down:
                for _ in range(max(1, vis - 1)):
                    ce, ns, nl = self._next(self.top)
                    if ns <= self.top or ns >= self.buffer.size:
                        break
                    self.top = ns
            else:
                for _ in range(max(1, vis - 1)):
                    if self.top <= self.bom:
                        break
                    self.top = self._start(self.top - 1)
        except _Pending:
            pass

    # ---- mouse --------------------------------------------------------------
    def _cell_to_off(self, lx, ly):
        rows = self._screen()
        dx, dy, cw, ch = self.frame_inset()
        r = ly - dy
        col = max(0, lx - dx) + self.hscroll
        if r < 0:
            return None
        try:
            if r >= len(rows.lines):
                if rows.lines and not rows.pending:
                    return self.buffer.size, None
                return None
            s, ce, ns = rows.lines[r]
            return self._off_at(s, ce, col), col
        except _Pending:
            return None

    def on_click(self, app, lx, ly, btn=0):
        if app is not None:
            self._st.app = app
        if self.buffer is None:
            return
        sx, sy, sh = self.scrollbar_span()
        if self.x + lx == sx and sh > 2:
            k = self.y + ly - sy
            if 0 < k < sh - 1:
                self.goto_percent(100.0 * (k - 1) / max(1, sh - 3))
            return
        got = self._cell_to_off(lx, ly)
        if got is None:
            return
        off, col = got
        self._move(off, goal=col)
        self.invalidate(app)

    def on_drag(self, app, lx, ly):
        got = self._cell_to_off(lx, ly)
        if got is None:
            return
        off, col = got
        buf = self.buffer
        anchor = buf.anchor
        buf.set_cursor(max(self.bom, off), anchor, 0)
        self._st.goal = col
        self._reveal()
        self.invalidate(app)

    def on_wheel(self, d, app):
        if app is not None:
            self._st.app = app
        if self.buffer is None:
            return False
        try:
            for _ in range(self.wheel_rows):
                if d > 0:
                    ce, ns, nl = self._next(self.top)
                    if ns <= self.top or ns >= self.buffer.size:
                        break
                    self.top = ns
                else:
                    if self.top <= self.bom:
                        break
                    self.top = self._start(self.top - 1)
        except _Pending:
            pass
        return True

    # ---- jobs ---------------------------------------------------------------
    @property
    def busy(self):
        """"search", "replace", "count", "save" while one runs, else None."""
        return self._st.job_kind if self._st.job is not None else None

    @property
    def progress(self):
        job = self._st.job
        return job.progress if job is not None else None

    def _start_job(self, job, kind, done):
        st = self._st
        self.cancel(quiet=True)
        st.job, st.job_kind, st.job_done = job, kind, done
        if job.done:
            self._finish_job()
            return
        self._schedule_job()

    def _schedule_job(self):
        st = self._st
        job = st.job
        if job is None or st.job_timer is not None:
            return
        if st.app is None:
            while not job.step(1.0):
                if job.waiting:
                    return
            self._finish_job()
            return
        st.job_timer = st.app.call_later(0, self._job_tick)

    def _job_tick(self):
        st = self._st
        st.job_timer = None
        job = st.job
        if job is None:
            return
        if job.step(self.slice_budget):
            self._finish_job()
            return
        if not job.waiting:
            self._schedule_job()
        now = time.monotonic()
        if now - st.progress_t >= 0.1:
            st.progress_t = now
            self.invalidate(st.app)

    def _finish_job(self):
        st = self._st
        job, done = st.job, st.job_done
        st.job = st.job_kind = st.job_done = None
        if st.job_timer is not None:
            st.job_timer.cancel()
            st.job_timer = None
        st.gen += 1
        if done is not None:
            done(job)
        self._after()

    def cancel(self, quiet=False):
        """Stop a running search, replace, count or save. True when one was
        running (a cancelled replace-all changed nothing)."""
        st = self._st
        job = st.job
        if job is None:
            return False
        job.cancel()
        st.job = st.job_kind = st.job_done = None
        if st.job_timer is not None:
            st.job_timer.cancel()
            st.job_timer = None
        if not quiet:
            self.message = i18n.t("editor.cancelled")
        self.invalidate(st.app)
        return True

    # ---- search and replace -------------------------------------------------
    _compile = FileViewer._compile

    def search(self, query, mode="text", backwards=False, ignore_case=False, on_done=None):
        """Look for ``query`` ("text", "hex" or "regex") from the cursor;
        the match is selected. Runs in slices; ``on_done(view, found)``
        afterwards. False (with a message) when the query is not valid."""
        if self.buffer is None:
            return False
        try:
            needle, rx = self._compile(query, mode, ignore_case)
        except ValueError as e:
            self.message = str(e)
            return False
        self._st.last_search = (query, mode, ignore_case, needle, rx, on_done)
        return self._run_search(backwards)

    def find_next(self):
        return self._st.last_search is not None and self._run_search(False)

    def find_prev(self):
        return self._st.last_search is not None and self._run_search(True)

    def _run_search(self, backwards, then=None):
        st = self._st
        query, mode, _ic, needle, rx, on_done = st.last_search
        buf = self.buffer
        sel = self.selection()
        if backwards:
            start = sel[0] if sel else buf.cursor
        else:
            start = sel[1] if sel else buf.cursor
        job = Searcher(st.bsrc, needle=needle, regex=rx, start=start, backwards=backwards,
                       chunk=self.search_chunk)

        def done(job):
            if job.cancelled:
                return
            if job.found is not None:
                a, b = job.found
                buf.set_cursor(b, a, 0)
                st.goal = None
                st.last_kind = None
                self.match = None
            elif job.error is not None:
                self.message = i18n.t("viewer.too_slow", what=query)
            else:
                self.message = i18n.t("editor.not_found", what=query)
            if then is not None:
                then(job.found)
            if on_done is not None:
                on_done(self, job.found)

        self._start_job(job, "search", done)
        return True

    def _repl_bytes(self, repl, mode):
        data = self._encode(self._norm_newlines(repl))
        return data

    def _repl_wrong(self, repl, mode, rx):
        """True, with a message, when ``repl`` cannot replace a match of the
        regex ``rx``: it names a group ``rx`` does not have, say."""
        if mode != "regex":
            return False
        from .searchbox import replacement_error
        wrong = replacement_error(self._norm_newlines(repl), rx, self.encoding)
        if wrong is None:
            return False
        text, at = wrong
        self.message = i18n.t("editor.not_replaced", error=text if at is None else i18n.t(
            "viewer.regex.at", error=text, n=at + 1))
        return True

    def replace_all(self, query, repl, mode="text", ignore_case=False, on_done=None):
        """Replace every match of ``query`` with ``repl`` (for a regex,
        ``\\1`` and ``\\g<name>`` are expanded) in slices, as one undo group.
        ``on_done(view, count)`` afterwards. False when refused. A regex
        that takes too long for the text (``bytesource.REGEX_SECONDS``)
        ends it with a message and nothing replaced; a ``repl`` that is
        wrong for the regex is refused before it starts."""
        if not self._can_edit():
            return False
        try:
            needle, rx = self._compile(query, mode, ignore_case)
        except ValueError as e:
            self.message = str(e)
            return False
        data = self._repl_bytes(repl, mode)
        if data is None or self._repl_wrong(repl, mode, rx):
            return False
        st = self._st
        st.last_search = (query, mode, ignore_case, needle, rx, None)
        st.last_repl = repl
        try:
            job = ReplaceAllJob(self.buffer, needle=needle, regex=rx, repl=data,
                                template=mode == "regex", start=self.bom,
                                chunk=max(self.search_chunk, 65536))
        except (ValueError, re.error) as e:
            self.message = str(e)
            return False

        def done(job):
            if job.error:
                self.message = (i18n.t("viewer.too_slow", what=query) if job.error == "slow"
                                else i18n.t("editor.not_replaced", error=job.reason)
                                if job.error == "failed"
                                else i18n.t("editor.replace_changed"))
                n = 0
            else:
                n = job.count
                self.message = (i18n.t("editor.replaced", n=_num(n)) if n
                                else i18n.t("editor.not_found", what=query))
            st.last_kind = None
            st.goal = None
            if on_done is not None:
                on_done(self, n)

        self._start_job(job, "replace", done)
        return True

    def replace_next(self, query=None, repl=None, mode="text", ignore_case=False):
        """Replace the selected match (if the selection is one) and select
        the next match. False, with a message and nothing replaced, when
        a regex takes too long for the selected text or ``repl`` is wrong
        for it."""
        st = self._st
        if query is not None:
            try:
                needle, rx = self._compile(query, mode, ignore_case)
            except ValueError as e:
                self.message = str(e)
                return False
            st.last_search = (query, mode, ignore_case, needle, rx, None)
            st.last_repl = repl if repl is not None else ""
        if st.last_search is None or not self._can_edit():
            return False
        q, mode, ic, needle, rx, _d = st.last_search
        if self._repl_wrong(st.last_repl or "", mode, rx):
            return False
        sel = self.selection()
        if sel is not None:
            d = self.buffer.read(sel[0], sel[1] - sel[0])
            if d is PENDING:
                self.message = i18n.t("editor.loading")
                return False
            new = None
            if needle is not None and d == needle:
                new = self._repl_bytes(st.last_repl or "", mode)
            elif rx is not None:
                try:
                    m = _timelimit.run(lambda: rx.fullmatch(d), bytesource.REGEX_SECONDS)
                except _timelimit.TooSlow:
                    self.message = i18n.t("viewer.too_slow", what=q)
                    return False
                if m is not None:
                    tmpl = self._repl_bytes(st.last_repl or "", mode)
                    if tmpl is not None:
                        new = m.expand(tmpl) if mode == "regex" else tmpl
            if new is not None:
                self._edit(sel[0], sel[1] - sel[0], new)
        return self._run_search(False)

    # ---- go to --------------------------------------------------------------
    def goto_offset(self, off, col=None):
        """Put the cursor at byte ``off`` (at the start of a character)."""
        if self.buffer is None:
            return False
        off = max(self.bom, min(int(off), self.size))
        try:
            s, ce, ns, nl = self._line(off)
            if col is not None:
                off = self._off_at(s, ce, max(0, int(col)))
            elif off > ce:
                off = ce
            else:
                b = self._bounds(s, ce)
                i = _bisect_lt(b, off + 1)
                off = b[i] if i >= 0 else s
        except _Pending:
            self._st.retry = (self.goto_offset, (off, col))
            return False
        self._move(off)
        self._st.goal = None
        self._after()
        return True

    def goto_percent(self, pct):
        pct = max(0.0, min(100.0, float(pct)))
        return self.goto_offset(int(self.size * pct / 100.0))

    def goto_line(self, n, col=None, on_done=None, _counted=False):
        """Put the cursor on line ``n`` (1-based; column ``col``, 0-based
        display column). In a huge file the lines are counted first, in
        slices. ``on_done(view)`` afterwards."""
        if self.buffer is None:
            return False
        off = self.buffer.line_start(n)
        if off is UNCOUNTED:
            if _counted:
                return False
            job = self.buffer.count_job()

            def done(job):
                if not job.cancelled:
                    self.goto_line(n, col, on_done, True)

            self._start_job(job, "count", done)
            return True
        if off is PENDING:
            self._st.retry = (self.goto_line, (n, col, on_done))
            return False
        self.goto_offset(off, col=col if col is not None else 0)
        if on_done is not None:
            on_done(self)
        return True

    def goto(self, text):
        """Go where ``text`` says: ``"120"``, ``"120:8"``, ``"50%"``,
        ``"0x1F00"`` or ``"@8000"``."""
        s = str(text).strip().replace("_", "")
        try:
            if s.endswith("%"):
                return self.goto_percent(float(s[:-1]))
            if s[:2].lower() == "0x":
                return self.goto_offset(int(s[2:], 16))
            if s.startswith("@"):
                return self.goto_offset(int(s[1:], 0))
            if ":" in s:
                ln, co = s.split(":", 1)
                return self.goto_line(int(ln), col=max(0, int(co) - 1))
            return self.goto_line(int(s))
        except ValueError:
            self.message = i18n.t("editor.bad_goto", what=s)
            return False

    # ---- saving -------------------------------------------------------------
    def save(self, sink, on_done=None):
        """Stream the text to ``sink`` (see the module text) in slices;
        afterwards the buffer is marked saved and ``on_done(view, job)`` is
        called (``job.error`` set when a write failed)."""
        if self.buffer is None:
            return False
        job = self.buffer.save_job(sink)
        buf = self.buffer

        def done(job):
            if job.cancelled:
                return
            if job.error is not None:
                self.message = i18n.t("editor.save_failed", error=getattr(
                    job.error, "strerror", None) or str(job.error))
            else:
                buf.mark_saved(job.gid)
                self.message = i18n.t("editor.saved", size=_num(job.written))
            if on_done is not None:
                on_done(self, job)

        self._start_job(job, "save", done)
        return True

    def save_path(self, path=None, on_done=None):
        """Save to the local file ``path`` (default: the file opened)."""
        path = path or self.path
        if not path:
            self.message = i18n.t("editor.no_save")
            return False
        try:
            sink = FileSink(path)
        except OSError as e:
            self.message = i18n.t("editor.save_failed", error=e.strerror or str(e))
            return False
        return self.save(sink, on_done=on_done)

    # ---- prompts ------------------------------------------------------------
    def _prev_query(self):
        ls = self._st.last_search
        if ls is None:
            return ""
        q, mode = ls[0], ls[1]
        return {"hex": "hex:", "regex": "re:"}.get(mode, "") + (q if isinstance(q, str) else "")

    @staticmethod
    def _parse_query(text):
        if text.startswith("hex:"):
            return "hex", text[4:]
        if text.startswith("re:"):
            return "regex", text[3:]
        return "text", text

    def prompt_search(self, app, backwards=False):
        """Ask for a search: text, ``hex:de ad`` or ``re:pattern``."""
        if app is None:
            return
        from .searchbox import search_box
        text = search_box(app, i18n.t("editor.search.title"), i18n.t("viewer.search.prompt"),
                          value=self._prev_query(), encoding=self.encoding)
        if not text:
            return
        mode, q = self._parse_query(text)
        self.search(q, mode=mode, backwards=backwards)

    def prompt_replace(self, app):
        """Ask what to replace, with what, and how (all, or step by step)."""
        if app is None or not self._can_edit():
            return
        from .searchbox import replace_box, search_box
        text = search_box(app, i18n.t("editor.replace.title"), i18n.t("viewer.search.prompt"),
                          value=self._prev_query(), encoding=self.encoding)
        if not text:
            return
        mode, q = self._parse_query(text)
        title, ask = i18n.t("editor.replace.title"), i18n.t("editor.replace.with")
        last = self._st.last_repl or ""
        if mode == "regex":
            try:
                rx = self._compile(q, mode, False)[1]
            except ValueError as e:         # one too long for the box to check
                self.message = str(e)
                return
            repl = replace_box(app, title, ask, rx, value=last, encoding=self.encoding)
        else:
            repl = app.input_box(title, ask, value=last)
        if repl is None:
            return
        how = app.choose(i18n.t("editor.replace.title"),
                         [i18n.t("editor.replace.all"), i18n.t("editor.replace.next")])
        if how == 0:
            self.replace_all(q, repl, mode=mode)
        elif how == 1:
            self.replace_next(q, repl, mode=mode)

    def prompt_goto(self, app):
        if app is None:
            return
        text = app.input_box(i18n.t("editor.goto.title"), i18n.t("editor.goto.prompt"))
        if text:
            self.goto(text)

    # ---- status -------------------------------------------------------------
    def position(self):
        """``(line, column)`` of the cursor, 1-based; ``line`` is None while
        the lines up to it are not counted, ``column`` None while its line
        is not at hand."""
        st = self._st
        buf = self.buffer
        if buf is None:
            return (1, 1)
        key = (buf.version, buf.cursor, self.encoding, self.tab_size)
        if st.memo is not None and st.memo[0] == key:
            return st.memo[1]
        ln = buf.line_of(buf.cursor)
        line = ln if isinstance(ln, int) and ln is not UNCOUNTED else None
        if (ln is UNCOUNTED and st.job is None and st.app is not None
                and buf.size <= self.auto_count):
            self._start_job(buf.count_job(), "count", None)
        try:
            s, ce, ns, nl = self._line(buf.cursor)
            col = self._col(s, ce, buf.cursor) + 1
        except _Pending:
            col = None
        res = (line, col)
        if line is not None and col is not None:
            st.memo = (key, res)
        return res

    def cursor_row(self):
        """The row of the cursor inside the text area (0 is its top row),
        or None while the cursor is not on screen or not laid out yet."""
        buf = self.buffer
        if buf is None:
            return None
        c = buf.cursor
        try:
            rows = self._screen()
        except _Pending:
            return None
        for r, (s, ce, _ns) in enumerate(rows.lines):
            if s <= c <= ce:
                return r
        return None

    def status_text(self):
        st = self._st
        line, col = self.position()
        nl = ("editor.nl.mixed" if self.mixed else
              "editor.nl.crlf" if self.newline == "\r\n" else "editor.nl.lf")
        parts = [i18n.t("editor.status", line=_num(line) if line is not None else "?",
                        col=col if col is not None else "?",
                        encoding=_ENC_NAMES.get(self.encoding, self.encoding),
                        newline=i18n.t(nl))]
        parts.append(i18n.t("editor.ovr" if self.overwrite else "editor.ins"))
        if self.syntax:
            parts.append(self.syntax)
        if self.modified:
            parts.append(i18n.t("editor.modified"))
        if self.read_only:
            parts.append(i18n.t("editor.read_only"))
        left = "  ".join(parts)
        job = st.job
        if job is not None:
            key = {"search": "editor.searching", "replace": "editor.replacing",
                   "count": "editor.counting", "save": "editor.saving"}[st.job_kind]
            right = i18n.t(key, percent=int(job.progress * 100))
        elif st.queue or (st.rows is not None and st.rows.pending):
            right = i18n.t("editor.loading")
        else:
            right = self.message or ""
        return left, right

    # ---- draw ---------------------------------------------------------------
    @property
    def animating(self):
        """True while a jump trail is running (``App`` repaints then)."""
        return self._st.trail is not None

    def draw(self, scr, t, app, focused):
        st = self._st
        if app is not None:
            st.app = app
        syn = st.syn
        if syn is not None:
            syn.set_app(st.app)
            if syn.set_palette(getattr(st.app, "palette", None)):
                st.roles.clear()
                st.gen += 1
            syn.tick()
        st.drawing = True
        try:
            self._draw(scr, focused, t=t)
        finally:
            st.drawing = False
        while st.deferred:
            src, what = st.deferred.pop(0)
            if st.app is not None:
                st.app.post(self._apply_source_event, src, what)
            else:
                self._apply_source_event(src, what)

    def _draw(self, scr, focused, t=None):
        br = "accent" if focused else "border"
        self.draw_frame(scr, self.title, br, "winBg2", "single")
        dx, dy, cw, ch = self.frame_inset()
        cx, cy = self.x + dx, self.y + dy
        if cw <= 0 or ch <= 0:
            return
        iw, vis = self._inner_w(), self._vis()
        rows = self._screen(focused)
        for r in range(vis):
            if r < len(rows.rows):
                cells, fg, bg, at = rows.rows[r]
                scr.cells(cx, cy + r, cells, fg, bg, at)
            else:
                scr.fill(cx, cy + r, iw, 1, " ", "text", "winBg2")
        buf = self.buffer
        if focused and buf is not None:
            c = buf.cursor
            at = None
            for r, (s, ce, ns) in enumerate(rows.lines):
                if s <= c <= ce:
                    try:
                        lay = self._lay(s, ce)
                        col = lay.col_of(c) - self.hscroll
                    except _Pending:
                        break
                    if 0 <= col < iw:
                        at = (col, r)
                    break
            self._draw_trail(scr, cx, cy, iw, vis, at, buf.version)
            if at is not None:
                col, r = at
                cells, _fg, bgs = rows.rows[r][:3]
                chh = cells[col] if col < len(cells) and cells[col] else " "
                if self.overwrite or self.insert_caret != "underline":
                    draw_caret(scr, cx + col, cy + r, chh, "winBg2")
                else:
                    if isinstance(bgs, (list, tuple)):
                        cbg = bgs[col] if col < len(bgs) and bgs[col] else "winBg2"
                    else:
                        cbg = bgs or "winBg2"
                    draw_caret(scr, cx + col, cy + r, chh, shape="underline", bg=cbg)
        else:
            self._st.caret_at = self._st.trail = None
        if ch >= 2:
            left, right = self.status_text()
            sy = cy + vis
            scr.fill(cx, sy, iw, 1, " ", "textMuted", "winBg")
            rw = min(display_width(right), max(0, iw - 14)) if right else 0
            lw = iw - rw - (2 if rw else 0)
            if lw > 0:
                scr.text(cx, sy, left, "textMuted", "winBg", 0, clip=lw, ellipsis=True)
            if rw:
                scr.text(cx + iw - rw, sy, right, "warning", "winBg", 0, clip=rw,
                         ellipsis=True)
        size = self.size
        sx, sy0, sh = self.scrollbar_span()
        first = self.top
        seen = max(1, rows.end - first)
        draw_scrollbar(scr, sx, sy0, sh, max(1, size), min(seen, max(1, size)),
                       min(first, max(0, size - seen)), focused, t=t)


    def _draw_trail(self, scr, cx, cy, iw, vis, at, version):
        """Start a trail when the caret jumped since the last frame (see
        ``trail``) and draw the running one: the head moves from the old
        caret cell to ``at`` in ``trail_time`` seconds, the tail follows it
        and runs into the caret."""
        st = self._st
        last, st.caret_at = st.caret_at, ((at, version) if at is not None else None)
        if not self.trail:
            st.trail = None
            return
        now = self.clock()
        if at is not None and last is not None and last[1] == version and last[0] != at:
            dx, dy = at[0] - last[0][0], at[1] - last[0][1]
            if abs(dy) >= 2 or abs(dx) >= 8:
                st.trail = (_line_cells(last[0], at), now)
        if st.trail is None:
            return
        cells, t0 = st.trail
        glyphs = self.trail_glyphs
        p = (now - t0) / max(0.01, float(self.trail_time))
        if p >= 1.0 or not glyphs:
            st.trail = None
            return
        head = int(p * (len(cells) - 1 + len(glyphs)))
        fg = _theme_part(getattr(st.app, "palette", None), "input", "caret")
        last_i = len(cells) - 1                 # the caret's own cell
        for k, g in enumerate(glyphs):
            i = head - k
            if 0 <= i < last_i:
                x, y = cells[i]
                if 0 <= x < iw and 0 <= y < vis:
                    scr.put(cx + x, cy + y, g, fg, "winBg2")


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _line_cells(a, b):
    """The cells of the straight line from ``a`` to ``b`` (``(col, row)``,
    both ends included), one per step along the longer axis."""
    (x0, y0), (x1, y1) = a, b
    n = max(abs(x1 - x0), abs(y1 - y0))
    if n == 0:
        return [a]
    return [(x0 + round((x1 - x0) * i / n), y0 + round((y1 - y0) * i / n))
            for i in range(n + 1)]


def _bisect_lt(b, x):
    """Index of the last element of sorted ``b`` below ``x``, or -1."""
    lo, hi = 0, len(b)
    while lo < hi:
        mid = (lo + hi) // 2
        if b[mid] < x:
            lo = mid + 1
        else:
            hi = mid
    return lo - 1


def _shift(off, spans, ins_len):
    """Where ``off`` lands after a MULTI change of ``spans`` (flat ``pos,
    length``) each replaced by ``ins_len`` bytes: offsets inside a replaced
    span go to its start."""
    d = 0
    for i in range(0, len(spans), 2):
        p, n = spans[i], spans[i + 1]
        if p + n <= off and not (n == 0 and p == off):
            d += ins_len - n
        elif p < off:
            return p + d
        else:
            break
    return off + d


def _after_span(p, spans, ins_len):
    """Where offset ``p`` lands after the MULTI change: just after the
    insert of the span starting at ``p``, or shifted by the spans before."""
    d = 0
    for i in range(0, len(spans), 2):
        q, n = spans[i], spans[i + 1]
        if q == p:
            return p + d + ins_len
        if q > p:
            break
        d += ins_len - n
    return p + d
