"""
nav.py: how the demo gets from page to page.

``demo.build()`` installs one ``Nav`` on every app it makes (``app.nav``),
so the live demo, a test, a thumbnail in an ``AppView`` and ``--check`` all
navigate alike. Everything here is generated from ``app.registry``; there is
no page list to keep in step.

Menu bar
--------
``Features``, ``Use cases``, ``Lab``, ``Tour``, then the stock system menu.
A section menu lists its pages and ends with ``Home``. The first nine pages
of the section the current page belongs to show their ``Alt+digit`` hint.

Keys
----
==================  =====================================================
``Ctrl+P``          the command palette over Home and every page
``F2``              Home
``Alt+Left/Right``  the previous / next page in registry order; Home sits
                    between the last page and the first
``Alt+1`` .. ``9``  the first nine pages of the current section (on Home:
                    the section the highlight is in). Not in the Windows
                    console, see ``DIGIT_KEYS``.
``Esc``             back to the previous page; Home is the root, so Esc
                    never quits. A page may take it first, see below.
==================  =====================================================

The library handles Tab, Shift+Tab, Ctrl+Q, Ctrl+C, F10, F1 and the Alt
letters of the menu bar (``Alt+F``, ``Alt+U``, ``Alt+L``, ``Alt+T``) by
itself; a page cannot have those either.

A page that wants keys before its widgets
-----------------------------------------
``app.key_capture`` belongs to ``Nav``. A page adds its own capture to the
chain instead of assigning the attribute:

    from demo import nav

    def enter(self, app):
        nav.push_capture(app, self.view.capture_key)     # fn(app, key)

    def leave(self, app):
        nav.pop_capture(app, self.view.capture_key)

A capture returns the key to pass it on (or another key to rewrite it) and
None when it handled it. The capture pushed last is asked first and the
keys in the table above come last, so a page can take any of them; a
capture that takes everything should still pass ``F2`` on. A capture whose
page is no longer the mounted one is dropped by itself.

``push_capture(app, fn, sticky=True)`` is for the app, not for a page (the
tour uses it): the capture stays across page changes until it is popped and
is asked before every page's capture. While a dialog is open nothing but
the sticky captures sees a key: the library offers a dialog's keys to
``app.key_capture`` only with ``App.capture_modals`` on, which the tour
sets while it plays, and a page's capture and the keys in the table above
are not meant for a dialog.

Esc is not a captured key (the library calls ``app.on_escape`` for it). A
page that has something of its own to close defines ``escape(app)`` and
returns True when it did; otherwise Esc goes back.

Tour
----
The Tour menu and ``--tour`` call ``demo.tour.play(app)``, ``stop(app)``,
``record(app)`` and ``set_speed(app, factor)`` (``Nav.tour(action, ...)``).
Without ``demo/tour.py`` (or without the function) a toast says the tour
arrives later. The speed the menu marks is ``app.tour_speed``. While a tour
plays (``app.tour`` is set) the status row names the tour's keys.

Status row
----------
The library writes the focused widget's kind and hint at the left of the
status row and ``App.STATUS_KEYS`` at the right, and does not cut either: a
long hint and a long key list run into each other on a narrow terminal. So
``Nav.status_keys()`` hands out the longest of its texts that leaves
``STATUS_GAP`` blank columns after the hint: ``demo.nav.status``, then
``demo.nav.status.1``, ``.2`` ... (each shorter than the one before), then
nothing. The tour's keys (``demo.nav.status.tour``) shrink the same way.
"""
import importlib
import importlib.util
import sys

from console_ui import i18n
from console_ui.app import HINTS
from console_ui.screen import display_width
from console_ui.themes import ordered as _ordered_themes
from console_ui.widgets import parse_hotkey

from . import registry as _registry

__all__ = ["Nav", "HOME", "CHECK_SIZES", "DIGIT_KEYS", "TOUR_SPEEDS", "STATUS_GAP", "install", "of",
           "push_capture",
           "pop_capture", "go", "home", "back", "step", "palette", "page_title",
           "section_title", "tour_module", "list_lines", "check", "theme_keys"]

