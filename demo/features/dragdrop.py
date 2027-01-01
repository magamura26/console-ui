"""
dragdrop.py: drag and drop between two file lists in floating windows.

The page holds one small app of its own, shown by a kit ``AppView``, so it
can have the key bar at the bottom (``App.chrome = "hotkeys"``) while the
demo keeps its menu and status rows. In that app a ``Desk`` holds two
windows, each with a ``FileList`` over a ``Shelf``: a row source kept in
memory, defined here. Nothing reads a file system.

What is shown:

* ``FileList.drag_payload`` and ``FileList.on_dropped``: a press on the row
  under the cursor, or on a marked row, and a movement of two cells start a
  drag of that row, or of the marked rows. Each list opens with its cursor
  on a file, so the first drag works at once; a click puts the cursor on
  another file. The row or the list under the pointer is highlighted while
  it would take the drop. A drop on a list moves the names there; a drop on
  a folder row puts them into the folder, which counts what it got.
* ``App.hotkeys_status``: the last drop, at the right end of the key bar.
* ``Window.badge``: the window that got the last drop carries its count.
* ``Desk.snapshot`` and ``Desk.apply``: "Remember layout" keeps where the
  windows are (in the page's state, no file), "Restore layout" puts them
  back.
* the action ``window.move_size``: the arrow keys move the top window,
  Shift+arrows size it, and the key bar shows the hint of the mode.

The entries of the key bar are pressed with the mouse or with their keys.
"""
from console_ui import App, i18n
from console_ui.widgets_files import DIR, FileList
from console_ui.widgets_layout import Flex
from console_ui.widgets_window import Desk, Window

from demo.kit.appview import AppView
from demo.kit.page import DemoPage
from demo.kit.widgets import Line
from demo.registry import PageInfo

__all__ = ["DragDropPage", "Shelf", "FILES", "FOLDERS", "KEYS", "PAGE"]

#: The file names each list starts with.
FILES = (("notes.txt", "todo.md", "report.pdf", "budget.xlsx", "photo.png", "song.flac"),
         ("draft.txt", "plan.md", "invoice.pdf", "logo.svg", "backup.zip", "build.log"))
#: The folder rows of each list. A folder's name in a source is this word;
#: the list shows the text the page's string table has for it.
FOLDERS = (("inbox", "archive"), ("shared", "trash"))
#: The keys of the key bar: remember the layout, restore it, move with keys.
KEYS = ("F3", "F4", "F7")
#: The extra column of the lists: how much a folder got.
COLUMN = "items"


def _t(key, **kw):
    return i18n.t("demo.dragdrop." + key, **kw)


class Shelf:
    """A row source in memory (see ``console_ui.widgets_files``): the folder
    rows first, then the file rows, each in the order they came.

    ``folders`` is a list of ``[name, count]``, ``files`` a list of names.
    Every change moves ``epoch`` and ``gen``, as the contract of a source
    that changes by itself asks."""

    def __init__(self, folders, files):
        self.folders = [[name, 0] for name in folders]
        self.files = list(files)
        self.epoch = 0
        self.gen = 0

    # ---- the contract ----------------------------------------------------
    def count(self):
        return len(self.folders) + len(self.files)

    def row(self, i):
        n = len(self.folders)
        if i < n:
            return (self.folders[i][0], None, None, None, DIR)
        return (self.files[i - n], None, None, None, 0)

    def index_of(self, name):
        for i, folder in enumerate(self.folders):
            if folder[0] == name:
                return i
        if name in self.files:
            return len(self.folders) + self.files.index(name)
        return None

    def columns(self):
        return [(COLUMN, _t("col.items"), 7, "number", None)]

    def cell(self, i, column):
        if column == COLUMN and i < len(self.folders):
            return self.folders[i][1]
        return ""

    # ---- what a drop does --------------------------------------------------
    def is_folder(self, name):
        return any(folder[0] == name for folder in self.folders)

    def _changed(self):
        self.epoch += 1
        self.gen += 1

    def take(self, names):
        """Remove the files called ``names``; returns those that were here."""
        gone = [name for name in names if name in self.files]
        if gone:
            self.files = [name for name in self.files if name not in gone]
            self._changed()
        return gone

    def add(self, names):
        """Append the files called ``names`` (one that is here stays once)."""
        new = [name for name in names if name not in self.files]
        if new:
            self.files.extend(new)
            self._changed()

    def fill(self, folder, n):
        """Count ``n`` more files in the folder row called ``folder``."""
        for entry in self.folders:
            if entry[0] == folder:
                entry[1] += n
                self._changed()
                return True
        return False


