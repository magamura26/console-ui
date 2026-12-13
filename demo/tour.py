"""
tour.py: the demo plays itself.

``play(app)`` starts a script that opens Home, then every page of the
registry once, in menu order, and Home again. On the way it types into
fields, switches tabs, drags a card and a window and zooms a fractal, all
through ``App.inject``, so the pages get the same events a person would
send. A caption bar on the last row of the page area says what is going on.

    from demo import tour

    tour.play(app)              # start, or start again
    tour.stop(app)              # stop and put everything back
    tour.record(app)            # write conui-tour.cast (asks before it overwrites)
    tour.set_speed(app, 2.0)    # 0.5, 1.0 or 2.0; + and - do it while it plays

The script
----------
A script is a list of steps, made by the functions below:

==================  =======================================================
``wait(seconds)``   let the page run
``open_page(id)``   go to a page (``"home"`` is Home)
``caption(text)``   the bar's text until the next caption: a key under
                    ``demo.tour.`` (``"layout.flip"``) or ``("blurb", id)``
``keys(*events)``   key names and mouse tuples for ``App.inject``, one every
                    ``gap`` seconds; or one function ``(app, page)``
                    returning them, called when the step runs
``call(fn)``        ``fn(app, page)``, for what keys cannot do cleanly
``still()``         wait until no frame effect animates (``app.fx``): an
                    effect runs on the app's clock, which a faster tour
                    does not speed up
``anywhere(*steps)``  steps that run on whatever page is up: for a highlight
                    whose last key opens another page and which then waits
==================  =======================================================

``typed``, ``click``, ``focus``, ``choose``, ``clear`` and ``drag`` are
built from those. ``build_script(registry)`` puts the whole tour together:
a page with an entry in ``HIGHLIGHTS`` gets those steps, any other page
(one added later, say) gets its blurb as the caption and ``PAGE_SECONDS``.
To change what the tour shows on a page, edit its function there; the
captions are in ``demo/i18n/tour/en.json``.

A highlight never names a screen position. It finds its widget on the page
object when the step runs (``lambda p: p.board``), so it works at any
terminal size. Where the terminal is too small for a page (the page shows
its size card) the page's steps are left out.

Time
----
The tour has no timer and never sleeps. ``DemoApp.on_tick`` calls
``Tour.tick()``, which reads ``app.clock()`` and runs the steps that are
due. In a static app that clock stands still, so nothing moves until
``advance(app, now)`` is called with a time: that is how a test steps it.
One call moves the tour at most ``MAX_STEP`` seconds.

Whose key is it
---------------
Every event the tour injects is noted. The tour's key capture (a sticky one
on the demo's chain, ``nav.push_capture(..., sticky=True)``) and its link in
``app.mouse_capture`` see every event before the page does: one that was
noted is the tour's and goes on; any other is the viewer's. Space pauses
and resumes, ``+`` and ``-`` change the speed, and anything else stops the
tour and goes no further (Ctrl+Q and Ctrl+C stop it and still quit). A mouse
press or a wheel turn stops it too; pointer motion does not.

While it plays ``App.capture_modals`` is on, so this also holds while a
dialog is open: the spreadsheet's cell editor is one, and the tour types
into it. ``stop`` (and the end of the script) puts back the theme, the two
captures, ``after_draw``, ``capture_modals`` and the tick rate, releases a
mouse button the tour was holding and closes a dialog the tour had open.

Recording
---------
``record_cast(path)`` runs the whole tour headless and writes an asciicast
v2 file. It builds a second demo of 100x30 on a transport of its own
(``CastTransport``: frames go into a list, ``read_events`` returns at once
and moves a made-up clock on by the time the app asked to wait), so nothing
is patched in ``console_ui.keyboard`` and nothing reaches the terminal. That
clock is the app's page clock and, for the length of the run,
``time.monotonic`` as well, so toasts, double clicks and reveal effects
keep the same time as the pages. The file plays in real time (``asciinema
play``) whatever the machine that wrote it: two recordings have the same
frames at the same times, but for the cells a page fills from the wall
clock, an unseeded random number or a worker thread's own pace.

``python run_demo.py --record PATH`` does the same from the command line
and does not open the demo.
"""
import json
import os
import random
import threading
import time
from collections import deque

from console_ui import BOLD, i18n
from console_ui.themes import THEMES
from console_ui.transport import Transport

from . import nav
from .kit import tape as _tape
from .kit.widgets import focus as _focus

__all__ = ["Tour", "Step", "SPEEDS", "HIGHLIGHTS", "PAGE_SECONDS", "MAX_STEP", "CAST_NAME",
           "CAST_SIZE", "ANYWHERE", "CastTransport", "wait", "open_page", "caption", "keys",
           "call", "still", "typed", "click", "focus", "choose", "clear", "drag", "anywhere",
           "build_script", "play", "stop", "record", "record_cast", "playing", "advance",
           "set_speed", "speed", "duration"]

#: The speed factors, slowest first.
SPEEDS = tuple(factor for factor, _ in nav.TOUR_SPEEDS)

#: Seconds a page without highlights stays up.
PAGE_SECONDS = 5.0
#: Seconds a page that does not fit the terminal (its size card) stays up.
SMALL_SECONDS = 1.6
#: The most tour time one ``advance`` covers: a pass that took long (a page
#: that decodes a picture when it opens) makes the tour late, not hasty.
MAX_STEP = 0.5
#: The app ticks at least this often while the tour plays.
TICK = 0.1
#: Seconds between two keys of a ``keys`` / ``typed`` step.
GAP = 0.12
#: The most seconds (of the app clock) a ``still`` step waits.
STILL_LIMIT = 6.0
#: Seconds (of the app clock) kept between two mouse presses, so the app
#: never reads two of the tour's clicks as a double click.
CLICK_GAP = 0.5
#: Seconds the cell under an injected mouse event stays marked.
POINTER_SECONDS = 0.6

#: Default file name of ``record`` (in the current directory) and its size.
CAST_NAME = "conui-tour.cast"
CAST_SIZE = (100, 30)
#: Seconds of the made-up clock per recorded frame, at least.
CAST_STEP = 0.1
#: What the ``random`` module is seeded with while a recording runs.
CAST_SEED = 20261206

_PAUSE = (" ",)
_FASTER = ("+", "=")
_SLOWER = ("-", "_")
_QUIT = ("CTRL_Q", "CTRL_C")


# --------------------------------------------------------------------------- #
# steps
# --------------------------------------------------------------------------- #
class Step:
    """One step of a script: ``kind`` (``wait``, ``open``, ``caption``,
    ``keys``, ``call``, ``still``), its argument, the gap between events (``keys``)
    and the page it belongs to (None: any page)."""

    __slots__ = ("kind", "arg", "gap", "page")

    def __init__(self, kind, arg=None, gap=GAP, page=None):
        self.kind, self.arg, self.gap, self.page = kind, arg, gap, page

    def __repr__(self):
        return "<Step %s %r%s>" % (self.kind, self.arg, " @" + self.page if self.page else "")


def wait(seconds):
    """Let ``seconds`` of tour time pass."""
    return Step("wait", float(seconds))