#: The id ``app.open`` and ``go`` take for the Home page.
HOME = "home"

#: Terminal sizes ``--check`` builds every page at.
CHECK_SIZES = ((100, 30), (80, 24))

#: Does the keyboard deliver ``Alt+digit`` as its own key? The Windows
#: console backend reports the plain digit, so there the ``Alt+1`` .. ``9``
#: hints are left out of the menus and the palette; the menus and ``Ctrl+P``
#: reach the same pages.
DIGIT_KEYS = sys.platform != "win32"

#: The tour's speed factors, as the Tour menu lists them: ``(factor, the
#: string key of its menu item)``.
TOUR_SPEEDS = ((0.5, "half"), (1.0, "normal"), (2.0, "double"))

#: Blank columns the status row keeps between the focused widget's hint and
#: the keys at the right.
STATUS_GAP = 2

# The "page" of a sticky capture: it belongs to the app, not to a page.
_ALWAYS = object()

_STEP = {"ALT_LEFT": -1, "ALT_RIGHT": 1}
#: Keys that wake the screensaver and are still acted on.
_QUIT = ("CTRL_Q", "CTRL_C")
_DIGITS = {"ALT_%d" % n: n - 1 for n in range(1, 10)}


def page_title(info):
    """Menu text of a page: its ``title`` (an ``"@key"`` is looked up),
    else its id."""
    return str(i18n.resolve(info.title) or info.id)


def page_blurb(info):
    """The one line that describes a page ('' when it has none)."""
    return str(i18n.resolve(info.blurb) or "")


def section_label(section):
    """Menu-bar label of a section, ``&`` accelerator included."""
    return i18n.t("demo.nav.section." + section)


def section_title(section):
    """Name of a section as plain text."""
    return parse_hotkey(section_label(section))[0]


def _accelerate(items, used=""):
    """Give each item's label an ``&`` in front of its first letter no
    other item has taken (``used`` are letters taken already)."""
    taken = set(used.lower())
    for item in items:
        name = item["label"].replace("&", "")
        item["label"] = name
        for i, ch in enumerate(name):
            if ch.isalnum() and ch.lower() not in taken:
                taken.add(ch.lower())
                item["label"] = name[:i] + "&" + name[i:]
                break
    return items


