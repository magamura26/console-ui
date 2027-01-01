"""The hotlist (Ctrl+D) and the folder shortcuts (bookmarks 0 to 9).

State file ``hotlist``, the format of conmux::

    {"version": 1, "entries": [{"name": "work", "path": "D:\\\\work"}],
     "bookmarks": {"6": "D:\\\\work"}}

``path`` is a location text. The file is read again before every change and
written at once, on a worker thread, so two running ConNAVs do not undo each
other's entries. Nothing here looks up the folder of an entry: one is opened
when the user picks it. Only the field of the location lists folders, to
complete what is typed. A field of a form shows a name or a location through
``text.shown``; the location itself is kept apart from it.

In the list: Enter goes there, Ins adds the folder of the active panel, Del
removes, F4 changes name and location, ``b`` makes the entry a bookmark (it
asks for the digit), a digit goes to that bookmark. Ctrl+6 to Ctrl+0 go to
the bookmarks 6 to 0 from the panels (Ctrl+1 to Ctrl+5 are the view modes).
"""
import collections
import threading

from console_ui.dialogs import form_dialog
from console_ui.screen import display_width

from .. import text
from ..core import places, state
from ..ui.pick import pick
from . import fileops

__all__ = ["Hotlist", "MAX_ENTRIES", "MENU_ENTRIES", "load", "register"]

STATE = "hotlist"
DIGITS = "0123456789"
#: Entries the hotlist takes; a file that has more is left as it is.
MAX_ENTRIES = 1000
#: Entries of the hotlist in the location menu. The dialog has all of them.
MENU_ENTRIES = 30
KEYS = ("INSERT", "DELETE", "F4", "b") + tuple(DIGITS)


def load():
    """The hotlist as the file has it now; an entry that is none is left
    out."""
    data = state.load(STATE)
    data = data if isinstance(data, dict) else {}
    entries, marks = data.get("entries"), data.get("bookmarks")
    return {
        "version": 1,
        "entries": [{"name": str(e.get("name") or e["path"]), "path": e["path"]}
                    for e in (entries if isinstance(entries, list) else [])
                    if isinstance(e, dict) and isinstance(e.get("path"), str) and e["path"]],
        "bookmarks": {k: v for k, v in (marks if isinstance(marks, dict) else {}).items()
                      if k in tuple(DIGITS) and isinstance(v, str) and v}}