def open_page(page_id):
    """Go to the page with this id (``"home"``: Home)."""
    return Step("open", page_id)


def caption(text, **fill):
    """Set the caption: a key under ``demo.tour.`` (``fill`` are its
    placeholders), ``("blurb", page id)`` for a page's one-line
    description, or None for no text."""
    return Step("caption", (text, fill))


def still(limit=STILL_LIMIT):
    """Wait until no frame effect of the app animates, at most ``limit``
    seconds of the app's clock. An effect (a Demolition wreck, a cut) runs
    on the app's clock and a ``wait`` on the tour's, which the viewer may
    run at twice the speed: a key sent while an effect still plays would be
    spent on stopping it. Nothing animating: the step takes no time."""
    return Step("still", float(limit))


#: ``Step.page`` of a step that runs on any page (see ``anywhere``).
ANYWHERE = "*"


def anywhere(*steps):
    """Mark ``steps`` (or lists of them) to run on whatever page is up, not
    only on the page of their highlight. For the wait after a key that
    opened another page; ``build_script`` leaves the mark alone, and a page
    that shows its size card still skips them."""
    out = _flat(steps)
    for s in out:
        s.page = ANYWHERE
    return out


def keys(*events, gap=GAP):
    """Inject ``events`` (key names, mouse tuples), ``gap`` seconds apart.
    One function instead of events is called as ``fn(app, page)`` when the
    step runs and returns them."""
    if len(events) == 1 and callable(events[0]):
        return Step("keys", events[0], gap)
    return Step("keys", tuple(events), gap)


def typed(text, gap=GAP):
    """Type ``text``, one character every ``gap`` seconds."""
    return Step("keys", tuple(text), gap)


def call(fn):
    """Run ``fn(app, page)``."""
    return Step("call", fn)