class Nav:
    """The menus, keys and history of one demo app; see the module text."""

    def __init__(self, app):
        self.app = app
        self._captures = []         # [(fn, the page it was pushed for)]
        self._bar = (None, [])      # (what it was built from, the menu bar)

    # ---- where we are -------------------------------------------------------
    def registry(self):
        return self.app.registry if self.app.registry is not None else ()

    def current_id(self):
        """Id of the mounted page: ``"home"``, a registry id, or None for a
        page that came from neither."""
        page = self.app.current_page()
        if page is not None and page is self.app.home:
            return HOME
        info = getattr(page, "info", None)
        return getattr(info, "id", None)

    def section(self):
        """The section ``Alt+digit`` works in: the current page's, on Home
        the one its highlight is in."""
        page = self.app.current_page()
        info = getattr(page, "info", None)
        found = getattr(info, "section", None) or getattr(page, "section", None)
        return found if found in _registry.SECTIONS else _registry.SECTIONS[0]

    def pages(self, section=None):
        reg = self.registry()
        if not reg:
            return []
        return reg.pages() if section is None else reg.by_section(section)

    def ring(self):
        """Home, then every page id in registry order."""
        return [HOME] + [p.id for p in self.pages()]

    # ---- going places -------------------------------------------------------
    def go(self, page_id):
        """Open a page by id (``"home"`` for Home). False when the current
        page vetoed it; KeyError for an unknown id."""
        if page_id == self.current_id():
            return True
        return self.app.open(page_id)

    def home(self):
        return self.go(HOME)

    def step(self, d):
        """The page ``d`` places on in ``ring()``, around the ends."""
        ring = self.ring()
        cur = self.current_id()
        at = ring.index(cur) if cur in ring else 0
        return self.go(ring[(at + d) % len(ring)])

    def nth(self, n):
        """The ``n``-th page (from 0) of the current section. False when
        the section has no such page."""
        pages = self.pages(self.section())
        if not 0 <= n < len(pages):
            return False
        self.go(pages[n].id)
        return True

    def back(self):
        """The previous page; Home when there is none. On Home: nothing."""
        app = self.app
        if app.current_page() is app.home:
            return False
        if not app.pm.back():
            app.open(HOME)
        return True

    def escape(self, app=None):
        """``app.on_escape``: the page's own ``escape(app)`` first, then
        ``back()``. Always True, so Esc never falls through to a quit."""
        app = self.app
        page = app.current_page()
        hook = getattr(page, "escape", None)
        if callable(hook) and not getattr(page, "guarded", False) and hook(app):
            return True
        self.back()
        return True

    # ---- keys ---------------------------------------------------------------
    def push_capture(self, fn, page=None, sticky=False):
        """Put ``fn(app, key)`` at the front of the capture chain for as
        long as ``page`` (the mounted page by default) stays mounted.
        ``sticky=True``: until it is popped, whatever page is mounted, and
        in front of every capture that is not sticky."""
        if sticky:
            page = _ALWAYS
        elif page is None:
            page = self.app.current_page()
        self._captures.append((fn, page))
        return fn

    def pop_capture(self, fn=None):
        """Take ``fn`` out of the chain (the one pushed last when None).
        True when one was removed."""
        caps = self._captures
        for i in range(len(caps) - 1, -1, -1):
            if fn is None or caps[i][0] == fn:
                del caps[i]
                return True
        return False

    def captures(self, sticky=None):
        """The live captures, the one asked first first: the sticky ones,
        then the page's. ``sticky`` True or False gives only that kind."""
        page = self.app.current_page()
        self._captures = [c for c in self._captures
                          if c[1] is _ALWAYS or c[1] is None or c[1] is page]
        back = list(reversed(self._captures))
        first = [fn for fn, owner in back if owner is _ALWAYS]
        rest = [fn for fn, owner in back if owner is not _ALWAYS]
        if sticky is None:
            return first + rest
        return first if sticky else rest

    def capture(self, app, key):
        """``app.key_capture``: the screensaver, the sticky captures, the
        pages' captures, then the demo's keys. A key that wakes the
        screensaver is spent (Ctrl+Q and Ctrl+C still quit). A key read by a
        dialog (the library hands it over only with ``App.capture_modals``
        on) stops after the sticky captures."""
        saver = getattr(app, "saver", None)
        if saver is not None and saver.key(key):
            return key if key in _QUIT else None
        for fn in self.captures(sticky=True):
            key = fn(app, key)
            if key is None:
                return None
        if app.overlay is not None:
            return key
        for fn in self.captures(sticky=False):
            key = fn(app, key)
            if key is None:
                return None
        if key == "CTRL_P":
            self.palette()
        elif key == "F2":
            self.home()
        elif key in _STEP:
            self.step(_STEP[key])
        elif key in _DIGITS:
            if not self.nth(_DIGITS[key]):
                return key
        else:
            return key
        return None

    def status_keys(self):
        """The keys named at the right of the status row: the tour's while
        one plays, the way to the page's help while F1 holds a tooltip up
        (``DemoApp.show_help``), else the demo's; the longest text that
        fits beside the
        focused widget's hint (see the module text), "" when none does."""
        base = "demo.nav.status"
        if getattr(self.app, "tour", None) is not None:
            base += ".tour"
        elif getattr(self.app, "tip_up", False):
            base += ".tip"
        room = self.status_room()
        for text in self.status_texts(base):
            if display_width(text) <= room:
                return text
        return ""

    @staticmethod
    def status_texts(base="demo.nav.status"):
        """The texts ``status_keys`` chooses from, the longest first: the
        string ``base`` and its shorter forms ``base.1``, ``base.2`` ..."""
        texts, n = [i18n.t(base)], 1
        while i18n.has("%s.%d" % (base, n)) or i18n.has("%s.%d" % (base, n), "en"):
            texts.append(i18n.t("%s.%d" % (base, n)))
            n += 1
        return texts

    def status_left(self):
        """Columns the left part of the status row takes: the focused
        widget's kind and its hint, found the way the library finds it (the
        widget's ``status_hint``, its ``hint`` key or the one of its kind in
        ``console_ui.app.HINTS``, else the first line of a plain tooltip)."""
        w = self.app.focused()
        if w is None:
            return 0
        hint = getattr(w, "status_hint", None)
        if hint:
            hint = str(hint)
        else:
            key = getattr(w, "hint", "") or HINTS.get(w.kind, "")
            if key:
                hint = i18n.t(key)
            else:
                tip = getattr(w, "tooltip", None)
                if isinstance(tip, (list, tuple)):
                    tip = tip[0] if tip else ""
                lines = str(tip).splitlines() if tip and not callable(tip) else []
                hint = lines[0] if lines and lines[0].strip() else ""
        return 2 + display_width(str(w.kind).upper()) + display_width(hint)

    def status_room(self):
        """Columns the keys may take: the row less the hint, the gap after
        it and the two columns the library leaves at the right edge."""
        return self.app.cols - 2 - self.status_left() - STATUS_GAP

    # ---- command palette ----------------------------------------------------
    def commands(self):
        """``[(label, callback, keys)]`` for ``command_palette``: Home, then
        every page."""
        cmds = [(i18n.t("demo.nav.palette.home"), self._goer(HOME), "F2")]
        current, digits = self.section(), DIGIT_KEYS
        for section in _registry.SECTIONS:
            name = section_title(section)
            for n, info in enumerate(self.pages(section)):
                label = i18n.t("demo.nav.palette.page", title=page_title(info), section=name)
                keys = "Alt+%d" % (n + 1) if digits and section == current and n < 9 else ""
                cmds.append((label, self._goer(info.id), keys))
        return cmds

    def palette(self):
        self.app.command_palette(self.commands(), title=i18n.t("demo.nav.palette.title"))

    def _goer(self, page_id):
        return lambda app: self.go(page_id)

    # ---- menu bar -----------------------------------------------------------
    def menubar(self):
        """The menus in front of the system menu. Built again only when the
        registry, the language or the current section changed."""
        reg = self.registry()
        key = (id(reg), tuple(p.id for p in reg), i18n.lang, self.section(), DIGIT_KEYS,
               self.tour_speed())
        if self._bar[0] != key:
            self._bar = (key, self._build_menubar())
        return self._bar[1]

    def _build_menubar(self):
        current = self.section()
        home_label = i18n.t("demo.nav.home")
        reserved = parse_hotkey(home_label)[2] or ""
        bar = []
        for section in _registry.SECTIONS:
            items = []
            for n, info in enumerate(self.pages(section)):
                item = {"label": page_title(info), "action": self._goer(info.id)}
                if DIGIT_KEYS and section == current and n < 9:
                    item["hint"] = "Alt+%d" % (n + 1)
                items.append(item)
            _accelerate(items, reserved)
            if not items:
                items = [{"label": i18n.t("demo.nav.empty"), "disabled": True}]
            items += [{"sep": True},
                      {"label": home_label, "hint": "F2", "action": self._goer(HOME)}]
            bar.append((section_label(section), items))
        items = [{"label": i18n.t("demo.nav.tour." + action), "action": self._tourer(action)}
                 for action in ("play", "stop", "record")]
        items.append({"sep": True})
        now = self.tour_speed()
        for factor, name in TOUR_SPEEDS:
            items.append({"label": i18n.t("demo.nav.tour.speed." + name),
                          "hint": "●" if factor == now else "",
                          "action": self._tourer("set_speed", factor)})
        bar.append((i18n.t("demo.nav.tour"), items))
        return bar

    # ---- tour ---------------------------------------------------------------
    def tour(self, action, *args):
        """Call ``demo.tour.<action>(app, *args)``. Without that module or
        that function: a toast, and False."""
        fn = getattr(tour_module(), action, None)
        if not callable(fn):
            self.app.toast(i18n.t("demo.nav.tour.later"), "info")
            return False
        fn(self.app, *args)
        return True

    def tour_speed(self):
        """The tour's speed factor (``app.tour_speed``; 1.0 when unset)."""
        return getattr(self.app, "tour_speed", 1.0)

    def _tourer(self, action, *args):
        return lambda app: self.tour(action, *args)


