"""The difference of two files, ConVU's view of it in a window of the desk.

``read_pair`` runs on a worker: it waits for the bytes of both files, and the
difference is found there, which can take a while for long texts. The window shows
what was read then; it holds no file open."""
import threading
import time

from console_ui.bytesource import PENDING
from console_ui.widgets import Widget

from .. import text
from .._convu import embed
from .fit import cut_left, cut_middle

__all__ = ["PairWindow", "TooLarge", "read_pair", "register"]

#: The most bytes of a file ConVU compares, and the seconds they may take.
LIMIT, SECONDS = 2 * 1024 * 1024, 30.0


class TooLarge(Exception):
    """One of the files is over ``LIMIT``."""


def _read(source):
    """Wait until all of ``source`` is there."""
    news = threading.Event()

    def told(_source, _what):
        news.set()

    source.subscribe(told)
    try:
        end = time.monotonic() + SECONDS
        while source.error is None and time.monotonic() < end:
            news.clear()
            if source.opened:
                if source.size > LIMIT:
                    raise TooLarge
                if source.read(0, source.size) is not PENDING:
                    return
            news.wait(0.2)
    finally:
        source.unsubscribe(told)


def read_pair(sources, names):
    """ConVU's view of the difference of two sources of the engine, which are
    closed after it. Raises ``TooLarge``, or ``ValueError`` in ConVU's words
    for what it does not compare."""
    docs = []
    try:
        for source, name in zip(sources, names):
            _read(source)
            if source.error is not None:
                raise ValueError(source.error[1])
            docs.append(embed.DocumentSession.from_source(source, name, owns_source=True))
        view = embed.compare(*docs)
        view.change_count()             # the work, before the first frame
        return view
    finally:
        for doc in docs:
            doc.close()
        for source in sources[len(docs):]:
            source.close()


class PairWindow(Widget):
    """``view`` from ``read_pair``, ``places`` the two locations."""

    kind = "connav_pair"
    stretch = "both"
    MENUS = ("pair",)
    MIN = (40, 8)
    framed = False

    def __init__(self, app, view, places):
        super().__init__(0, 0, 80, 22, focusable=False, frame="none")
        self.app, self.view, self.places = app, view, places

    def title_text(self):
        return cut_middle(text.shown(self.app.core.loc_name(self.places[0])), 24)

    def close(self):
        self.app.desk_mode.remove(self)

    def draw(self, scr, t, app, focused):
        view = self.view
        view.fit((self.x, self.y, self.w, self.h))
        half = max(8, (self.w - 8) // 2)
        view.a_title, view.b_title = (cut_left(text.shown(at), half) for at in self.places)
        app.drawing(view if focused else None, view.draw, scr, t, app, focused)

    def on_key(self, key, app):
        if app.keymap.pending:
            return False
        return self.run_key_action(key, app) or bool(self.view.on_key(key, app))

    def on_click(self, app, lx, ly, btn=0):
        self.view.on_click(app, lx, ly, btn)

    def on_wheel(self, d, app):
        return bool(self.view.on_wheel(d, app))


def register(app):
    def add(name, fn, menu, keys):
        app.add_command("pair." + name, fn, keys=keys, menu="pair/%d" % menu, scope=PairWindow)

    add("next", lambda app, win: win.view.jump(1), 10, ("n", "F7"))
    add("previous", lambda app, win: win.view.jump(-1), 11, ("N", "SHIFT_F7"))
    add("layout", lambda app, win: win.view.switch(), 20, ("m", "F2"))
    add("expand", lambda app, win: win.view.expand_all(), 21, ("e",))
    add("collapse", lambda app, win: win.view.collapse_all(), 22, ("c",))
    add("close", lambda app, win: win.close(), 90, ("ESCAPE", "F3"))