def _spot(widget, dx=None, dy=None):
    """A screen cell of ``widget``: its middle, or ``dx`` / ``dy`` cells in
    from its left / top edge."""
    x = widget.x + (max(0, widget.w - 1) // 2 if dx is None else dx)
    y = widget.y + (max(0, widget.h - 1) // 2 if dy is None else dy)
    return x, y


def press(x, y):
    """The two events of one left click at a screen cell."""
    return [("MOUSE_DOWN", x, y, 0), ("MOUSE_UP", x, y, 0)]


def click(find, dx=None, dy=None):
    """Click the widget ``find(page)`` returns (see ``_spot``)."""
    return keys(lambda app, page: press(*_spot(find(page), dx, dy)), gap=0.08)


def focus(find):
    """Give the focus to the widget ``find(page)`` returns."""
    return call(lambda app, page: _focus(app, find(page)))


def choose(find, index, back="LEFT", on="RIGHT"):
    """Two steps: focus the widget ``find(page)`` returns (a ``Tabs``, a
    ``Segmented``, a list: anything with ``sel``), then the arrow keys that
    take its ``sel`` to ``index``."""
    def arrows(app, page):
        d = index - int(find(page).sel)
        return [on if d > 0 else back] * abs(d)
    return [focus(find), keys(arrows, gap=0.18)]


def clear(find):
    """Empty the text field ``find(page)`` returns (it must have the
    focus): End, then one Backspace per character."""
    return keys(lambda app, page: ["END"] + ["BACKSPACE"] * len(find(page).value), gap=0.03)


def drag(path, steps=10, gap=0.07):
    """A mouse drag. ``path(app, page)`` returns ``((x0, y0), (x1, y1))``,
    two screen cells, or None for no drag; the press, ``steps`` moves along
    the line and the release follow ``gap`` seconds apart."""
    def events(app, page):
        ends = path(app, page)
        if not ends:
            return []
        (x0, y0), (x1, y1) = ends
        out = [("MOUSE_DOWN", x0, y0, 0)]
        for k in range(1, steps + 1):
            x = int(round(x0 + (x1 - x0) * k / steps))
            y = int(round(y0 + (y1 - y0) * k / steps))
            if (x, y) != tuple(out[-1][1:3]) or k == steps:
                out.append(("MOUSE_DRAG", x, y, 0))
        out.append(("MOUSE_UP", x1, y1, 0))
        return out
    return keys(events, gap=gap)


# --------------------------------------------------------------------------- #
# the highlights: one function per page, each returning its steps
# --------------------------------------------------------------------------- #
def _home_intro():
    return [
        caption("home.hello"), wait(3.0),
        focus(lambda p: p.lists[0]),
        caption("home.preview"),
        keys("HOME", "DOWN", "DOWN", "DOWN", gap=0.55), wait(0.8),
        keys("RIGHT", "DOWN", "DOWN", gap=0.55), wait(1.2),
    ]


def _layout():
    ctl = lambda key: (lambda p: p.ctl[key])               # noqa: E731

    was = {}

    def two_cards(app, page):
        # justify moves the cards in the room they leave over, and a track
        # that stretches leaves none: two cards, both at their own width.
        was["cards"] = int(page.ctl["cards"].value)
        return ["DOWN"] * max(0, was["cards"] - 2)

    def own_width(app, page):
        was["stepped"] = page.ctl["sizes"].tokens[0] is None
        return ["HOME"] + (["UP"] if was["stepped"] else [])       # None -> "auto"

    def width_back(app, page):
        return ["HOME"] + (["DOWN"] if was.get("stepped") else [])

    def cards_back(app, page):
        return ["UP"] * max(0, was.get("cards", 0) - int(page.ctl["cards"].value))

    return [
        caption("layout.intro"),
        *choose(lambda p: p.tabs, 0), *choose(ctl("orientation"), 0), wait(1.6),
        caption("layout.flip"), *choose(ctl("orientation"), 1), wait(1.6),
        *choose(ctl("orientation"), 0), wait(0.5),
        caption("layout.justify"), focus(ctl("cards")), keys(two_cards, gap=0.3),
        focus(ctl("sizes")), keys(own_width, gap=0.3), wait(0.7),
        *choose(ctl("justify"), 1), wait(0.9), *choose(ctl("justify"), 2), wait(0.9),
        *choose(ctl("justify"), 3), wait(1.1),
        *choose(ctl("justify"), 0), focus(ctl("sizes")), keys(width_back, gap=0.12),
        focus(ctl("cards")), keys(cards_back, gap=0.12), wait(0.4),
    ]


def _containers():
    tabs = lambda p: p.tabs                                # noqa: E731
    return [
        caption("containers.split"), *choose(tabs, 0), wait(1.8),
        caption("containers.scroll"), *choose(tabs, 1), wait(1.5),
        caption("containers.frames"), *choose(tabs, 2), wait(1.5),
        caption("containers.align"), *choose(tabs, 3), wait(1.5),
        *choose(tabs, 0),
    ]


def _inputs():
    name = lambda p: p.w["text"]                           # noqa: E731
    slider = lambda p: p.w["slider"]                       # noqa: E731
    extra = " types"
    return [
        caption("inputs.intro"), wait(1.2),
        click(name), keys("END"), typed(extra, gap=0.16),
        caption("inputs.mirror"), wait(1.4),
        keys(*["BACKSPACE"] * len(extra), gap=0.04),
        focus(slider), keys(*["RIGHT"] * 8, gap=0.09), wait(0.8),
        keys(*["LEFT"] * 8, gap=0.05), wait(0.3),
    ]


def _selectors():
    query = lambda p: p.w["query"]                         # noqa: E731
    return [
        caption("selectors.intro"), wait(1.5),
        click(query), clear(query),
        caption("selectors.fuzzy"), typed("pgs", gap=0.45), wait(1.6),
        clear(query), wait(0.3),
        caption("selectors.sentence"), *choose(lambda p: p.w["size"], 3), wait(0.9),
        *choose(lambda p: p.w["size"], 2), wait(0.6),
    ]


def _forms():
    tabs = lambda p: p.tabs                                # noqa: E731
    return [
        caption("forms.coded"), *choose(tabs, 0), wait(1.8),
        caption("forms.json"), *choose(tabs, 1), wait(1.8),
        caption("forms.spec"), *choose(tabs, 2), wait(1.8),
        *choose(tabs, 0),
    ]


def _datagrid():
    tabs = lambda p: p.tabs                                # noqa: E731
    search = lambda p: p.search                            # noqa: E731
    return [
        caption("datagrid.intro"), *choose(tabs, 0), wait(1.8),
        click(search), clear(search),
        caption("datagrid.filter"), typed("sgp", gap=0.35), wait(2.2),
        clear(search), wait(0.6),
        caption("datagrid.market"), *choose(tabs, 1), wait(3.0),
        *choose(tabs, 0),
    ]


def _charts():
    source = lambda p: p.source                            # noqa: E731
    return [
        caption("charts.intro"), *choose(source, 0), wait(2.2),
        caption("charts.source"), *choose(source, 1), wait(2.0),
        *choose(source, 2), wait(1.6), *choose(source, 0), wait(0.4),
    ]


def _text():
    tabs = lambda p: p.tabs                                # noqa: E731
    return [
        caption("text.markup"), *choose(tabs, 0), wait(1.8),
        caption("text.reveal"), *choose(tabs, 1), wait(2.8),
        caption("text.markdown"), *choose(tabs, 2), wait(2.0),
        *choose(tabs, 0),
    ]


def _pictures():
    tabs = lambda p: p.tabs                                # noqa: E731
    return [
        caption("pictures.gallery"), *choose(tabs, 0), wait(4.0),
        caption("pictures.fit"), *choose(tabs, 1), wait(2.5),
        *choose(tabs, 0),
    ]


def _dialogs():
    button = lambda key: (lambda p: p.buttons[key])        # noqa: E731
    return [
        caption("dialogs.intro"), wait(1.2),
        click(button("info")), wait(1.8), keys("ENTER"), wait(0.5),
        caption("dialogs.toasts"), click(button("toast.success")), wait(1.0),
        click(button("toast.warning")), wait(1.6),
    ]


def _chrome():
    shadows = lambda p: p.toggles["shadows"]               # noqa: E731
    return [
        caption("chrome.intro"), wait(2.0),
        caption("chrome.shadows"), click(shadows), wait(1.4), click(shadows), wait(1.4),
    ]


def _system():
    # Never Enter or Space here: the focus starts on the Editor button.
    return [
        caption("system.intro"), wait(2.0),
        caption("system.keys"), typed("tour", gap=0.35), wait(1.6),
    ]


def _backup():
    return [
        caption("backup.intro"), *choose(lambda p: p.seg, 0), wait(1.8),
        caption("backup.run"), click(lambda p: p.run_btn), wait(6.0),
    ]


def _logs():
    search = lambda p: p.search                            # noqa: E731
    return [
        caption("logs.intro"), wait(2.0),
        click(search), clear(search),
        caption("logs.regex"), typed("timeout|deadlock", gap=0.11), wait(2.6),
        clear(search), wait(0.4),
    ]


def _monitor():
    table = lambda p: p.table                              # noqa: E731
    return [
        caption("monitor.intro"), focus(table), wait(2.4),
        caption("monitor.sort"), keys(">"), wait(2.2), keys("<"), wait(0.6),
    ]


def _kanban_path(app, page):
    """From the first card of the first column to the top of the third (the
    last, on a board with fewer)."""
    board = page.board
    spans = board.spans()
    if len(spans) < 2:
        return None
    lx = spans[0][0] + min(6, max(1, spans[0][1] // 2))
    ly = next((y for y in range(board.h) if board.card_at(lx, y) == (0, 0)), None)
    if ly is None:
        return None
    to = spans[min(2, len(spans) - 1)]
    return ((board.x + lx, board.y + ly + 1),
            (board.x + to[0] + min(6, max(1, to[1] // 2)), board.y + ly + 1))


def _kanban():
    def home_again(app, page):
        return ["SHIFT_LEFT"] * page.board.sel[0]
    return [
        caption("kanban.intro"), focus(lambda p: p.board), wait(1.8),
        caption("kanban.drag"), drag(_kanban_path, steps=14, gap=0.09), wait(1.8),
        caption("kanban.keys"), keys(home_again, gap=0.5), wait(1.0),
    ]


def _fieldguide():
    doc = lambda p: p.doc                                  # noqa: E731
    return [
        caption("fieldguide.intro"), focus(doc), keys("HOME"), wait(2.0),
        caption("fieldguide.scroll"), keys("PGDN", "PGDN", "PGDN", gap=1.1), wait(1.2),
        keys("HOME"), wait(0.4),
    ]


def _guide():
    tree = lambda p: p.tree                                # noqa: E731
    return [
        caption("guide.intro"), *choose(lambda p: p.tabs, 0), focus(tree), keys("HOME"),
        wait(2.0),
        caption("guide.pages"), keys("DOWN", "DOWN", "DOWN", "DOWN", gap=0.8), wait(1.2),
        keys("HOME"), wait(0.4),
    ]


def _files():
    tree = lambda p: p.tree                                # noqa: E731
    return [
        caption("files.intro"), focus(tree), wait(2.0),
        caption("files.preview"), keys("UP", "UP", "UP", gap=0.8), wait(0.8),
        keys("DOWN", "DOWN", "DOWN", gap=0.5), wait(0.6),
    ]


def _sheet():
    def to_april_rent(app, page):
        table = page.table
        down, right = 1 - int(table.sel), 5 - int(table.sel_col)       # E2
        return ((["DOWN"] if down > 0 else ["UP"]) * abs(down)
                + (["RIGHT"] if right > 0 else ["LEFT"]) * abs(right))
    return [
        caption("sheet.intro"), focus(lambda p: p.table), wait(1.8),
        keys(to_april_rent, gap=0.2), wait(0.5),
        caption("sheet.edit"), typed("1400", gap=0.32), wait(0.5), keys("ENTER"), wait(2.4),
        caption("sheet.undo"), keys("CTRL_Z"), wait(1.6),
    ]


def _title_cell(desk, win):
    """A cell of ``win``'s title bar that a press would land on (the bar is
    not covered there and it is not a button), or None."""
    x, y, w, _h = desk.rect(win)
    for ax in range(x + 2, x + w - 7):
        if desk.window_at(ax, y) is win:
            return ax, y
    return None


def _desktop_drag(key, dx, dy):
    """A drag of window ``key`` by its title bar: ``dx`` / ``dy`` are
    shares of the desk's size, turned the other way when the window is
    already on that side."""
    def path(app, page):
        desk = page.desk
        win = desk.find(key)
        if win is None or not win.open or win.maxed:
            return None
        at = _title_cell(desk, win)
        if at is None:
            return None
        x, _y, w, _h = desk.rect(win)
        right = x + w // 2 < desk.x + desk.w // 2
        mx = int(desk.w * dx) * (1 if right else -1)
        my = int(desk.h * dy) * (1 if right else -1)
        return at, (at[0] + mx, at[1] + my)
    return path


def _desktop_raise(key):
    def events(app, page):
        desk = page.desk
        win = desk.find(key)
        at = _title_cell(desk, win) if win is not None and win.open else None
        return press(*at) if at else []
    return events


def _desktop():
    return [
        caption("desktop.intro"), focus(lambda p: p.desk), wait(2.0),
        caption("desktop.drag"), drag(_desktop_drag("plasma", 0.34, -0.2), steps=16, gap=0.07),
        wait(1.4),
        caption("desktop.raise"), keys(_desktop_raise("chart"), gap=0.08), wait(1.2),
        keys(_desktop_raise("picture"), gap=0.08), wait(1.4),
    ]


def _glass():
    return [
        caption("glass.intro"), focus(lambda p: p.stage), wait(2.4),
        caption("glass.move"), keys(*["LEFT"] * 7, gap=0.16), wait(1.0),
        keys(*["RIGHT"] * 7, gap=0.16), wait(1.0),
    ]


def _inception():
    tabs = lambda p: p.tabs                                # noqa: E731
    return [
        caption("inception.inside"), *choose(tabs, 0), wait(1.8),
        focus(lambda p: p.view),
        caption("inception.keys"), keys("DOWN", "DOWN", "ENTER", gap=0.6), wait(2.0),
        # Esc sends the demo inside back to its Home, Ctrl+G leaves the view.
        # Not F2: that one key is the outer demo's even in there.
        keys("ESCAPE"), wait(0.6), keys("CTRL_G"), wait(0.2),
        caption("inception.wall"), *choose(tabs, 1), wait(4.0),
        *choose(tabs, 0),
    ]


def _morph():
    def there(app, page):
        box = page.listbox
        return ["DOWN"] if box.sel < len(box.items) - 2 else ["UP"]

    def back(app, page):
        box = page.listbox
        return ["UP"] if box.sel >= 2 else ["DOWN"]

    return [
        caption("morph.intro"), focus(lambda p: p.listbox), wait(1.4),
        keys(there), wait(1.5), keys(there), wait(1.5),
        caption("morph.blend"), keys(back), wait(1.5), keys(back), wait(1.5),
    ]


def _mandel_cell(app, page):
    """The screen cell over the fractal's seahorse valley."""
    m = page.mandel
    pw, ph = m.pixels()
    x0, y0, x1, y1 = m.view()
    px = (-0.745 - x0) / ((x1 - x0) or 1.0) * pw
    py = (0.113 - y0) / ((y1 - y0) or 1.0) * ph
    x = min(max(m.x + int(px), m.x + 1), m.x + m.w - 2)
    y = min(max(m.y + int(py) // 2, m.y + 1), m.y + m.h - 2)
    return x, y


def _scene():
    def zoom(app, page):
        x, y = _mandel_cell(app, page)
        return [("MOUSE_WHEEL_UP", x, y)]
    deck = lambda p: p.deck                                # noqa: E731
    return [
        caption("scene.plasma"), focus(deck), keys("1"), wait(2.0),
        caption("scene.fire"), keys("2"), wait(1.8),
        caption("scene.rain"), keys("4"), wait(1.8),
        caption("scene.mandel"), keys("5"), wait(0.3), keys("HOME"), wait(1.6),
        caption("scene.zoom"), keys(zoom), wait(0.5), keys(zoom), wait(0.5), keys(zoom),
        wait(0.5), keys(zoom), wait(0.5), keys(zoom), wait(0.5), keys(zoom), wait(1.6),
        keys("HOME"), wait(0.2), keys("1"),
    ]


def _bigtype():
    field = lambda p: p.field                              # noqa: E731
    return [
        caption("bigtype.intro"), wait(1.8),
        click(field), clear(field),
        caption("bigtype.typed"), typed("HELLO", gap=0.35), wait(1.8),
        clear(field), typed("TYPE", gap=0.08), wait(0.4),
    ]


def _race():
    bauds = lambda p: p.bauds                              # noqa: E731
    return [
        caption("race.intro"), wait(4.2),
        caption("race.baud"), *choose(bauds, 3), wait(4.4),
    ]


def _rewind():
    return [
        # still(): the replay of the entry takes the arrow keys while it plays
        caption("rewind.intro"), wait(2.8), still(),
        focus(lambda p: p.slider), keys(*["RIGHT"] * 15, gap=0.05),
        caption("rewind.back"), focus(lambda p: p.rewind_btn), keys("ENTER"), wait(2.8),
        keys("ESCAPE"), wait(0.6),
    ]


def _cuts():
    return [
        caption("cuts.intro"), wait(2.2),
        *choose(lambda p: p.speeds, 2),
        caption("cuts.keys"), keys("4"), wait(1.5), keys("6"), wait(1.5), keys("7"), wait(1.6),
    ]


def _demolish():
    button = lambda n: (lambda p: p.buttons[n])            # noqa: E731
    return [
        # still(): at twice the speed a wait ends while the cells still fly,
        # and the next Enter would be spent on stopping them
        caption("demolish.intro"), wait(1.8), still(),
        focus(button(1)), caption("demolish.burst"), keys("ENTER"), wait(4.3), still(),
        focus(button(4)), caption("demolish.quake"), keys("ENTER"), wait(2.8), still(),
    ]


def _xray():
    strip = lambda p: p.strip                              # noqa: E731
    return [
        caption("xray.boxes"), wait(2.4),
        caption("xray.contrast"), *choose(strip, 1), wait(1.8),
        caption("xray.colours"), *choose(strip, 2), wait(1.8),
        caption("xray.find"), *choose(strip, 4), focus(lambda p: p.find),
        typed("box", gap=0.3), wait(1.8),
        *choose(strip, 0),
    ]


def _gravity():
    return [
        caption("gravity.land"), wait(2.2),
        caption("gravity.drop"), focus(lambda p: p.drop_button), keys("ENTER"), wait(3.0),
        caption("gravity.type"), focus(lambda p: p.fields["name"]),
        typed("Ada", gap=0.3), wait(1.2),
        caption("gravity.tidy"), call(lambda app, page: page.tidy(app)), wait(2.0),
    ]


def _walk():
    return [
        caption("walk.auto"), wait(5.0),
        # the loop faces the picture of Scenes from about 4.5 to 6 s; Enter opens
        # that page, and the page stays up for a moment before the tour moves on
        caption("walk.enter"), keys("ENTER"), anywhere(wait(2.6)),
    ]


def _designer():
    return [
        caption("designer.build"), wait(2.4),
        caption("designer.add"), keys("DOWN", "DOWN", "ENTER", gap=0.45), wait(1.0),
        keys("DOWN", "DOWN", "ENTER", gap=0.45), wait(1.2),
        caption("designer.undo"), keys("CTRL_Z"), wait(1.6),
    ]


def _slides():
    return [
        caption("slides.intro"), wait(1.6),
        caption("slides.cuts"), keys("PGDN"), wait(1.0), keys("C", "PGDN", gap=0.3), wait(1.0),
        caption("slides.chart"), keys("5"), wait(1.8),
        caption("slides.app"), keys("6"), wait(0.6), keys(*["RIGHT"] * 6, gap=0.2), wait(0.8),
    ]


def _tricks():
    return [
        caption("tricks.intro"), focus(lambda p: p.index), keys("HOME"), wait(1.4),
        keys(*["DOWN"] * 5, gap=0.55), wait(0.6),
        caption("tricks.tour"), keys("END"), wait(2.0), keys("HOME"),
    ]


#: Page id -> a function returning the page's steps (after ``open_page``).
HIGHLIGHTS = {
    "layout": _layout, "containers": _containers, "inputs": _inputs, "selectors": _selectors,
    "forms": _forms, "datagrid": _datagrid, "charts": _charts, "text": _text,
    "pictures": _pictures, "dialogs": _dialogs, "chrome": _chrome, "system": _system,
    "backup": _backup, "logs": _logs, "monitor": _monitor, "kanban": _kanban,
    "fieldguide": _fieldguide, "guide": _guide, "files": _files, "sheet": _sheet,
    "desktop": _desktop, "glass": _glass, "inception": _inception, "morph": _morph,
    "scene": _scene, "bigtype": _bigtype, "race": _race, "rewind": _rewind, "cuts": _cuts,
    "demolish": _demolish, "xray": _xray, "gravity": _gravity, "walk": _walk,
    "designer": _designer, "slides": _slides, "tricks": _tricks,
}


def _flat(steps):
    out = []
    for s in steps:
        if isinstance(s, Step):
            out.append(s)
        else:
            out.extend(_flat(s))
    return out


def build_script(registry, highlights=None):
    """The whole tour as a list of steps: Home, every page of ``registry``
    once in menu order, Home. ``highlights`` replaces ``HIGHLIGHTS``."""
    marks = HIGHLIGHTS if highlights is None else highlights
    steps = [open_page(nav.HOME)]
    for s in _flat(_home_intro()):
        s.page = nav.HOME
        steps.append(s)
    for info in (registry.pages() if registry is not None else ()):
        steps.append(open_page(info.id))
        make = marks.get(info.id)
        own = _flat(make()) if make is not None else [caption(("blurb", info.id)),
                                                      wait(PAGE_SECONDS)]
        for s in own:
            if s.page is None:
                s.page = info.id
            steps.append(s)
    steps += [open_page(nav.HOME), caption("home.bye"), wait(4.5)]
    return steps


def duration(steps):
    """Seconds a script takes at speed 1, counting the waits and the gaps
    of the fixed key lists (a step that works its keys out when it runs
    adds what it adds)."""
    total = 0.0
    for s in steps:
        if s.kind == "wait":
            total += s.arg
        elif s.kind == "keys" and not callable(s.arg):
            total += s.gap * max(0, len(s.arg) - 1)
    return total


# --------------------------------------------------------------------------- #
# links in the app's hook chains
# --------------------------------------------------------------------------- #
class _MouseLink:
    """The tour's link in ``app.mouse_capture``. A page may chain its own
    capture in front of this one, so it cannot always be taken out when
    the tour stops: a link whose tour is over passes everything on and
    takes itself out as soon as it is the head of the chain."""

    def __init__(self, tour, prev):
        self.tour, self.prev = tour, prev
        self.eat = False                    # swallow the viewer's drag up to the release

    def __call__(self, app, ev):
        tour = self.tour
        kind = ev[0] if isinstance(ev, tuple) and ev else None
        if tour.alive:
            if tour.mine(ev):
                pass
            elif kind == "MOUSE_MOVE":
                pass                        # the pointer may wander
            elif kind in ("MOUSE_DRAG", "MOUSE_UP"):
                return None                 # the end of a press made before the tour
            else:
                self.eat = kind == "MOUSE_DOWN"
                tour.stop()
                return None
        elif self.eat:
            if kind in ("MOUSE_DRAG", "MOUSE_UP"):
                if kind == "MOUSE_UP":
                    self.eat = False
                    self.unlink(app)
                return None
            self.eat = False
        if not tour.alive and not self.eat:
            self.unlink(app)
        prev = self.prev
        return prev(app, ev) if prev is not None else ev

    def unlink(self, app):
        if app.mouse_capture is self:
            app.mouse_capture = self.prev


class _DrawLink:
    """The tour's link in ``app.after_draw``: what was there before, then
    the caption bar. Leaves the chain like ``_MouseLink``."""

    def __init__(self, tour, prev):
        self.tour, self.prev = tour, prev

    def __call__(self, app, scr):
        if self.prev is not None:
            self.prev(app, scr)
        if self.tour.alive:
            self.tour.draw(app, scr)
        else:
            self.unlink(app)

    def unlink(self, app):
        if app.after_draw is self:
            app.after_draw = self.prev


# --------------------------------------------------------------------------- #
# the tour
# --------------------------------------------------------------------------- #
class Tour:
    """A script playing on one app; see the module text.

    ``steps``    the script
    ``clock``    callable returning seconds (``app.clock`` by default)
    ``strict``   True: an exception in a step is raised. False (the live
                 demo): the step is left out and noted in ``errors``
    ``on_end``   called with the tour once the script ran to its end
                 (not when it was stopped)

    ``alive`` is True from ``start`` to ``stop``; ``paused``, ``index``
    (the next step), ``page_no`` / ``page_total`` (pages opened, pages in
    the script), ``visited`` (the page ids opened so far) and ``ended``
    (the script ran to its end) are there to read."""

    def __init__(self, app, steps=None, clock=None, strict=False, on_end=None):
        self.app = app
        self.steps = list(build_script(app.registry) if steps is None else steps)
        self.clock = clock if clock is not None else app.clock
        self.strict = strict
        self.on_end = on_end
        self.alive = False
        self.paused = False
        self.ended = False
        self.index = 0
        self.t = 0.0                        # tour time: clock time times speed, pauses left out
        self.due = 0.0                      # tour time the next step may run at
        self.last = 0.0                     # the clock at the last advance (at the start)
        self.passes = 0                     # advances so far
        self.pending = deque()              # (due, event): keys on their way to inject
        self.expected = deque()             # (pass, event): injected, not seen by a capture yet
        self.hold = None                    # a ``still`` step: the app clock it gives up at
        self.errors = []                    # (step, exception)
        self.visited = []
        self.page_no = 0
        self.page_total = sum(1 for s in self.steps if s.kind == "open" and s.arg != nav.HOME)
        self.cur = None                     # id of the page the script is on
        self.skip = None                    # id of a page whose steps are left out
        self.text = None                    # (key or ("blurb", id) or None, fill)
        self.pointer = None                 # (x, y, clock time it fades at)
        self._held = None                   # (x, y) while the tour holds the mouse button
        self._last_down = None
        self._saved = None
        self._mouse = self._painter = None

    # ---- start and stop -----------------------------------------------------
    def start(self):
        app = self.app
        if self.alive:
            return self
        old = getattr(app, "tour", None)
        if old is not None:
            old.stop()
        self._saved = {"theme": app.theme_key, "palette": app.palette,
                       "capture_modals": app.capture_modals, "overlay": app.overlay}
        app.capture_modals = True
        nav.push_capture(app, self.key, sticky=True)
        self._mouse = _MouseLink(self, app.mouse_capture)
        app.mouse_capture = self._mouse
        self._painter = _DrawLink(self, app.after_draw)
        app.after_draw = self._painter
        # The tour's time starts here: the first step runs on the first
        # advance to a later time (never, on a clock that stands still).
        self.last = self.clock()
        self.alive = True
        app.tour = self
        app.invalidate()
        return self

    def stop(self):
        """Stop and put back what the tour changed. Safe to call twice."""
        if not self.alive:
            return
        self.alive = False
        app, saved = self.app, self._saved
        if getattr(app, "tour", None) is self:
            app.tour = None
        nav.pop_capture(app, self.key)
        self._mouse.unlink(app)
        self._painter.unlink(app)
        app.capture_modals = saved["capture_modals"]
        self._free_tick()
        self.pending.clear()
        self.expected.clear()
        if self._held is not None:
            # Let go of the button, so no card or window stays lifted.
            app.inject(("MOUSE_UP", self._held[0], self._held[1], 0))
            self._held = None
        if app.overlay is not None and app.overlay is not saved["overlay"]:
            app.inject("ESCAPE")            # a dialog the tour had open
        if app.theme_key != saved["theme"] or app.palette is not saved["palette"]:
            if saved["theme"] in THEMES:
                app.set_theme(saved["theme"])
        app.invalidate()

    def _hold_tick(self):
        """Tick at least ``TICK`` often on the page that is up."""
        app = self.app
        if app.tick_interval > TICK:
            app.tick_interval = TICK

    def _free_tick(self):
        """The tick rate the mounted page asks for (what ``DemoPage`` set
        when it was mounted)."""
        app = self.app
        page = app.current_page()
        base = getattr(app, "base_tick_interval", None)
        own = getattr(page, "tick_interval", None)
        if own is not None and not getattr(page, "guarded", False):
            app.tick_interval = own
        elif base is not None:
            app.tick_interval = base

    # ---- whose event --------------------------------------------------------
    def mine(self, ev):
        """Is ``ev`` one the tour injected? It is taken off the list of
        those it still waits for (with any before it: they went elsewhere)."""
        for n, (_pass, want) in enumerate(self.expected):
            if want == ev:
                for _ in range(n + 1):
                    self.expected.popleft()
                return True
        return False

    def key(self, app, key):
        """The tour's key capture: the tour's own keys pass, Space pauses,
        ``+`` / ``-`` change the speed, any other key stops the tour."""
        if not self.alive or self.mine(key):
            return key
        if key in _PAUSE:
            self.paused = not self.paused
        elif key in _FASTER:
            self.shift_speed(1)
        elif key in _SLOWER:
            self.shift_speed(-1)
        else:
            self.stop()
            return key if key in _QUIT else None
        app.invalidate()
        return None

    def shift_speed(self, d):
        now = speed(self.app)
        at = min(range(len(SPEEDS)), key=lambda k: abs(SPEEDS[k] - now))
        set_speed(self.app, SPEEDS[max(0, min(len(SPEEDS) - 1, at + d))])

    # ---- time ---------------------------------------------------------------
    def tick(self):
        """One app tick: run what is due by the tour's clock."""
        self.advance(self.clock())

    def advance(self, now):
        """Run the steps due at clock time ``now``. A time that is not
        later than the last one moves nothing."""
        if not self.alive or now <= self.last:
            return
        dt = min(now - self.last, MAX_STEP)
        self.last = now
        self.passes += 1
        # What was injected two passes ago has been dispatched by now. An
        # event still listed went somewhere no capture sees: forget it.
        while self.expected and self.expected[0][0] <= self.passes - 2:
            self.expected.popleft()
        if self.pointer is not None and now >= self.pointer[2]:
            self.pointer = None
            self.app.invalidate()
        if not self.paused:
            self.t += dt * speed(self.app)
            self._run()

    def _run(self):
        while self.alive:
            if self.pending:
                if not self._feed():
                    return
                continue
            if self.hold is not None:
                if not self._still():
                    return
                self.hold = None
                self.due = max(self.due, self.t)    # what follows counts from now
            if self.due > self.t:
                return
            if self.index >= len(self.steps):
                if self.expected:
                    return
                self._finish()
                return
            step = self.steps[self.index]
            if self.expected and (step.kind in ("open", "call", "still")
                                  or callable(step.arg)):
                return                      # reads the page: wait for the keys before it
            self.index += 1
            try:
                self._do(step)
            except Exception as e:  # noqa: BLE001 (a highlight must not end the demo)
                if self.strict:
                    raise
                self.errors.append((step, e))

    def _feed(self):
        """Inject the pending events that are due. True when none is left."""
        while self.pending:
            due, ev = self.pending[0]
            if due > self.t:
                return False
            if (isinstance(ev, tuple) and ev[0] == "MOUSE_DOWN" and self._last_down is not None
                    and 0 <= self.last - self._last_down < CLICK_GAP):
                return False
            self.pending.popleft()
            self._send(ev)
        return True

    def _send(self, ev):
        app = self.app
        self.expected.append((self.passes, ev))
        if isinstance(ev, tuple) and len(ev) >= 3:
            kind = ev[0]
            if kind == "MOUSE_DOWN":
                self._held, self._last_down = (ev[1], ev[2]), self.last
            elif kind == "MOUSE_DRAG" and self._held is not None:
                self._held = (ev[1], ev[2])
            elif kind == "MOUSE_UP":
                self._held = None
            self.pointer = (ev[1], ev[2], self.last + POINTER_SECONDS)
        app.inject(ev)

    def _on_page(self, step):
        """Does ``step`` run? Not when it belongs to a page that is not up
        or shows its size card."""
        if step.page is None:
            return True
        if step.page == ANYWHERE:
            return self.skip is None
        if step.page == self.skip or step.page != self.cur:
            return False
        return nav.of(self.app).current_id() == step.page

    def _do(self, step):
        app = self.app
        kind = step.kind
        if kind == "open":
            self._open(step.arg)
            return
        if not self._on_page(step):
            return
        if kind == "wait":
            self.due += step.arg
        elif kind == "caption":
            self.text = step.arg
            app.invalidate()
        elif kind == "keys":
            events = step.arg
            if callable(events):
                events = events(app, app.current_page())
            at = self.due
            for n, ev in enumerate(events or ()):
                at = self.due + n * step.gap
                self.pending.append((at, ev))
            self.due = at
        elif kind == "call":
            step.arg(app, app.current_page())
            app.invalidate()
        elif kind == "still":
            if not self._still():
                self.hold = self.clock() + step.arg

    def _still(self):
        """No frame effect animates, or the ``still`` step waited long
        enough."""
        host = getattr(self.app, "fx", None)
        if host is None or not host.animating:
            return True
        return self.hold is not None and self.clock() >= self.hold

    def _open(self, page_id):
        app = self.app
        self.cur, self.skip = page_id, None
        if page_id != nav.HOME:
            self.page_no += 1
        self.visited.append(page_id)
        self.text = (("blurb", page_id), {}) if page_id != nav.HOME else None
        nav.go(app, page_id)
        self._hold_tick()
        if getattr(app.current_page(), "guarded", False):
            self.skip = page_id
            self.text = ("small", {})
            self.due += SMALL_SECONDS
        app.invalidate()

    def _finish(self):
        self.ended = True
        self.stop()
        if self.on_end is not None:
            self.on_end(self)

    # ---- the caption bar ----------------------------------------------------
    def caption_text(self):
        """The caption as text in the current language ('' for none)."""
        if self.text is None:
            return ""
        what, fill = self.text
        if what is None:
            return ""
        if isinstance(what, tuple):
            info = self.app.registry.find(what[1]) if self.app.registry is not None else None
            return nav.page_blurb(info) if info is not None else ""
        return i18n.t("demo.tour." + what, **fill)

    def page_title(self):
        app = self.app
        cur = nav.of(app).current_id()
        if cur == nav.HOME or cur is None:
            return i18n.t("demo.tour.home")
        info = app.registry.find(cur) if app.registry is not None else None
        return nav.page_title(info) if info is not None else str(cur)

    def badge(self):
        mark = "‖" if self.paused else "▶"
        return " %s %s " % (mark, i18n.t("demo.tour.count", n=self.page_no, total=self.page_total))

    def hints(self):
        """The hint at the right of the bar, the longest first."""
        if self.paused:
            return [i18n.t("demo.tour.hint.paused"), i18n.t("demo.tour.hint.paused.short")]
        rate = i18n.t("demo.tour.speed", speed="%g" % speed(self.app))
        return [i18n.t("demo.tour.hint", speed=rate), i18n.t("demo.tour.hint.short")]

    def draw(self, app, scr):
        """``after_draw``: the caption bar on the last row of the page
        area, and a mark on the cell of the last injected mouse event."""
        px, py, pw, ph = app.page_rect()
        if pw < 1 or ph < 1:
            return
        y = py + ph - 1
        fg, bg = "accentFg", "accent"
        if self.pointer is not None:
            mx, my = self.pointer[0], self.pointer[1]
            if px <= mx < px + pw and py <= my < y:
                scr.put(mx, my, scr.ch[my * scr.cols + mx], fg, bg, BOLD)
        scr.fill(px, y, pw, 1, " ", fg, bg, 0)
        badge = self.badge()
        x = px
        if pw >= len(badge):
            scr.text(x, y, badge, bg, fg, BOLD)
            x += len(badge)
        room = px + pw - x
        title, text = self.page_title(), self.caption_text()
        hint = ""
        for cand in self.hints():
            if len(title) + len(text) + len(cand) + 8 <= room:
                hint = cand
                break
        if hint:
            scr.text(px + pw - len(hint) - 1, y, hint, fg, bg, 0)
            room -= len(hint) + 2
        if room < 4:
            return
        scr.text(x + 1, y, title, fg, bg, BOLD, clip=room - 1, ellipsis=True)
        used = min(len(title), room - 1) + 1
        if text and room - used > 6:
            scr.text(x + used, y, " │ ", fg, bg, 0)
            scr.text(x + used + 3, y, text, fg, bg, 0, clip=room - used - 3, ellipsis=True)


# --------------------------------------------------------------------------- #
# the module API (the Tour menu calls play, stop, record and set_speed)
# --------------------------------------------------------------------------- #
def playing(app):
    """The ``Tour`` playing on ``app``, or None."""
    return getattr(app, "tour", None)


def play(app, steps=None, clock=None, strict=False, on_end=None):
    """Start the tour on ``app`` (again from the top when one plays) and
    return it. ``steps`` is a script (``build_script`` of the app's
    registry by default)."""
    stop(app)
    return Tour(app, steps=steps, clock=clock, strict=strict, on_end=on_end).start()


def stop(app):
    """Stop the tour on ``app``. True when one was playing."""
    tour = playing(app)
    if tour is None:
        return False
    tour.stop()
    return True


def advance(app, now):
    """Step the tour on ``app`` to clock time ``now`` (at most ``MAX_STEP``
    seconds a call). For a static app and for tests: the live demo ticks."""
    tour = playing(app)
    if tour is not None:
        tour.advance(now)
    return tour


def speed(app):
    """The speed factor of ``app``'s tour."""
    return getattr(app, "tour_speed", 1.0)


def set_speed(app, factor):
    """Set the speed factor to the one of ``SPEEDS`` nearest ``factor``."""
    factor = min(SPEEDS, key=lambda s: abs(s - float(factor)))
    app.tour_speed = factor
    app.invalidate()
    return factor


# --------------------------------------------------------------------------- #
# recording
# --------------------------------------------------------------------------- #
class _Clock:
    """A clock that moves only when told to."""

    def __init__(self, start=0.0):
        self.t = float(start)

    def __call__(self):
        return self.t


class CastTransport(Transport):
    """A terminal that is not there, for a run on a made-up clock.

    ``write`` keeps ``(clock time, text)`` in ``frames``. ``read_events``
    never blocks: it moves ``clock`` on by the time the app asked to wait
    (at least ``step``), gives worker threads a moment to hand in what
    they have, calls ``each_pass()`` and returns no events, or one Esc per
    pass once ``closing`` is set, so a dialog left open lets the app go.

    The worker threads it waits for are the ones named as the library
    names them (``conui-worker``). A page whose worker is paced by the
    page's own ticks gives that thread another name and sees to it itself
    that a step has arrived before the tick returns (the Backup page)."""

    #: Seconds of real time a pass waits for one worker thread, in all.
    WORKER_PATIENCE = 1.5

    def __init__(self, cols, rows, clock, step=CAST_STEP, each_pass=None):
        self.cols, self.rows = int(cols), int(rows)
        self.clock = clock
        self.step = float(step)
        self.each_pass = each_pass
        self.frames = []
        self.passes = 0
        self.closing = False
        self._waited = {}                   # worker thread -> seconds spent waiting for it

    def write(self, s):
        if s:
            self.frames.append((self.clock.t, s))

    def size(self, fallback=None):
        return self.cols, self.rows

    def set_title(self, s):
        pass

    def bell(self):
        pass

    def read_events(self, first_timeout):
        self.clock.t += max(self.step, float(first_timeout or 0.0))
        self.passes += 1
        self._settle()
        if self.each_pass is not None:
            self.each_pass(self)
        return ["ESCAPE"] if self.closing else []

    def _settle(self):
        """Wait for the app's worker threads (``App.run_worker``) to end,
        so their results arrive in the same pass on every machine. A
        worker that lives on (one that waits for its page) is given
        ``WORKER_PATIENCE`` once and then left alone."""
        waited = self._waited
        for th in threading.enumerate():
            if th.name != "conui-worker" or not th.is_alive():
                continue
            spent = waited.get(th, 0.0)
            if spent >= self.WORKER_PATIENCE:
                continue
            t0 = time.perf_counter()
            th.join(self.WORKER_PATIENCE - spent)
            waited[th] = spent + time.perf_counter() - t0
        for th in [th for th in waited if not th.is_alive()]:
            del waited[th]


class _made_up_time:
    """For the length of a ``with`` block ``time.monotonic`` is ``clock``:
    the library times toasts, double clicks and reveal effects by it.
    ``real()`` runs a function on the real clock in between."""

    def __init__(self, clock):
        self.clock = clock
        self._real = None

    def __enter__(self):
        self._real = time.monotonic
        time.monotonic = self.clock
        return self

    def __exit__(self, *exc):
        time.monotonic = self._real
        return False

    def real(self, fn, *args):
        time.monotonic = self._real
        try:
            return fn(*args)
        finally:
            time.monotonic = self.clock


#: What the app writes for a frame in which no cell changed: cursor home.
CAST_NOTHING = "\x1b[H"


def write_cast(path, frames, size):
    """Write ``frames`` (``(seconds, text)``) as an asciicast v2 file.
    Returns the number of events written.

    A frame that changed nothing on screen is left out (about half of a
    tour: the app repaints on every tick), except the last one, which gives
    the recording its length. The text is written as UTF-8, not as
    ``\\uXXXX`` escapes: the block characters of the pictures take three
    bytes that way instead of six."""
    cols, rows = size
    events = []
    last = len(frames) - 1
    for n, (t, s) in enumerate(frames):
        if s == CAST_NOTHING and n != last:
            continue
        t = round(t, 3)
        if events and events[-1][0] == t:
            events[-1][1] += s
        else:
            events.append([t, s])
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps({"version": 2, "width": cols, "height": rows,
                            "title": i18n.t("demo.tour.cast.title"),
                            "env": {"TERM": "xterm-256color"}}) + "\n")
        for t, s in events:
            f.write(json.dumps([t, "o", s], ensure_ascii=False) + "\n")
    return len(events)


def record_cast(path, size=CAST_SIZE, steps=None, theme=None, step=CAST_STEP, strict=False,
                progress=None, hover=False, registry=None, watch=None):
    """Play the tour headless on a made-up clock and write it to ``path``
    as an asciicast v2 file; see the module text.

    ``size``      (cols, rows) of the demo that is recorded
    ``steps``     a script, or a function of the recording app returning
                  one (the whole tour by default)
    ``theme``     theme key of the recording
    ``step``      seconds of the made-up clock per frame, at least
    ``progress``  called with 0..1 now and then, on the real clock
    ``hover``     ``App.hover`` of the app that asked (``App.run`` sets a
                  process-wide switch from it; this keeps it as it was)
    ``watch``     called as ``watch(app, tour)`` once per pass of the
                  recording app's loop (a test reads the screen there)
    ``path``      None writes no file

    Returns a dict: ``path``, ``bytes``, ``seconds`` (length of the
    recording), ``events``, ``steps``, ``pages`` (ids in the order they
    were opened), ``ended`` (the script ran to its end) and ``errors``."""
    from . import build

    cols, rows = size
    clock = _Clock()
    app = build(cols, rows, static=True, registry=registry)
    transport = CastTransport(cols, rows, clock, step=step)
    app.transport = transport
    # Built static (no page transition, nothing asked of the terminal), then
    # set going on the made-up clock: the pages animate by app.clock().
    app.static = False
    app.recording = True                    # no wall clock, no worker's pace in what it draws
    app.idle_seconds = None                 # and no screensaver over the last frames
    app.clock = clock
    app.hover = bool(hover)
    app.EOF_EMPTY_BATCHES = float("inf")    # read_events never blocks: that is no dead stdin
    if theme is not None:
        app.set_theme(theme)
    app.pm.refresh()
    _tape.install(app)                      # the recording records itself too (Rewind)
    script = steps(app) if callable(steps) else steps
    tour = Tour(app, steps=script, clock=clock, strict=strict)
    limit = 3.0 * duration(tour.steps) + 120.0
    patch = _made_up_time(clock)

    def close():
        transport.closing = True
        app.quit()

    def each_pass(tp):
        if not tp.closing and (not tour.alive or clock.t > limit):
            tour.stop()
            close()
        if watch is not None:
            watch(app, tour)
        if progress is not None and tp.passes % 25 == 0:
            patch.real(progress, min(1.0, tour.index / max(1, len(tour.steps))))

    tour.on_end = lambda _tour: close()
    transport.each_pass = each_pass
    tour.start()
    # The library seeds its reveal effects from the ``random`` module: for
    # the length of the recording that generator starts from a fixed state.
    dice = random.getstate()
    random.seed(CAST_SEED)
    try:
        with patch:
            app.run()
    finally:
        random.setstate(dice)
        tour.stop()
    events = size_ = 0
    if path is not None:
        events = write_cast(path, transport.frames, (cols, rows))
        size_ = os.path.getsize(path)
    return {"path": path, "bytes": size_, "seconds": clock.t, "events": events,
            "steps": len(tour.steps), "pages": list(tour.visited), "ended": tour.ended,
            "errors": list(tour.errors)}


def _size_text(n):
    if n >= 1 << 20:
        return "%.1f MB" % (n / float(1 << 20))
    return "%d KB" % max(1, n // 1024)


def record(app, path=None, steps=None):
    """Tour, Record: write the tour to ``path`` (``conui-tour.cast`` in the
    current directory) and say where it went in a toast. Asks before it
    overwrites a file. ``steps`` is a script, as for ``record_cast`` (the
    whole tour by default). Returns the path, or None when nothing was
    written."""
    t = i18n.t
    if path is None:
        path = os.path.join(os.getcwd(), CAST_NAME)
    path = os.path.abspath(path)
    name = os.path.basename(path)
    if os.path.exists(path) and not app.confirm(t("demo.tour.record.title"),
                                                t("demo.tour.record.over", name=name)):
        return None
    stop(app)
    live = not getattr(app, "static", False)

    def show(share):
        # The app that asked stands still while the other one plays.
        app.flash(t("demo.tour.record.busy", pct=int(share * 100)))
        app.repaint()

    if live:
        show(0.0)
    try:
        info = record_cast(path, steps=steps,
                           theme=app.theme_key if app.theme_key in THEMES else None,
                           progress=show if live else None, hover=app.hover)
    except Exception as e:  # noqa: BLE001 (said in a toast, not hidden)
        app.flash("")
        app.toast(t("demo.tour.record.failed", error="%s: %s" % (type(e).__name__, e)),
                  "danger", 6)
        return None
    app.flash("")
    mins, secs = divmod(int(round(info["seconds"])), 60)
    app.toast(t("demo.tour.record.done", path=path, size=_size_text(info["bytes"]),
                time="%d:%02d" % (mins, secs)), "success", 8)
    return path