def tour_module():
    """The ``demo.tour`` module, or None while the demo has none."""
    name = __name__.rpartition(".")[0] + ".tour"
    try:
        if importlib.util.find_spec(name) is None:
            return None
    except (ImportError, ValueError):
        return None
    return importlib.import_module(name)


# --------------------------------------------------------------------------- #
# the app-level API
# --------------------------------------------------------------------------- #
def install(app):
    """Give ``app`` its ``Nav``: the menu bar, ``key_capture`` and
    ``on_escape``. Called by ``demo.build()``; calling it again keeps the
    ``Nav`` the app has."""
    nav = getattr(app, "nav", None)
    if nav is None:
        nav = app.nav = Nav(app)
    app.key_capture = nav.capture
    app.on_escape = nav.escape
    return nav


def of(app):
    """The ``Nav`` of ``app``, installed on first use."""
    return getattr(app, "nav", None) or install(app)


def push_capture(app, fn, page=None, sticky=False):
    """Add ``fn(app, key)`` in front of the demo's keys; see the module text."""
    return of(app).push_capture(fn, page, sticky)


def pop_capture(app, fn=None):
    """Remove a capture added with ``push_capture``."""
    return of(app).pop_capture(fn)


def go(app, page_id):
    return of(app).go(page_id)


def home(app):
    return of(app).home()


