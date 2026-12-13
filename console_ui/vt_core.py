"""
vt_core.py: the Rust emulator behind ``console_ui.vt.Vt`` (conmux plan, U5.2).

``console_ui_core.VtCore`` is the emulator of ``console_ui/vt.py`` with
native storage (``rust/conui-core/src/vt``). ``build`` makes the class
``console_ui.vt`` gives out as ``Vt`` when the accelerator is active: a
subclass of ``VtCore`` with the parts that are easier said in Python.

    modes               a ``console_ui.vt.Modes`` object, made when asked for
    snapshot, restore   through the Python emulator's own code, so a
                        snapshot is the same bytes format whoever wrote it
                        and either class restores the other's
    history_chunks      a generator, one stored piece in memory at a time
    names with a leading underscore that the Python class has (``_rows``,
                        ``_wm``, ``_tabs``, ...): read-only copies, for
                        tests and for the snapshot

The pure-Python class stays the reference and is always there as
``console_ui.vt.PyVt``. What differs between the two:

* rows (``rows_since``, ``lines``, ``history_rows``, ``_rows``) are copies
  made by the call; the Python class hands out its own lists;
* ``modes`` is a copy too: setting an attribute on it changes nothing;
* ``history_stats()["warm_bytes"]`` counts the bytes of the native rows,
  not ``sys.getsizeof`` of Python objects;
* ``feed`` releases the GIL while it parses: one pane must not be used
  from two threads at the same time (the second call raises);
* ``blit`` is in the native class only: rows of the screen shown, written
  straight into the cell lists of a ``Screen`` in frame mode, the same cells
  as ``row`` through ``Screen.cells``. ``widgets_localterm.VtSource.blit``
  looks for it with ``getattr``; the Python class has none and the view
  draws its rows itself (``TerminalView._draw_row``, the reference).

``on_compress(token, block)`` and ``compressed(token, data)`` (history
blocks compressed off the thread that feeds, conmux plan X5.6) are in the
native class with the contract of the Python one: a raw block goes out when
the byte budget wants it compressed, at most ``PENDING_MAX`` at a time, and
stays in the history, raw, until its answer comes. A callback may answer
before it returns (``compressed`` called inside ``on_compress``): the
answer is taken when the callback is back, which is where the Python class
is then too. Other calls into the pane from inside ``on_compress`` or
``on_spill`` fail: the pane is borrowed while they run.

Numbers given as arguments (sizes, limits, line numbers) may be any Python
``int``, as for the Python class; past 2**62 they are taken as 2**62 (a
size is clamped far below that anyway, a line that far is past the last).
``restore`` and ``from_snapshot`` read a snapshot with the Python class's
own code and checks, then take the pane it made in one step: a snapshot
that is refused, or that the native class cannot take, is ``ValueError``
and changes nothing.

A panic in the native emulator (a bug there: an index past the end of a
row, an addition that overflows) ends the call and not the process. PyO3
raises it as ``console_ui_core.PanicException``, which is a
``BaseException``: ``except Exception`` would not see it. The methods of
the class here raise ``RuntimeError`` in its place, with the text of the
panic, and the ``PanicException`` as its ``__cause__``. The pane may be
half changed then, so it is marked: ``failed`` is True, and every later
call and every property of the emulator raises ``RuntimeError`` (the four
callback attributes and ``failed`` itself can still be read). Such a pane
is to be dropped and replaced by a new one. The properties are not
wrapped (``cols``, ``gen``, ``title``, ``styles``, ...): a panic in one of
them, which reads a number or brings a list up to date, would come as the
``PanicException``.

Standard library only.
"""

#: names of the Python emulator that the native one answers through ``_get``
_NATIVE = frozenset((
    "_rows", "_main", "_alt", "_wm", "_wa", "_wr", "_ht", "_hr", "_cold",
    "_cold_bytes", "_nraw", "_hfirst", "_hslack", "_sid", "_top", "_bot",
    "_wrap", "_tabs", "_lnm", "_irm", "_awm", "_origin", "_tmode", "_hfull",
    "_gl", "_last", "_kitty", "_xtsave", "_st", "_pbuf", "_ibuf", "_slen",
    "_bulk_calls", "_clusters", "_htok", "_hpend", "_hpb", "_link_bytes"))


