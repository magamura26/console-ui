"""Incremental highlighting (``docs/guide/en/programmer/syntax.md``).

A :class:`Highlighter` is the object a widget holds as ``highlighter``::

    hl = Highlighter("python")                    # a Language or a name
    hl.attach(lambda i: lines[i], lambda: len(lines))   # optional
    hl.spans(i, lines[i])     # [(start, end, "syn.<token>"), ...]
    hl.invalidate(i)          # line i changed; later lines may change state
    hl.style("syn.keyword")   # (fg, attrs) for the widget's draw path

What it keeps:

- ``_end``: the end state id of every line seen so far (``array('i')``,
  4 bytes a line; -1 = unknown). States are interned to small ints. This is
  a start-state checkpoint at every line, so a jump back never re-walks;
- a frontier ``_good``: lines ``[0, _good)`` have trusted end states;
  ``_known`` is the extent of the end states computed before the latest
  invalidations (still right if the chain re-joins them);
- the spans of at most ``window`` lines (default 4 000) around the last
  request, each with the text and the start state they were made from;
  equal span tuples are shared between lines (a memo of at most ``window``
  entries), about 300 bytes a cached line (G2).

``spans(i, text)`` on a cached line with the same text and the same start
state is two dict/list lookups. Otherwise the start state comes from line
``i - 1`` (walking forward from the frontier through ``get_line`` when
needed) and the line is tokenized. A walk after ``invalidate`` stops as soon
as a line past every invalidated line ends in the state it ended in before:
the stored states after it are right again (early stop).

``invalidate(i)`` is O(1) unless the attached ``line_count()`` changed since
the last call: then lines were inserted or deleted at ``i`` and the stored
states after ``i`` move with them (one array splice).

A walk longer than the scan budget (``budget_lines`` lines or
``budget_ms`` ms) is not done at once: the line is highlighted from the
nearest earlier line that matches the language's ``resync`` pattern (within
``resync_scan`` lines), or from the root state, and ``approximate`` turns
True. The exact walk then continues in idle slices of ``budget_ms`` through
``app.call_later`` when an ``app`` is given (or on later ``spans`` calls,
at most one slice per ``budget_ms * 3``, without one, or through
:meth:`refine`); when the exact states arrive ``on_refined()`` is called
(default: ``app.invalidate()``) and the approximate lines re-highlight.

Without ``attach`` the calls are assumed to come top-down: a line whose
predecessor was never seen starts from the stored state of that line if any,
else from the root state.
"""
import time
from array import array

from . import engine
from . import theme

_UNKNOWN = array("i", [-1])
#: the span list of every line without tokens (shared: do not change it)
_EMPTY = []