def back(app):
    return of(app).back()


def step(app, d):
    return of(app).step(d)


def palette(app):
    return of(app).palette()


# --------------------------------------------------------------------------- #
# command line
# --------------------------------------------------------------------------- #
def theme_keys():
    """The theme keys ``--theme`` takes, in the Theme dialog's order."""
    return list(_ordered_themes())


def list_lines(registry=None):
    """One ``id  section  title`` line per page, in menu order."""
    reg = registry if registry is not None else _registry.discover()
    pages = reg.pages()
    wide = max([len(p.id) for p in pages] + [2])
    return ["%-*s  %-8s  %s" % (wide, p.id, p.section, page_title(p)) for p in pages]


def check(registry=None, sizes=CHECK_SIZES, out=print):
    """Build Home and every page headless at each of ``sizes`` and compose
    one frame. Writes one line per page through ``out`` and returns how
    many pages raised."""
    from console_ui.testing import Harness

    from . import build

    reg = registry if registry is not None else _registry.discover()
    ids = [HOME] + [p.id for p in reg.pages()]
    wide = max(len(i) for i in ids)
    failed = 0
    for page_id in ids:
        notes, ok = [], True
        for cols, rows in sizes:
            try:
                app = build(cols, rows, static=True, page=page_id, registry=reg)
                Harness(app, size=(cols, rows)).frame()
                card = getattr(app.current_page(), "guarded", False)
                notes.append("%dx%d%s" % (cols, rows, " (size card)" if card else ""))
            except Exception as e:  # noqa: BLE001 (the point is to report it)
                ok = False
                notes.append("%dx%d %s: %s" % (cols, rows, type(e).__name__, e))
        failed += not ok
        out("%-4s  %-*s  %s" % ("ok" if ok else "FAIL", wide, page_id, "  ".join(notes)))
    return failed