class _View(AppView):
    """The view of this page: F1 stays with the demo, which shows the help
    of the page; every other key goes to the app in the view."""

    def on_key(self, key, app):
        if key == "F1":
            return False
        return super().on_key(key, app)


class DragDropPage(DemoPage):
    """Two file lists in windows on a desk, in an app with a key bar; see
    the module text."""

    title = "@demo.dragdrop.title"
    help = "@demo.dragdrop.help"
    min_size = (80, 18)
    tick_interval = 0.1

    view = desk = lists = said = root = None

    # ---- the data, kept over a remount ------------------------------------------
    def shelves(self):
        st = self.state
        if "shelves" not in st:
            st["shelves"] = [Shelf(FOLDERS[side], FILES[side]) for side in (0, 1)]
        return st["shelves"]

    def shown(self, side, name):
        """The text a list draws for ``name``: a folder's word in the
        language that is on, a file's name as it is."""
        return _t("folder." + name) if self.shelves()[side].is_folder(name) else name

    def texts(self):
        """``(line, status)``: what the last action was, for the line above
        the desk and for the key bar, in the language that is on."""
        last = self.state.get("last")
        if last is None:
            return _t("start"), None
        if last[0] != "dropped":
            return _t(last[0]), _t("status." + last[0])
        _kind, names, side, folder = last
        window = _t("win." + ("left", "right")[side])
        where = window if folder is None else "%s / %s" % (window, _t("folder." + folder))
        what = names[0] if len(names) == 1 else _t("files", n=len(names))
        # the key bar has little room: it names the folder, or the window
        short = window if folder is None else _t("folder." + folder)
        return (_t("dropped", what=what, where=where),
                _t("status.dropped", n=len(names), where=short))

    # ---- the widgets -----------------------------------------------------------
    def content(self, app):
        self.view = _View(0, 0, 10, 4, make=self._maker(app))
        self.root = Flex(orientation="v", fill=True, sizes=[1, "1fr"],
                         children=[Line(_t("lacks")), self.view])
        self.root.x, self.root.y, self.root.w, self.root.h = app.page_rect()
        self.root.layout()
        return [self.root]

    def _maker(self, outer):
        theme = getattr(outer, "theme_key", None)

        def make(cols, rows):
            return self.build_inner(cols, rows, theme)
        return make

    def build_inner(self, cols, rows, theme=None):
        """The app the view shows: a line of text, the desk, the key bar."""
        st = self.state
        a = App(cols=cols, rows=rows, theme=theme, title=_t("title"))
        a.system_menu = False
        a.chrome = "hotkeys"
        a.shadows = False
        a.show_size = False
        a.hotkeys = [(KEYS[0], _t("key.remember")), (KEYS[1], _t("key.restore")),
                     (KEYS[2], _t("key.move"))]
        line, status = self.texts()
        a.hotkeys_status = status
        a.key_capture = self._inner_key
        x, y, w, h = a.page_rect()
        if y < 1:                       # no free row above the page area
            y, h = y + 1, h - 1
        self.said = a.add(Line(line, role="text", bg="desktopBg"))
        self.said.x, self.said.y, self.said.w, self.said.h = x + 1, y - 1, max(0, w - 2), 1
        shelves = self.shelves()
        self.lists = []
        wins = []
        boxes = ((0.04, 0.2, 0.44, 0.86), (0.96, 0.2, 0.44, 0.86))
        for side in (0, 1):
            lst = FileList(0, 0, 20, 8, source=shelves[side])
            lst.views["shelf"] = {"cols": 1, "fields": ("name", COLUMN)}
            lst.view = "shelf"
            lst.status = False
            lst.display_name = lambda name, side=side: self.shown(side, name)
            if shelves[side].files:
                # a drag starts on the row under the cursor (or a marked one)
                lst.set_cursor_name(shelves[side].files[0])
            lst.drag_payload = self._payload(side)
            lst.on_dropped = self._dropped(side)
            self.lists.append(lst)
            wins.append(Window(("left", "right")[side], _t("win." + ("left", "right")[side]),
                               lst, boxes[side], min_size=(22, 8), closable=False,
                               frame="rule", badge=st.get("badges", ("", ""))[side]))
        fresh = "windows" not in st
        self.desk = Desk(wins, memory=st.setdefault("windows", {}))
        self.desk.x, self.desk.y, self.desk.w, self.desk.h = x, y, w, max(0, h)
        a.add(self.desk)
        if fresh:
            self.desk.lift(wins[0])     # the left window is the top one at first
        a._focus_widget(self.desk)
        return a

    # ---- drag and drop ---------------------------------------------------------
    def _payload(self, side):
        def build(names, app):
            shelf = self.shelves()[side]
            files = [name for name in names if not shelf.is_folder(name)]
            if not files:
                return None             # a folder row stays where it is
            return {"names": files, "from": side}
        return build

    def _dropped(self, side):
        def dropped(payload, folder, x, y, mods, app):
            self.drop(payload, side, folder)
        return dropped

    def drop(self, payload, side, folder=None):
        """Move the files of ``payload`` to the list ``side`` (0 left,
        1 right), or into its folder row ``folder``. Returns how many
        moved."""
        shelves = self.shelves()
        origin = payload["from"]
        if folder is None and origin == side:
            self.say("same")
            return 0
        names = shelves[origin].take(payload["names"])
        if not names:
            return 0
        if folder is None:
            shelves[side].add(names)
        else:
            shelves[side].fill(folder, len(names))
        badges = ["", ""]
        badges[side] = "+%d" % len(names)
        self.state["badges"] = tuple(badges)
        if self.desk is not None:
            for key, badge in zip(("left", "right"), badges):
                win = self.desk.find(key)
                if win is not None:
                    win.badge = badge
            self.desk.invalidate()
        self.say("dropped", names, side, folder)
        return len(names)

    def say(self, *last):
        """Keep ``last`` as the last action and show it: in the line above
        the desk and at the right end of the key bar (``texts``)."""
        self.state["last"] = last
        line, status = self.texts()
        if self.said is not None:
            self.said.set_text(line)
        inner = self.view.inner if self.view is not None else None
        if inner is not None:
            inner.hotkeys_status = status
            inner.invalidate()

    # ---- the key bar -------------------------------------------------------------
    def _inner_key(self, inner, key):
        """``key_capture`` of the app in the view: the three keys of the
        key bar. A press on an entry arrives here as its key."""
        if key == KEYS[0]:
            self.remember()
        elif key == KEYS[1]:
            self.restore()
        elif key == KEYS[2]:
            self.move_with_keys()
        else:
            return key
        return None

    def remember(self):
        """Keep where the windows are: ``Desk.snapshot``."""
        self.state["layout"] = self.desk.snapshot()
        self.say("remembered")

    def restore(self):
        """Put the windows back where they were kept: ``Desk.apply``."""
        layout = self.state.get("layout")
        if layout is None:
            self.say("nothing")
            return False
        self.desk.apply(layout)
        self.say("restored")
        return True

    def move_with_keys(self):
        """Start the move/size mode for the top window: the action
        ``window.move_size``."""
        inner = self.view.inner
        inner._focus_widget(self.desk)
        return inner.run_action("window.move_size")

    # ---- the page ------------------------------------------------------------------
    def escape(self, app):
        """Esc belongs to what is going on in the view first: a drag, then
        the move/size mode (the window goes back where it was)."""
        inner = self.view.inner if self.view is not None else None
        if inner is None:
            return False
        if inner.drag is not None:
            inner.cancel_drag()
        elif self.desk is not None and self.desk.move_size is not None:
            self.desk.end_move_size(keep=False)
        else:
            return False
        inner.invalidate()
        app.invalidate()
        return True

    def tick(self, app, now):
        # The app in the view has no loop of its own. While a drag rests,
        # its timer asks the target again (a window is raised when the drag
        # stays on its taskbar entry): give it a pass of its loop.
        # False otherwise: nothing moved, and the demo composes no frame.
        inner = self.view.inner if self.view is not None else None
        if inner is None or inner.drag is None:
            return False
        self.view.tick()
        app.invalidate()
        return True


PAGE = PageInfo("dragdrop", order=105, title="@demo.dragdrop.title",
                blurb="@demo.dragdrop.blurb", factory=DragDropPage,
                tags=("drag", "drop", "files", "file list", "windows", "desk", "layout",
                      "snapshot", "key bar", "hotkeys", "badge", "move", "size"))