class Highlighter(object):
    """Incremental, cached highlighting of one line-indexed text."""

    def __init__(self, lang, app=None, on_refined=None, window=4000,
                 budget_lines=20000, budget_ms=5.0, resync_scan=2000):
        self.language = engine._as_language(lang)
        #: palette used by :meth:`style`; None = palette-independent roles
        self.palette = None
        self.app = app
        self.on_refined = on_refined
        self.window = max(16, int(window))
        self.budget_lines = int(budget_lines)
        self.budget_ms = float(budget_ms)
        self.resync_scan = int(resync_scan)
        #: lines tokenized so far (walks included); tests and benchmarks
        self.tokenized = 0
        #: lines a batched walk tokenized past the point where it stopped
        #: (early stop or budget); not counted in ``tokenized``
        self.overscan = 0
        self._get_line = None
        self._line_count = None
        self._n = None
        self._resync = None
        if self.language.resync_pattern:
            import re
            self._resync = re.compile(self.language.resync_pattern)
        self.reset()

    # ---- protocol ---------------------------------------------------------
    def attach(self, get_line, line_count):
        """Let the highlighter read earlier lines: ``get_line(i) -> str`` and
        ``line_count() -> int`` (a callable, as the widgets pass it).
        Resets the cache."""
        self._get_line = get_line
        self._line_count = line_count
        self.reset()
        self._n = line_count()

    def reset(self):
        """Forget everything (a new text)."""
        self._states = [engine.root_state(self.language)]
        self._ids = {self._states[0]: 0}
        self._end = array("i")
        self._good = 0
        self._known = 0
        self._dirty = -1
        self._breaks = []      # sorted lines whose stored state lost its chain
        self._cache = {}
        self._span_memo = {}   # (start, end, token id) -> (start, end, role)
        self._last = 0
        self._cancel_timer()
        self._clear_approx()
        self._last_slice = 0.0
        if self._line_count is not None:
            self._n = self._line_count()

    def spans(self, index, text):
        """``[(start, end, "syn.<token>"), ...]`` for line *index*, whose text
        is *text* (str indices, end exclusive, untokenized text omitted). The
        returned list is shared with the cache: do not change it."""
        ent = self._cache.get(index)
        if ent is not None and ent[0] == text:
            if index <= self._good:
                if ent[1] == (self._end[index - 1] if index else 0):
                    if index == self._good:
                        self._record(index, ent[2])
                    return ent[3]
            elif ent[4] == self._gen:
                exp = self._approx_end.get(index - 1)
                if exp is None:
                    exp = self._approx_start.get(index)
                if ent[1] == exp:
                    self._maybe_slice()
                    return ent[3]
        return self._miss(index, text)

    def invalidate(self, index):
        """Line *index* changed (later lines may change state)."""
        if index < 0:
            index = 0
        if self._line_count is not None:
            n = self._line_count()
            if self._n is not None and n != self._n:
                self._shift(index, n - self._n)
            self._n = n
        if index < self._good:
            g = self._good
            if g < self._known and g not in self._breaks:
                # the states stored from g on were made from an end state of
                # line g - 1 that a later walk overwrote: an early stop below
                # g must not jump over g
                self._breaks.append(g)
                self._breaks.sort()
            self._good = index
        if index > self._dirty:
            self._dirty = index
        if self._approx_end or self._approx_start:
            self._clear_approx()

    def style(self, role):
        """``(fg, attrs)`` of a ``"syn.<token>"`` role: under ``self.palette``
        when set, else palette-independent (fg a palette role name)."""
        return theme.style_for(self.palette, role)

    # ---- state ------------------------------------------------------------
    @property
    def approximate(self):
        """True while some highlighted lines start from a guessed state."""
        return bool(self._approx_start)

    def state(self, index):
        """The trusted start state of line *index* if known, else None."""
        if index == 0:
            return self._states[0]
        if index <= self._good:
            sid = self._end[index - 1]
            return self._states[sid] if sid >= 0 else None
        return None

    def prepare(self, index, ms=None):
        """Walk the exact chain toward line *index* for up to *ms*
        milliseconds (default ``budget_ms``) without highlighting it. True
        when line *index* has a trusted start state. Needs ``attach``
        (a viewer whose line numbers are learnt while scanning
        uses it to finish a far jump in idle slices)."""
        if index > self._good and self._get_line is not None:
            self._walk(index, (self.budget_ms if ms is None else ms) / 1000.0)
        return index <= self._good

    def refine(self, ms=None):
        """Continue the exact walk behind approximate lines for up to *ms*
        milliseconds (default ``budget_ms``). True when nothing is
        approximate any more (``on_refined`` was called if something was)."""
        if not self._approx_start:
            return True
        target = (max(self._approx_end) + 1 if self._approx_end
                  else min(self._approx_start))
        if self._good < target:
            self._walk(target, (self.budget_ms if ms is None else ms) / 1000.0)
        if self._good < target:
            return False
        self._clear_approx()
        cb = self.on_refined
        if cb is None and self.app is not None:
            cb = getattr(self.app, "invalidate", None)
        if cb is not None:
            cb()
        return True

    # ---- internals ----------------------------------------------------------
    def _intern(self, state):
        sid = self._ids.get(state)
        if sid is None:
            sid = self._ids[state] = len(self._states)
            self._states.append(state)
        return sid

    def _clear_approx(self):
        self._approx_end = {}     # line -> end state id on an approximate chain
        self._approx_start = {}   # first line of a chain -> its guessed start
        self._gen = getattr(self, "_gen", 0) + 1

    def _record(self, j, sid):
        """Store the end state of line *j* (computed from a trusted start)."""
        end = self._end
        if j >= len(end):
            end.extend(_UNKNOWN * (j + 1 - len(end)))
        old = end[j]
        end[j] = sid
        good = self._good
        if j == good:
            good = j + 1
            if old == sid and j >= self._dirty and self._known > good:
                # early stop: the old chain re-joins, up to its next break
                limit = self._known
                for b in self._breaks:
                    if b > j:
                        limit = b
                        break
                good = limit
                self._dirty = -1
            if self._breaks and self._breaks[0] <= good:
                self._breaks = [b for b in self._breaks if b > good]
        elif j < good and old != sid:
            # a trusted line ended differently (its text changed without an
            # invalidate): the lines after it need a new walk
            good = j + 1
            if j > self._dirty:
                self._dirty = j
        self._good = good
        if good > self._dirty:
            self._dirty = -1                # every invalidated line is redone
        if good > self._known:
            self._known = good

    def _start_of(self, index):
        """-> (start state id, approximate) for line *index*."""
        if index == 0:
            return 0, False
        if index <= self._good:
            sid = self._end[index - 1]
            return (sid if sid >= 0 else 0), False
        sid = self._approx_end.get(index - 1)
        if sid is not None:
            return sid, True
        if self._get_line is None:
            # top-down assumption: trust what is stored, else the root
            end = self._end
            if len(end) < index:
                end.extend(_UNKNOWN * (index - len(end)))
            self._good = index
            if index > self._known:
                self._known = index
            sid = end[index - 1]
            if sid < 0:
                sid = end[index - 1] = 0
            return sid, False
        if index - self._good <= self.budget_lines:
            self._walk(index, self.budget_ms / 1000.0)
            if self._good >= index:
                sid = self._end[index - 1]
                return (sid if sid >= 0 else 0), False
        return self._approximate_start(index), True

    def _walk(self, index, budget_s):
        """Tokenize forward from the frontier until line *index* has a trusted
        start state (or the time budget runs out). Lines go to the tokenizer
        in batches (``engine.tokenize_lines_ids``: one kernel call each)
        of 1, 2, 4, ... up to 256 lines, so a walk that stops early (the
        chain re-joins) tokenizes less than twice the lines it needed."""
        get_line = self._get_line
        lang = self.language
        states = self._states
        batch = engine.tokenize_lines_ids
        t0 = time.perf_counter()
        n = 1
        while self._good < index:
            j = self._good
            sid = self._end[j - 1] if j else 0
            k = min(index - j, n)
            _, ends = batch(lang, list(map(get_line, range(j, j + k))),
                            states[sid if sid >= 0 else 0])
            used = 0
            if j == len(self._end) and len(ends) == k:
                # nothing stored past the frontier (a first walk, a refine):
                # no chain to re-join, so _record's bookkeeping reduces to an
                # append; consecutive lines mostly share one state object
                self._append_ends(ends)
                ends = ()
                used = k
            for st in ends:
                if self._good != j + used:
                    break               # early stop: the stored chain is right
                self._record(j + used, self._intern(st))
                used += 1
            self.tokenized += used
            self.overscan += k - used
            if n < 256:
                n <<= 1
            if time.perf_counter() - t0 > budget_s:
                break

    def _append_ends(self, ends):
        """``_record`` of each state in *ends* for the lines from ``_good``
        on, when ``_good == len(_end)`` (no stored state after them)."""
        intern = self._intern
        keys = list(map(id, ends))      # the objects stay alive in ends
        loc = dict((k, intern(st)) for k, st in dict(zip(keys, ends)).items())
        self._end.fromlist(list(map(loc.__getitem__, keys)))
        good = self._good = len(self._end)
        if self._breaks and self._breaks[0] <= good:
            self._breaks = [b for b in self._breaks if b > good]
        if good > self._dirty:
            self._dirty = -1
        if good > self._known:
            self._known = good

    def _approximate_start(self, index):
        """Start a guessed chain for line *index*: from the nearest earlier
        ``resync`` line (tokenizing up to *index*) or the root state."""
        start_line = index
        rx = self._resync
        if rx is not None:
            get_line = self._get_line
            lo = max(self._good, index - self.resync_scan)
            for k in range(index - 1, lo - 1, -1):
                if rx.search(get_line(k)):
                    start_line = k
                    break
        if len(self._approx_end) > self.window:
            self._approx_end.clear()
        self._approx_start[start_line] = 0
        sid = 0
        get_line = self._get_line
        _, ends = engine.tokenize_lines_ids(
            self.language, [get_line(k) for k in range(start_line, index)], self._states[0])
        for k, st in enumerate(ends, start_line):
            sid = self._intern(st)
            self._approx_end[k] = sid
        self.tokenized += index - start_line
        self._schedule()
        return sid

    def _miss(self, index, text):
        self._last = index
        sid, approx = self._start_of(index)
        if not approx:
            # the walk to this line may have proved its cached spans right
            ent = self._cache.get(index)
            if ent is not None and ent[1] == sid and ent[0] == text:
                self._record(index, ent[2])
                return ent[3]
        spans, st =engine.tokenize_line_ids(self.language, text, self._states[sid])
        self.tokenized += 1
        eid = self._intern(st)
        if approx:
            self._approx_end[index] = eid
            gen = self._gen
        else:
            self._record(index, eid)
            gen = -1
        if spans:
            # span tuples are shared between lines (the same token at the same
            # columns recurs: about 1 distinct span in 14 in Python code), so a
            # cached line costs its list, not one tuple per span (G2)
            memo = self._span_memo
            if len(memo) > self.window:     # about 200 bytes an entry
                memo.clear()
            get = memo.get
            roles = engine.ROLES
            out = [get(sp) or memo.setdefault(sp, (sp[0], sp[1], roles[sp[2]]))
                   for sp in spans]
        else:
            out = _EMPTY
        cache = self._cache
        cache[index] = (text, sid, eid, out, gen)
        if len(cache) > self.window + (self.window >> 2):
            half = self.window >> 1
            for k in [k for k in cache if abs(k - index) > half]:
                del cache[k]
        if approx:
            self._maybe_slice()
        return out

    def _shift(self, index, d):
        """Lines were inserted (d > 0) or deleted (d < 0) after *index*."""
        end = self._end
        at = index + 1
        if at < len(end):
            if d > 0:
                end[at:at] = _UNKNOWN * d
            else:
                del end[at:at - d]
        cache = {}
        for k, v in self._cache.items():
            if k <= index:
                cache[k] = v
            elif d > 0 or k > index - d:
                cache[k + d] = v
        self._cache = cache
        if self._known > at:
            self._known = max(at, self._known + d)
        if self._dirty > index:
            self._dirty = max(index, self._dirty + d)
        # The inserted lines (unknown) and, after a deletion, line index + 1
        # (whose stored state now pairs with the line after the deleted
        # block) must be re-tokenized before an early stop can trust the
        # stored states: line index itself may stand for a deleted line.
        reach = index + (d if d > 0 else 1)
        if reach > self._dirty:
            self._dirty = reach
        old_good = self._good
        if self._good > at:
            self._good = at
        if self._breaks:
            self._breaks = sorted({b if b <= index else max(at, b + d)
                                   for b in self._breaks})
        if old_good > at:
            # the old frontier is where the stored chain lost its link to
            # the trusted states; it moved with its line: keep it as a break
            # (invalidate() only sees the frontier already moved back to at)
            g = max(at, old_good + d)
            if g < self._known and g not in self._breaks:
                self._breaks.append(g)
                self._breaks.sort()

    def _schedule(self):
        app = self.app
        if app is None or self._timer is not None:
            return
        call_later = getattr(app, "call_later", None)
        if call_later is not None:
            self._timer = call_later(0.001, self._idle)

    def _idle(self):
        self._timer = None
        if not self.refine():
            self._schedule()

    def _cancel_timer(self):
        t = getattr(self, "_timer", None)
        if t is not None:
            try:
                t.cancel()
            except Exception:  # noqa: BLE001
                pass
        self._timer = None

    def _maybe_slice(self):
        """Without an app, refine on later calls, one slice per 3 budgets."""
        if self.app is not None or not self._approx_start:
            return
        now = time.perf_counter()
        if now - self._last_slice >= self.budget_ms * 0.003:
            self._last_slice = now
            self.refine()


def for_file(filename=None, first_line=None, name=None, **kw):
    """A :class:`Highlighter` for the language of ``filename`` / ``first_line``
    / ``name`` (``get_language`` order), or None for plain text. ``kw`` goes
    to ``Highlighter``. One per text: a Highlighter is stateful."""
    from . import detect
    lang = detect.get_language(name=name, filename=filename,
                               first_line=first_line)
    return None if lang is None else Highlighter(lang, **kw)


class _CallableModule(type(engine)):
    """``console_ui.syntax.highlight`` is both this module and, in the plan's
    public API, the function ``syntax.highlight(text, lang)``; importing the
    module rebinds the package attribute to it, so the module answers the
    call too."""

    def __call__(self, text, lang):
        return engine.highlight(text, lang)


import sys as _sys  # noqa: E402
_sys.modules[__name__].__class__ = _CallableModule