import struct
import zlib

#: history blocks ``on_compress`` may hold at a time (``console_ui.vt`` has
#: the same number once it has the API)
PENDING_MAX = 8


#: the native methods that raise ``RuntimeError`` for a panic of the core
#: (``feed`` and ``row`` have their own code in ``build``)
_GUARDED = (
    "resize", "compressed", "rows_since", "styles_since", "links_since",
    "blit", "blit_into", "cursor", "text", "history_text", "history_rows",
    "lines", "row_wrapped", "text_range", "logical_lines", "history_stats",
    "housekeep", "set_history", "_history_chunk", "_modes", "_wrap_dump",
    "_hist_dump", "_intern_style", "_set_pen", "_link_id", "_get", "_import")


def _failure(name, exc):
    return RuntimeError("the native terminal emulator failed in %s: %s (a bug in "
                        "console_ui_core; this pane cannot be used any more)" % (name, exc))


def _guarded(name, call, panic):
    def method(self, *args, **kw):
        try:
            return call(self, *args, **kw)
        except panic as exc:
            raise _failure(name, exc) from exc
    method.__name__ = name
    method.__doc__ = call.__doc__
    return method


def build(vtm, core):
    """The ``Vt`` class over ``core.VtCore``; ``vtm`` is ``console_ui.vt``
    (its ``Modes``, its Python ``Vt`` and the DEC graphics table)."""
    PyVt = vtm.PyVt
    Modes = vtm.Modes
    graphics = vtm._DEC_GRAPHICS
    slots = Modes.__slots__
    # what a panic of the core is raised as; a build that aborts on a
    # panic has no such name, and nothing to catch
    panic = getattr(core, "PanicException", None) or ()
    core_feed = core.VtCore.feed

    class Vt(core.VtCore):
        __doc__ = PyVt.__doc__

        def __init__(self, *args, **kw):
            self._rc = {}
            self._rc_key = None
            self._rc_pal = None

        if panic:
            def feed(self, data):
                try:
                    core_feed(self, data)
                except panic as exc:
                    raise _failure("feed", exc) from exc

            feed.__doc__ = PyVt.feed.__doc__

        def row(self, y, palette=None, default_bg=None):
            # the cache of the Python class: the same tuple for a row
            # until it is written again
            try:
                key = (self.epoch, id(palette), default_bg)
                if key != self._rc_key:
                    self._rc_key = key
                    self._rc = {}
                    self._rc_pal = palette      # keeps id(palette) alive
                line, gen = self._row_key(y)
                rc = self._rc
                got = rc.get(line)
                if got is not None and got[0] == gen:
                    return got[1]
                out = core.VtCore.row(self, y, palette, default_bg)
                if len(rc) > 4 * self.rows + 64:
                    rc.clear()
                rc[line] = (gen, out)
                return out
            except panic as exc:
                raise _failure("row", exc) from exc

        row.__doc__ = PyVt.row.__doc__

        @property
        def modes(self):
            """The modes of the pane as a ``Modes`` object (a copy)."""
            m = Modes.__new__(Modes)
            for name, value in zip(slots, self._modes()):
                setattr(m, name, value)
            return m

        def __getattr__(self, name):
            # only names the native class does not have come here
            if name in _NATIVE:
                return self._get(name)
            if name == "_gset":
                return [graphics if on else None for on in self._get("_gset_flags")]
            if name == "_saved":
                return [None if sv is None else
                        sv[:5] + (graphics if sv[5] else None,
                                  graphics if sv[6] else None, sv[7])
                        for sv in self._get("_saved_raw")]
            raise AttributeError("%r object has no attribute %r"
                                 % (type(self).__name__, name))

        def history_chunks(self):
            i = 0
            while True:
                got = self._history_chunk(i)
                if got is None:
                    return
                yield got
                i += 1

        history_chunks.__doc__ = PyVt.history_chunks.__doc__

        def _as_python(self):
            """A Python ``Vt`` in the state of this pane (no callbacks)."""
            get = self._get
            v = PyVt(self.cols, self.rows, self.history_limit,
                     self.history_bytes, self.warm_rows)
            v.styles = list(self.styles)
            v._sids = dict(zip(v.styles, range(len(v.styles))))
            v.links = list(self.links)
            v._lids = dict(zip(v.links, range(len(v.links))))
            v._link_bytes = get("_link_bytes")
            v._main = get("_main")
            v._alt = get("_alt")
            v._rows = v._alt if v._alt is not None else v._main
            v._ht = get("_ht")
            v._hr = get("_hr")
            v._cold = [list(b) for b in get("_cold")]
            # a block that is out with on_compress is written compressed
            # (for the snapshot only: the pane still takes its answer)
            for i in get("_hpend_at"):
                v._cold[i][2] = vtm._hist.compress_block(v._cold[i][2])
            v._cold_bytes = sum(len(b[2]) for b in v._cold)
            v._nraw = get("_nraw")
            v._hfirst = get("_hfirst")
            v.gen, v.top, v.epoch = self.gen, self.top, self.epoch
            v._g = v.gen + 1
            v._wm = get("_wm")
            v._wa = get("_wa")
            v._wr = v._wa if v._wa is not None else v._wm
            v.cx, v.cy, v._wrap = self.cx, self.cy, get("_wrap")
            v._top, v._bot = get("_top"), get("_bot")
            v.modes = self.modes
            v._awm, v._irm = get("_awm"), get("_irm")
            v._origin, v._lnm = get("_origin"), get("_lnm")
            v._gset = self._gset
            v._gl = get("_gl")
            v._saved = self._saved
            v._tabs = get("_tabs")
            v._set_pen(get("_sid"))
            v._kitty = [list(k) for k in get("_kitty")]
            v._xtsave = get("_xtsave")
            v.title, v.cwd, v.marks = self.title, self.cwd, self.marks
            v.bells, v.unknown = self.bells, self.unknown
            v.unknown_log = self.unknown_log
            v.default_fg, v.default_bg = self.default_fg, self.default_bg
            v.cursor_color = self.cursor_color
            v._last = get("_last")
            v._upd()
            return v

        def snapshot(self):
            return self._as_python().snapshot()

        snapshot.__doc__ = PyVt.snapshot.__doc__

        def restore(self, data):
            try:
                v = PyVt(1, 1)._restored(data)
            except (KeyError, IndexError, TypeError, AttributeError, struct.error,
                    zlib.error, UnicodeError, OverflowError) as exc:
                raise ValueError("not a pane snapshot: %s" % (exc,))
            # (held to the byte budget as the Python class holds it, when
            # that one has the on_compress API). The pane is replaced in
            # one step at the end of _import: a failure changes nothing.
            try:
                self._import(v, hasattr(PyVt, "compressed"))
            except (KeyError, IndexError, TypeError, AttributeError, UnicodeError,
                    OverflowError, ValueError) as exc:
                raise ValueError("not a pane snapshot: %s" % (exc,))

        restore.__doc__ = PyVt.restore.__doc__

        @classmethod
        def from_snapshot(cls, data, on_reply=None, on_clipboard=None, on_spill=None,
                          on_compress=None):
            """A new pane from ``snapshot()`` bytes."""
            v = cls(1, 1, on_reply=on_reply, on_clipboard=on_clipboard,
                    on_spill=on_spill, on_compress=on_compress)
            v.restore(data)
            return v

    if panic:
        for name in _GUARDED:
            setattr(Vt, name, _guarded(name, getattr(core.VtCore, name), panic))
    Vt.__module__ = vtm.__name__
    Vt.__qualname__ = "Vt"
    return Vt