class Hotlist:
    """The hotlist of a running ConNAV.

    A change is a function that takes the data and alters it. It is applied
    at once to what the dialog shows, and to the file, read again, on a
    worker thread. ``finish`` writes what is left when ConNAV ends."""

    def __init__(self, app):
        self.app = app
        self._view = None                       # the data with the changes under way, or None
        self._waiting = collections.deque()     # changes no worker has taken yet
        self._out = 0                           # workers that have not reported
        self._why = None                        # a failure nobody was told of
        self._lock = threading.Lock()

    def now(self):
        return load() if self._view is None else self._view

    def change(self, fn):
        old = self.now()
        view = dict(old, entries=list(old["entries"]), bookmarks=dict(old["bookmarks"]))
        fn(view)
        self._view = view
        self._waiting.append(fn)
        self._out += 1
        self.app.work(self._write, done=self._written, failed=self._written)

    def _write(self):
        """Apply the changes that wait to the file. On any thread."""
        with self._lock:
            hot, n = None, 0
            while self._waiting:
                hot = load() if hot is None else hot
                self._waiting.popleft()(hot)
                n += 1
            if n:
                self._why = state.save(STATE, hot)

    def _written(self, failure):
        self._out -= 1
        why, self._why = self._why if failure is None else str(failure), None
        if not self._out:
            self._view = None                   # the file has it all, or it never will
        if why is not None:
            self.app.say(text.t("state.not_saved", why=why), "danger", 6)

    def finish(self, app):
        """The end of the run: the workers report to nobody any more."""
        self._write()
        if self._why is not None:
            app.save_errors.append(self._why)

    # ---- the commands ---------------------------------------------------------------
    def add(self, app, pane):
        """Put the folder of the pane into the hotlist."""
        at = pane.location
        if len(self.now()["entries"]) >= MAX_ENTRIES:
            app.say(text.t("hotlist.full", count=MAX_ENTRIES), "warning")
            return
        entry = _entry(app, text.t("hotlist.add"), places.own_name(app.core, at) or at, at, at)
        if entry is not None:
            self.change(lambda hot: hot["entries"].append(entry))

    def go_bookmark(self, app, pane, digit, hot=None):
        """Go to a bookmark: of ``hot``, the data on the screen, or of the
        file."""
        at = (hot or self.now())["bookmarks"].get(digit)
        if at is None:
            app.say(text.t("bookmark.none", digit=digit))
        else:
            pane.go(at, trust=places.PICKED)

    def set_bookmark(self, app, digit, path):
        self.change(lambda hot: hot["bookmarks"].__setitem__(digit, path))
        app.say(text.t("bookmark.set", digit=digit, path=path))

    def replace(self, entry, new):
        """Put ``new`` in the place of ``entry``, or take that out (None).
        It is found by what it is: its row may be another one by now."""
        def fn(hot):
            if entry in hot["entries"]:
                i = hot["entries"].index(entry)
                hot["entries"][i:i + 1] = [] if new is None else [new]
        self.change(fn)

    def show(self, app, pane):
        """Ctrl+D, until a folder is picked or Escape."""
        at = 0
        while True:
            hot = self.now()
            got = pick(app, text.t("hotlist.title"), _rows(hot), at, KEYS,
                       text.t("hotlist.hint"))
            if got is None:
                return
            key, index = got
            at = index or 0
            entry = None if index is None else hot["entries"][index]
            here = pane.location
            if key == "ENTER":
                pane.go(entry["path"], trust=places.PICKED)
                return
            if key in DIGITS:
                self.go_bookmark(app, pane, key, hot)
                return
            if key == "INSERT":
                self.add(app, pane)
                at = len(hot["entries"])
            elif key == "b":
                said = app.input_box(text.t("bookmark.title"), text.t("bookmark.prompt"), "")
                if said and said.strip() in tuple(DIGITS):
                    self.set_bookmark(app, said.strip(), entry["path"] if entry else here)
            elif entry is not None:
                new = None
                if key == "F4":
                    new = _entry(app, text.t("hotlist.edit"), entry["name"], entry["path"], here)
                    if new is None:
                        continue
                self.replace(entry, new)

    def places(self, _app):
        """The bookmarks and the first of the hotlist, for the location
        menu."""
        hot = self.now()
        out = [("%s  %s" % (digit, path), path)
               for digit, path in sorted(hot["bookmarks"].items())]
        entries = hot["entries"]
        if len(entries) > MENU_ENTRIES:
            # ahead of them: a menu does not scroll to a row that is no choice
            out.append((text.t("hotlist.first", shown=MENU_ENTRIES, count=len(entries)), None))
        return out + [(e["name"], e["path"]) for e in entries[:MENU_ENTRIES]]


def _entry(app, title, name, path, base):
    """Ask for name and location of an entry: ``{"name", "path"}`` or None.
    The location is brought into its normal form and not looked up; one that
    was left as it was is ``path``, whatever the field could show of it."""
    field, place = fileops.folder_field(app, base, "path", text.t("hotlist.path"),
                                        text.shown(path), title,
                                        fileops.Known((path, None)))

    def path_of(result):
        return place(result["path"])[0]

    def wrong(result):
        try:
            if result["path"].strip():
                path_of(result)
                return None
        except (app.core.EngineError, UnicodeError, ValueError):
            pass
        return text.error("invalid-name")

    got = form_dialog(app, title, [
        {"id": "name", "kind": "text", "label": text.t("hotlist.name"),
         "value": text.shown(name)}, field],
        validate=wrong)
    if got is None:
        return None
    at = path_of(got)
    return {"name": got["name"].strip() or text.shown(at), "path": at}


def _rows(hot):
    """The rows of the dialog: digit and name stay, a long path loses its
    beginning."""
    digit_of = {}
    for digit, path in sorted(hot["bookmarks"].items(), reverse=True):
        digit_of[path] = digit
    names = [text.shown(e["name"]) for e in hot["entries"]]
    wide = min(max([display_width(n) for n in names] or [0]), 24)
    return [("%s  %s%s  " % (digit_of.get(e["path"], " "), n, " " * (wide - display_width(n))),
             e["path"]) for n, e in zip(names, hot["entries"])]


def register(app):
    hotlist = Hotlist(app)
    app.location_providers.append(hotlist.places)
    app.save_hooks.append(hotlist.finish)
    app.add_command("hotlist.show", hotlist.show, keys=("CTRL_D",), menu="commands/41")
    app.add_command("hotlist.add", hotlist.add, menu="commands/42")
    for n, digit in enumerate("67890"):
        app.add_command("bookmark.go_" + digit,
                        lambda app, pane, digit=digit: hotlist.go_bookmark(app, pane, digit),
                        keys=("CTRL_" + digit,), menu="commands/%d" % (60 + n))
