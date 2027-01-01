"""
filepicker.py - the dialogs that choose a file by its path.

``pick`` runs the dialogs behind ``App.file_dialog``: ``_OpenPicker`` is the
Open dialog, ``_SavePicker`` the Save dialog, ``_FolderPicker`` the one that
chooses a folder, ``_Picker`` what every file dialog is built on. The field they
show the path in is ``pathfield.PathField``.

Nothing of the running app imports this module before a dialog opens.
"""
import os
import textwrap
import threading
import time
from types import SimpleNamespace
from typing import NamedTuple, Optional

from . import i18n, places
from .dialogs import _button_rects, _draw_buttons, _frame, _Win, match_filter
from .filesource import LocalDirSource, NotFollowed, _may_ask, _names
from .folder_tree import Folder, FolderTree, _inside
from .menus import _PopupMenu, popup_menu
from .pathfield import (_NETWORK, _PAUSE, _SEPS, GRACE, PathField, PathInfo, _bare, _message,
                        _pairs, _refused, clean, resolve)
from .screen import BOLD, display_width
from .themes import part as _tpart
from .widgets import (TYPEAHEAD_RESET, ListBox, Select, _clamp_view, _nav, draw_scrollbar,
                      is_typeahead_key)
from .widgets_files import (DIR, FILELIST_KEYS, FLAGS, LINK, MTIME, PARENT, SIZE, SPECIAL,
                            FileList, _fmt_when, _tail_fit, safe_name, split_path)

__all__ = ["pick"]


# ---------------------------------------------------------------------------
# The file dialogs
# ---------------------------------------------------------------------------
def pick(app, title, start=".", mode="open", filters=None, *, name="", ask_overwrite=False,
         links=True):
    """The dialog behind ``App.file_dialog`` (see ``dialogs.file_dialog``)."""
    cls = {"save": _SavePicker, "dir": _FolderPicker}.get(mode, _OpenPicker)
    return cls(app, title, start, filters, name, ask_overwrite, links).run()


def _key_of(path):
    return os.path.normcase(path)


def _is_same(a, b):
    return _key_of(a) == _key_of(b)


def _last_part(path):
    """The name of a folder; the whole of a root."""
    return os.path.basename(path.rstrip(_SEPS)) or path


def _anchor(path):
    """The root of ``path``: a drive, a share or ``/``."""
    above = os.path.dirname(path)
    while above != path:
        path, above = above, os.path.dirname(above)
    return path


def _only_name(name):
    """The last part of ``name`` by the rules of this system, ``""`` when that
    names no file. A suggested name often comes from outside: it must not lead
    to another folder, and on Windows a look at a share logs in there."""
    name = os.fsdecode(name or "")
    while name != os.path.basename(name):       # again: "C:D:x" has two drives
        name = os.path.basename(name)
    # Windows drops the dots and spaces at the end of a name
    return "" if name in (".", "..") or ("\\" in _SEPS and not name.strip(" .")) else name


def _nearest(path, name="", ask=None):
    """``(folder, name of a row)`` a dialog starts with: the folder of
    ``path`` when that is a file, else the first folder above it that exists,
    without ``name``, which is not meant for that one. Asks the disk; a path
    that ``ask(path)`` says no to counts as one that is not there."""
    def there(look, path):
        return (ask is None or ask(path)) and look(path)

    if not there(os.path.isdir, path) and there(os.path.exists, path):
        return os.path.dirname(path), os.path.basename(path)
    while not there(os.path.isdir, path):
        path, below, name = os.path.dirname(path), path, ""
        if path == below:               # not even the drive is there
            try:
                return os.getcwd(), name
            except OSError:
                return os.path.expanduser("~"), name
    return path, name


def _trouble(path, error):
    """Why the folder ``path`` could not be read."""
    if isinstance(error, FileNotFoundError):
        return safe_name(i18n.t("path.no_folder", name=path))
    if isinstance(error, NotFollowed):
        return safe_name(i18n.t("path.link", name=_last_part(path)))
    reason = getattr(error, "strerror", None) or str(error) or type(error).__name__
    return safe_name(i18n.t("path.denied", name=_last_part(path), reason=reason))


def _not_allowed(bad):
    """The message for what the system does not take in a name."""
    return safe_name(i18n.t("path.refused", text=bad if bad.isprintable()
                            else "\\x%02x" % ord(bad)))


class _Task:
    """``fn()`` on a worker thread, then ``done(result)`` on the app's thread:
    from the loop, or from ``take`` when the answer comes in time."""

    def __init__(self, app, fn, done):
        self.fn, self.done, self.got = fn, done, None
        self.ready = threading.Event()
        app.run_worker(self._run, on_done=lambda _r, _a: self.take(0))

    def _run(self, _worker):
        try:
            self.got = self.fn()
        finally:
            self.ready.set()

    def take(self, seconds):
        """Wait ``seconds`` at most."""
        if self.done is not None and self.ready.wait(max(0, seconds)):
            done, self.done = self.done, None
            if self.got is not None:
                done(self.got)


class _Picker:
    """What the file dialogs share: the window, the path row, the field with
    the check of what is in it, the message row, the type filter, the hidden
    switch, the buttons and the way from part to part.

    ``focus`` is the part that gets the keys: "body", "field", "type",
    "hidden", the id of a button, or one of ``more_parts()``. ``typed`` is
    true while the field holds what the user typed, not what the cursor put
    there.

    ``links`` is that of ``App.file_dialog``. A path that is not the user's
    text goes to the system only after ``may_ask``: each link on the way is
    asked about again, however long ago the row came. ``named`` is what is not
    asked about, as ``filesource._names`` has it: the names the user typed, those
    on the way to a place he picked, and without a function to ask also those on
    the way to the start folder.

    A dialog fills in these:

    ``begin()`` / ``end()``
        before the first frame / when it is over, however it ended.
    ``body_place(x, y, w, h)``
        the room between the path row and the field, before every frame and
        every event.
    ``body_draw(scr)``, ``body_key(key)``, ``body_mouse(kind, x, y, btn)``
        draw it; a key while the focus is on "body" or on one of
        ``more_parts()``; a press, wheel, drag or release that belongs to it
        (screen cells). A press that starts no drag sets ``grab`` to None.
    ``accept()``
        the main button, and Enter in the field.
    ``checked(path, info)``
        the answer to ``check(path)``, unless the user went on meanwhile.
    ``go(path, record=True)``
        show the folder ``path``; ``record``: for the way back.
    ``reread()``
        the disk again, with the present ``mask`` and ``hidden``.

    and may replace these:

    ``buttons()``       ``[(id, label), ...]``, the main one last
    ``press(id)``       a button
    ``more_parts()``    parts behind the buttons in the Tab order
    ``shared_key(key)`` a key that works in every part: True when it was one
    ``field_key(key)``  a key in the field
    ``field_paste(text)`` a paste into the field
    ``field_tab()``     Tab in the field: True when it took the dim text
    ``field_changed()`` the user changed the text of the field
    ``end_search()``    stop a search: True when there was one
    ``escape()``        what Esc ends before it closes: True when it did
    ``status()``        ``(text, role)`` of the message row
    ``arrows()``        ``[(glyph, possible, fn), ...]`` before the path
    ``aside()``         ``(text, role, fn or None)`` at the end of the path row
    ``told(path, info)`` the answer to every ``check``, also to one that was
                        taken back; ``checked`` comes after it
    """
    hidden_switch = True                # does it have the box for hidden entries?
    remember = True                     # does ``finish`` add to the recent folders?
    marks = True                        # does typed text get the ✓ or ✗ of the field?
    field_label = "file.path"

    def __init__(self, app, title, start=".", filters=None, name="", ask_overwrite=False,
                 links=True):
        self.app, self.title, self.links = app, title, links
        self.name, self.ask_overwrite = _only_name(name), ask_overwrite
        self.cwd = resolve('"%s"' % os.fsdecode(start or "."))
        self.filters = _pairs(filters) or []
        self.filter = 0
        self.hidden = False
        self.win = _Win(min_size=(30, 9))
        self.lay = None                 # what layout() said last
        self.focus = "body"
        self.typed = False
        self.said = None                # (text, role) of say()
        self.waiting = None             # the check an Enter waits for
        self.over, self.result = False, None
        self.last = None                # the last press, for a double click
        self.grab = None                # the part a drag belongs to
        self.hits = []                  # (first x, end x, fn) of the path row
        self.field = self.make_field()
        self.named = set() if callable(links) else _names(self.cwd)
        self.asks = {} if links is True else {"ask": self.may_ask}
        self.field._links, self.field._named = links, self.named
        self.types = Select(0, 0, [text if pattern in text else "%s (%s)" % (text, pattern)
                                   for text, pattern in self.filters])
        self._use_filter()

    def make_field(self):
        return PathField(0, 0, check=False, browse=False, on_change=self._typed)

    # -- the dialog's life ---------------------------------------------------
    def run(self):
        """Show the dialog; the path chosen, or None."""
        try:
            self.begin()
            self.app.modal(self.handle, self.draw, finished=lambda: self.over)
        finally:
            self.over = True
            self.field.release()
            self.end()
        return self.result

    def begin(self):
        pass

    def end(self):
        pass

    def finish(self, path):
        """The dialog is over and returns ``path``, None when it was
        cancelled."""
        self.result, self.over = path, True
        if path is not None and self.remember:
            places.add_recent(os.path.dirname(path), self.app.recent_folders)

    def go(self, path, record=True):
        raise NotImplementedError

    def reread(self):
        raise NotImplementedError

    # -- the message row -----------------------------------------------------
    def say(self, text, role="danger"):
        """Show ``text`` in the message row until the next key or click."""
        self.said = safe_name(text), role

    def status(self):
        if self.waiting:
            return i18n.t("path.checking"), "textMuted"
        if self.said:
            return self.said
        if self.focus == "field" and not self.field.ghost:
            return self.field.error, "danger"
        return "", "danger"

    # -- the field and Enter -------------------------------------------------
    def _typed(self, _value, _app):
        self.typed = True
        self.field.check = self.marks   # not for a path that came from the cursor
        self.field_changed()

    def field_changed(self):
        pass

    def show_path(self, path, folder=False):
        """Put a path that is not the user's text into the field."""
        f = self.field
        if folder:
            path = os.path.join(path, "")
        elif clean(path) != path:
            path = '"%s"' % path        # a space at the end belongs to the name
        self.typed = f.check = False    # no mark: it is for typed text only
        if f.value != path:
            f.value = path
        f.caret, f.sel_anchor = len(path), None
        f._given = frozenset(_names(f.path))

    def accept(self):
        raise NotImplementedError

    def check(self, path):
        """Ask the disk about ``path``, which the field shows, then call
        ``checked``. When the answer takes longer than ``GRACE`` the message
        row says so; the next key or click takes the question back."""
        f, text, chosen = self.field, self.field.value, self.chosen()
        self.waiting = mine = [path]
        if chosen:
            self.named.update(f._typed_here())

        def done(info):
            if f.value == text and not self.over:
                self.told(path, info)
                if self.waiting is mine:
                    self.waiting = None
                    self.checked(path, info)
                self.app.invalidate()

        f.verify(self.app, done, wait=True, typed=chosen)

    def chosen(self):
        """Did the user name the path in the field himself? A link that he typed
        is followed then."""
        return self.links is True or (self.typed and self.field._is_own())

    def may_ask(self, path):
        """May the system be asked about ``path``? For a worker."""
        return _may_ask(self.links, path, frozenset(self.named))

    def may_show(self, path):
        """The same for a folder that is a place and that nobody picked yet:
        nor is one on a server asked about."""
        return not _NETWORK.match(path) and self.may_ask(path)

    def known_folders(self):
        return places.known_folders(**(self.asks and {"ask": self.may_show}))

    def told(self, path, info):
        pass

    def checked(self, path, info):
        raise NotImplementedError

    def make_folder(self, parent):
        """Ask for a name and make a folder of that name in ``parent``. Its
        path; None when the user cancelled, or when it did not work, and then
        the message row says why."""
        text = self.app.input_box(i18n.t("file.new_folder"), i18n.t("file.new_folder.prompt"))
        if text is None:
            return None
        name = clean(text)
        bad = name if name in (".", "..") else (
            _refused(name) or next((ch for ch in name if ch in _SEPS), ""))
        if not name:
            self.say(i18n.t("file.no_name"))
        elif bad:
            self.say(_not_allowed(bad))
        else:
            path = resolve('"%s"' % os.path.join(parent, name))
            if not self.may_ask(parent):
                self.say(i18n.t("path.link", name=_last_part(parent)))
                return None
            try:
                os.mkdir(path)
                return path
            except FileExistsError:
                self.say(i18n.t("file.new_folder.exists", name=name))
            except (OSError, ValueError) as e:
                self.say(i18n.t("file.new_folder.failed", name=name,
                                reason=getattr(e, "strerror", None) or str(e)))
        return None

    def _touch(self):
        """The user did something: the message goes, and an Enter that still
        waits is taken back (True)."""
        waited, self.waiting, self.said = self.waiting, None, None
        return waited is not None

    # -- type filter and hidden switch ---------------------------------------
    def _use_filter(self):
        pair = self.filters[self.filter] if self.filters else None
        pattern = pair and pair[1]
        self.types.sel = self.filter
        self.field.filters = pair and [pair]
        self.mask = (lambda name: match_filter(name, pattern)) if pattern else None

    def set_filter(self, i):
        i %= len(self.filters)
        if i != self.filter:
            self.filter = i
            self._use_filter()
            self.reread()

    def open_types(self):
        s = self.types
        items = [{"label": o, "at": i} for i, o in enumerate(s.options)]
        menu = _PopupMenu(self.app, s.x, s.y + 1, items,
                          hot=False, min_w=s.w, max_rows=8, above=s.y)
        menu.main.sel = self.filter
        got = menu.run()
        if got is not None:
            self.set_filter(got["at"])

    def toggle_hidden(self):
        self.hidden = not self.hidden
        self.reread()

    # -- buttons -------------------------------------------------------------
    def buttons(self):
        return [("cancel", i18n.t("file.cancel")), ("ok", i18n.t("file.open"))]

    def press(self, button):
        if button == "cancel":
            self.finish(None)
        else:
            self.accept()

    # -- geometry ------------------------------------------------------------
    def geom(self, scr):
        """``(x, y, w, h)`` of the box: four fifths of the screen within
        limits, all of a small one, or what the user made of it."""
        return self.win.rect(scr, max(84, min(110, scr.cols * 8 // 10)),
                             max(20, min(34, scr.rows * 8 // 10)))

    def layout(self, scr):
        """The rows of the box, top to bottom: path, a rule (``rule``: when
        there is room), the body (``top``, ``rows``), a rule, ``field``,
        ``message``, ``options`` and ``buttons``. Those two are one row when
        both fit."""
        x, y, w, h = self.geom(scr)
        a = SimpleNamespace(x=x, y=y, w=w, h=h, rule=int(h >= 14), buttons=y + h - 2,
                            type=None, hidden=None)
        room = w - 4
        labels = [label for _id, label in self.buttons()]
        gaps = 2 * (len(labels) - 1)
        if sum(display_width(s) + 4 for s in labels) + gaps > room:
            most = max(1, (room - gaps) // len(labels) - 4)
            labels = [scr.fit(s, most) for s in labels]
        a.labels = labels
        a.wide = sum(display_width(s) + 4 for s in labels) + gaps
        a.type_label = i18n.t("file.type")
        a.hidden_label = i18n.t("file.hidden")
        lead = display_width(a.type_label) + 1
        box = display_width(a.hidden_label) + 4 if self.hidden_switch else 0
        need = (lead + 12 + (2 if box else 0) if self.filters else 0) + box
        a.options = a.buttons - (need > 0 and need + 2 + a.wide > room)
        at, room = x + 2, room - (a.wide + 2 if a.options == a.buttons else 0)
        if self.filters:
            most = max(display_width(s) for s in self.types.options) + 4
            if room - lead - 2 - box < 8:
                box = 0                 # Alt+. is still there
            width = min(max(12, most), room - lead - (box and box + 2))
            a.type = at, at + lead, max(2, width)
            at += lead + width + 2
        if box:
            a.hidden = at, at + box
        a.message = a.options - 1
        a.field = a.message - 1
        a.top = y + 2 + a.rule
        a.rows = max(0, a.field - a.rule - a.top)
        return a

    def place(self, scr):
        """Work out where everything is on ``scr``."""
        a = self.lay = self.layout(scr)
        f = self.field
        lead = display_width(i18n.t(self.field_label)) + 1
        f.x, f.y, f.w = a.x + 2 + lead, a.field, max(2, a.w - 4 - lead)
        if a.type:
            self.types.x, self.types.y, self.types.w = a.type[1], a.options, a.type[2]
        self.body_place(a.x + 1, a.top, a.w - 2, a.rows)
        if self.focus not in self.parts():
            self.focus = "body"
        return a

    def body_place(self, x, y, w, h):
        pass

    # -- the parts -----------------------------------------------------------
    def parts(self):
        """The parts that are shown, in the Tab order."""
        a = self.lay
        return (["body", "field"] + ["type"] * bool(a.type) + ["hidden"] * bool(a.hidden)
                + [i for i, _label in self.buttons()] + self.more_parts())

    def more_parts(self):
        return []

    def focus_on(self, part):
        if part != self.focus:
            self.end_search()
            self.focus = part

    # -- drawing -------------------------------------------------------------
    def draw(self, scr):
        a, app = self.place(scr), self.app
        pal = app.palette
        bg, fg = _tpart(pal, "dialog", "bg"), _tpart(pal, "dialog", "fg")
        label, line = _tpart(pal, "dialog", "label"), _tpart(pal, "dialog", "divider")
        _frame(scr, a.x, a.y, a.w, a.h, safe_name(str(self.title)), pal=pal)
        scr.fill(a.x + 1, a.y + 1, a.w - 2, a.h - 2, " ", fg, bg)
        if a.rule:
            scr.box_divider(a.x, a.top - 1, a.w, line, bg)
            scr.box_divider(a.x, a.top + a.rows, a.w, line, bg)
        self.body_draw(scr)             # first: it may move the cursor
        self._draw_path(scr, a, pal)
        scr.text(a.x + 2, a.field, i18n.t(self.field_label), label, bg)
        self.field.draw(scr, pal, app, self.focus == "field")
        text, role = self.status()
        if role == "textMuted":
            role = _tpart(pal, "dialog", "muted")
        scr.text(a.x + 2, a.message, text, role, bg, clip=a.w - 4, ellipsis=True)
        if a.type:
            scr.text(a.type[0], a.options, a.type_label, label, bg)
            self.types.draw(scr, pal, app, self.focus == "type")
        if a.hidden:
            on = self.focus == "hidden"
            scr.text(a.hidden[0], a.options, "[%s] " % ("✗" if self.hidden else " "),
                     _tpart(pal, "dialog", "accent") if on or self.hidden else label, bg)
            scr.text(a.hidden[0] + 4, a.options, a.hidden_label,
                     _tpart(pal, "dialog", "accent") if on else fg, bg, BOLD if on else 0)
        ids = [i for i, _label in self.buttons()]
        _draw_buttons(scr, a.x + a.w - 2 - a.wide, a.buttons, a.wide, a.labels,
                      ids.index(self.focus) if self.focus in ids else -1, pal)

    def body_draw(self, scr):
        raise NotImplementedError

    def arrows(self):
        return []

    def aside(self):
        return "", "text", None

    def _draw_path(self, scr, a, pal):
        """``◂ ▸ ▴``, the folders of the path, and what ``aside`` has. A long
        path loses its start."""
        bg, fg = _tpart(pal, "dialog", "bg"), _tpart(pal, "dialog", "fg")
        muted = _tpart(pal, "dialog", "muted")
        x, end, y = a.x + 2, a.x + a.w - 2, a.y + 1
        self.hits = hits = []
        arrows = self.arrows()
        for glyph, can, fn in arrows:
            scr.text(x, y, glyph, fg if can else muted, bg, BOLD if can else 0)
            if can:
                hits.append((x, x + 1, fn))
            x += 2
        x += bool(arrows)
        text, role, fn = self.aside()
        if text:
            text = _tail_fit(text, (end - x) // 2)
            scr.text(end - display_width(text), y, text, role, bg)
            if fn is not None:
                hits.append((end - display_width(text), end, fn))
            end -= display_width(text) + 2
        room = end - x
        segments = [(safe_name(text.rstrip(_SEPS)) or text, path)
                    for text, path in split_path(self.cwd)]
        first, used = len(segments), 0
        while first:
            more = used + display_width(segments[first - 1][0]) + (3 if used else 0)
            if more + (4 if first > 1 else 0) > room:       # "… › " in front
                break
            first, used = first - 1, more
        if segments and first == len(segments):             # not even the last one
            first -= 1
            segments[first] = _tail_fit(segments[first][0], room), segments[first][1]
        elif first:
            scr.text(x, y, "… › ", muted, bg)
            x += 4
        for i in range(first, len(segments)):
            text, path = segments[i]
            if i > first:
                scr.text(x, y, " › ", muted, bg)
                x += 3
            scr.text(x, y, text, fg, bg, BOLD if i == len(segments) - 1 else 0)
            hits.append((x, x + display_width(text), lambda path=path: self.go(path)))
            x += display_width(text)

    # -- keys ----------------------------------------------------------------
    def handle(self, ev):
        """One event of the modal loop."""
        self.place(self.app.screen)
        if isinstance(ev, tuple):
            self._mouse(ev)
        elif ev not in ("FOCUS_IN", "FOCUS_OUT"):
            self.last = None
            self._key(ev)
        return self.result if self.over else self.app._CONTINUE

    def _key(self, ev):
        waited = self._touch()
        if ev == "ESCAPE":
            if not waited and not self.escape():
                self.finish(None)
        elif ev in ("CTRL_Q", "CTRL_C"):
            self.finish(None)
        elif ev in ("TAB", "BACKTAB"):
            if ev == "TAB" and self.focus == "field" and self.field_tab():
                return
            parts = self.parts()
            self.focus_on(parts[(parts.index(self.focus) + (1 if ev == "TAB" else -1))
                                % len(parts)])
        elif self.shared_key(ev):
            pass
        elif self.focus == "field":
            self.field_key(ev)
        elif self.focus == "type":
            if ev in ("ENTER", " ", "DOWN"):
                self.open_types()
            elif ev in ("LEFT", "RIGHT"):
                self.set_filter(self.filter + (1 if ev == "RIGHT" else -1))
        elif self.focus == "hidden":
            if ev in ("ENTER", " "):
                self.toggle_hidden()
        elif self.focus in [i for i, _label in self.buttons()]:
            if ev in ("ENTER", " "):
                self.press(self.focus)
        else:
            self.body_key(ev)

    def shared_key(self, ev):
        if ev == "ALT_.":
            self.toggle_hidden()
        elif ev == "CTRL_R":
            self.reread()
        else:
            return False
        return True

    def field_key(self, ev):
        if ev == "ENTER":
            self.accept()
        else:
            self.field.on_key(ev, self.app)

    def field_paste(self, text):
        self.field.on_paste(text, self.app)

    def field_tab(self):
        return self.field.take_ghost()

    def body_key(self, ev):
        raise NotImplementedError

    def end_search(self):
        return False

    def escape(self):
        return self.end_search()

    # -- mouse ---------------------------------------------------------------
    def _mouse(self, ev):
        kind, a, f = ev[0], self.lay, self.field
        if kind == "PASTE":
            self.last = None
            if self.focus == "field":
                self._touch()
                self.field_paste(ev[1])
            return
        if len(ev) < 3 or kind == "MOUSE_MOVE":
            return
        mx, my = ev[1:3]
        if kind not in ("MOUSE_DOWN", "MOUSE_UP"):
            self.last = None
        if kind == "MOUSE_DOWN":
            self._touch()
        if self.win.handle(ev, (a.x, a.y, a.w, a.h)):
            self.last = self.grab = None
        elif kind == "MOUSE_DOWN":
            self.end_search()
            self._press_at(mx, my, (ev[3] if len(ev) > 3 else 0) or 0)
        elif kind in ("MOUSE_WHEEL_UP", "MOUSE_WHEEL_DOWN"):
            if self._in_body(mx, my):
                self._touch()
                self.body_mouse(kind, mx, my, 0)
        elif self.grab == "field":
            if kind == "MOUSE_DRAG":
                f.on_drag(self.app, mx - f.x, 0)
        elif self.grab == "body":
            self.body_mouse(kind, mx, my, 0)
        if kind == "MOUSE_UP":
            self.grab = None

    def _in_body(self, mx, my):
        a = self.lay
        return a.top <= my < a.top + a.rows and a.x < mx < a.x + a.w - 1

    def _press_at(self, mx, my, btn):
        a, f = self.lay, self.field
        self.grab = None
        if self._in_body(mx, my):
            self.grab = "body"
            self.body_mouse("MOUSE_DOWN", mx, my, btn)
            return
        self.last = None
        if btn:
            return
        if my == a.y + 1:
            for x0, x1, fn in self.hits:
                if x0 <= mx < x1:
                    fn()
                    break
        elif my == a.field:
            self.focus_on("field")
            if f.x <= mx < f.x + f.w:
                self.grab = "field"
                f.on_click(self.app, mx - f.x, 0)
        elif a.type and my == a.options and a.type[0] <= mx < a.type[1] + a.type[2]:
            self.focus_on("type")
            self.open_types()
        elif a.hidden and my == a.options and a.hidden[0] <= mx < a.hidden[1]:
            self.focus_on("hidden")
            self.toggle_hidden()
        else:
            rects = _button_rects(a.x + a.w - 2 - a.wide, a.buttons, a.wide, a.labels)
            for x0, x1, y, i in rects:
                if y == my and x0 <= mx < x1:
                    self.press(self.buttons()[i][0])

    def body_mouse(self, kind, mx, my, btn):
        raise NotImplementedError


class _PlacesColumn:
    """The folders beside the list: home folders, pins, recent folders and
    drives, each group under a heading. The cursor is on a ``places.Place``
    and stays on it when rows come in, once the column has had the focus."""

    def __init__(self):
        self.known, self.drives, self.pins, self.recent = [], [], [], []
        self.rows = []                  # a heading (str) or a Place
        self.sel = self.top = 0
        self.used = False
        self.x = self.y = self.w = self.h = 0

    def fill(self):
        """Make the rows anew from the four lists."""
        now = self.current() if self.used else None
        self.rows = []
        for key, group in (("places.title", self.known),
                           ("places.pinned", [places.Place("pin", p) for p in self.pins if p]),
                           ("places.recent", [places.Place("recent", p)
                                              for p in self.recent if p]),
                           ("places.drives", self.drives)):
            if group:
                self.rows += [i18n.t(key)] + group
        same = [i for i, r in enumerate(self.rows) if now is not None
                and not isinstance(r, str) and (r.kind, r.path) == (now.kind, now.path)]
        self.sel = same[0] if same else self._to(self.sel if self.used else 0)

    def _to(self, i):
        """The row nearest to ``i`` that is no heading."""
        good = [k for k, r in enumerate(self.rows) if not isinstance(r, str)]
        return min(good, key=lambda k: abs(k - i)) if good else 0

    def current(self):
        return self.at(self.sel)

    def at(self, i):
        """The place in row ``i``, or None."""
        row = self.rows[i] if 0 <= i < len(self.rows) else None
        return None if isinstance(row, str) else row

    def move(self, key):
        """A key that moves the cursor; False for another."""
        good = [k for k, r in enumerate(self.rows) if not isinstance(r, str)]
        now = good.index(self.sel) if self.sel in good else 0
        to = _nav(key, now, len(good), max(1, self.h - 1))
        if to is None:
            return False
        if good:
            self.sel = good[to]
        return True

    def hit(self, mx, my):
        return self.w > 0 and self.x <= mx < self.x + self.w and self.y <= my < self.y + self.h

    def row_at(self, my):
        return self.top + my - self.y

    def scroll(self, d):
        self.top = max(0, min(self.top + d, len(self.rows) - self.h))

    def draw(self, scr, pal, focused):
        bg, fg = _tpart(pal, "dialog", "bg"), _tpart(pal, "dialog", "fg")
        if focused:
            self.used = True
            # the heading of the first row stays in sight
            low = self.sel - 1 if self.at(self.sel - 1) is None else self.sel
            self.top = max(min(self.top, max(0, low)), self.sel - self.h + 1)
        self.scroll(0)
        for r, row in enumerate(self.rows[self.top:self.top + self.h]):
            y = self.y + r
            if isinstance(row, str):
                scr.text(self.x + 1, y, row, _tpart(pal, "dialog", "label"), bg, BOLD,
                         clip=self.w - 1, ellipsis=True)
                continue
            rfg, rbg, side = fg, bg, _tpart(pal, "dialog", "muted")
            if focused and self.top + r == self.sel:
                rfg, rbg = _tpart(pal, "dialog", "selFg"), _tpart(pal, "dialog", "selBg")
                side = rfg
                scr.fill(self.x, y, self.w, 1, " ", rfg, rbg)
            text = ""
            if row.kind == "drive":
                name = row.name
                if row.network:
                    text = i18n.t("places.network")
                elif row.free is not None:
                    text = i18n.fmt_bytes(row.free)
            elif row.kind in ("pin", "recent"):
                name = _last_part(row.path)
            else:
                name = i18n.t("places." + row.kind)
            wide = display_width(text)
            if wide + 6 > self.w:
                text, wide = "", 0
            scr.text(self.x + self.w - 1 - wide, y, text, side, rbg)
            scr.text(self.x + 2, y, safe_name(name), rfg, rbg,
                     clip=self.w - 3 - (wide and wide + 1), ellipsis=True)
        for more, y, glyph in ((self.top > 0, self.y, "▲"),
                               (self.top + self.h < len(self.rows), self.y + self.h - 1, "▼")):
            if more:
                scr.put(self.x + self.w - 1, y, glyph, _tpart(pal, "dialog", "muted"), bg)


#: The keys the list of a picker takes itself: no marks, no other views.
_LIST_KEYS = {key: act for key, act in FILELIST_KEYS.items()
              if act in ("up", "down", "page_up", "page_down", "home", "end")
              or act[0] == "sort"}
_PLACES_FROM = 72                       # cells of width from which the places show


class _Stand(NamedTuple):
    """Where the dialog was before it entered a folder."""
    src: object
    cwd: str
    trail: list
    at: int
    name: Optional[str]
    top: int


class _OpenPicker(_Picker):
    """The Open dialog: the places, and a ``FileList`` over a
    ``LocalDirSource``.

    A folder that is entered shows at once, with "Loading…" when it takes
    longer than ``GRACE``. When it cannot be read after all, the dialog goes
    back to where it was (``was``) and says why.

    A source that has been left is closed, except while it is still loading:
    its thread may hang in the system, and nothing can stop that. It is kept
    in ``parked`` until it has answered and is taken up again when the user
    comes back, so a folder that never answers costs one thread, however
    often it is entered."""
    with_places = True

    def __init__(self, *args, **kw):
        super().__init__(*args, **kw)
        lst = self.lst = FileList(0, 0, 10, 3, keymap=_LIST_KEYS, on_select=self._selected)
        lst.border, lst.short_sizes, lst.dir_slash = False, True, True
        lst.right_click = "menu"
        self.src = None                 # None until the start folder is known
        self.was = None                 # a _Stand while the folder shown is not sure yet
        self.parked = {}                # _key_of(path) -> a source that still loads
        self.again = False              # read once more when the scan has ended
        self.trail, self.at = [], -1    # the folders of Back and Forward
        self.names = {}                 # _key_of(path) -> the row the cursor was on
        self.searched = 0.0             # when the last key of a search came
        self.late = None                # text of a search that had no rows to look at yet
        self.seen = None                # (source, name under the cursor) in the last frame
        self.wanted = None              # the file to start with, until its row is found
        self.timer = None
        self.col = _PlacesColumn()

    # -- the dialog's life ---------------------------------------------------
    def begin(self):
        until = time.monotonic() + GRACE
        start, name, known = self.cwd, self.name, []
        self.field.base = start
        self.col.pins = places.pins()
        if self.with_places:
            self.col.recent = places.recent(self.app.recent_folders)
            self.col.fill()
            known = [_Task(self.app, self.known_folders, lambda got: self._places(known=got)),
                     _Task(self.app, places.drives, lambda got: self._places(drives=got))]
        self.show_start(start)
        _Task(self.app, lambda: _nearest(start, name, **self.asks), self._found).take(GRACE)
        for task in known:
            task.take(until - time.monotonic())

    def show_start(self, path):
        """What the field shows until the start folder is known."""
        self.show_path(path)            # a folder or a file: not known yet

    def end(self):
        if self.timer is not None:
            self.timer.cancel()
        for src in [self.src, self.was and self.was.src] + list(self.parked.values()):
            if src is not None:
                src.close()

    def _found(self, got):
        if self.src is None and not self.over:      # else the user went elsewhere
            if not callable(self.links):
                self.named.update(_names(got[0]))
            self.wanted = got[1] or None
            self._open(got[0], [got[0]], 0, got[1] or None, keep=True)

    def _places(self, **lists):
        for key, rows in lists.items():
            setattr(self.col, key, rows)
        self.col.fill()

    # -- folders -------------------------------------------------------------
    def go(self, path, record=True, select=None):
        """Show the folder ``path`` with the cursor on ``select``, by default
        on the folder the dialog came from. False, with a message, when that
        is known not to work; then everything stays as it is."""
        if self.src is not None and _is_same(path, self.cwd):
            self.drop_typed()
            self.reread()
            self.sync()
            return True
        trail, at = self.trail, self.at
        if record:
            trail, at = trail[:at + 1] + [path], at + 1
        return self._open(path, trail, at, select or self._child(path))

    def _child(self, path):
        """The folder below ``path`` that leads to the present one."""
        below, up = self.cwd, os.path.dirname(self.cwd)
        while up != below:
            if _is_same(up, path):
                return os.path.basename(below)
            below, up = up, os.path.dirname(up)
        return None

    def up(self):
        parent = os.path.dirname(self.cwd)
        if parent != self.cwd:
            self.go(parent)

    def step(self, d):
        """Back (-1) or forward (1). A folder that cannot be shown any more
        is dropped from the way."""
        at = self.at + d
        if 0 <= at < len(self.trail):
            path = self.trail[at]
            if not self._open(path, self.trail, at, self.names.get(_key_of(path))):
                self._drop(at)

    def _drop(self, at):
        """Take the folder ``at`` out of the way, and one of its neighbours
        when these are the same folder."""
        trail = self.trail[:at] + self.trail[at + 1:]
        self.at -= at < self.at
        if 0 < at < len(trail) and _is_same(trail[at - 1], trail[at]):
            del trail[at]
            self.at -= at <= self.at
        self.trail = trail

    def _open(self, path, trail, at, select, keep=False):
        """Show a folder with the way ``trail`` and the place ``at`` in it.
        ``keep``: text the user typed stays in the field. False when it is
        known not to work."""
        src = self._source(path)
        src.wait(GRACE)
        if src.error is not None and not src.loading and self.src is not None:
            src.close()
            self.say(_trouble(path, src.error))
            return False
        if self.src is not None:
            name = self.lst.current_name()
            self.names[_key_of(self.cwd)] = name
            if self.was is None:
                self.was = _Stand(self.src, self.cwd, self.trail, self.at, name, self.lst.top)
            else:
                self._leave(self.src)
        if not keep:
            self.late = None
            self.drop_typed()
        self._show(_Stand(src, src.path, trail, at, select, 0))
        self._settle()
        return True

    def _source(self, path):
        """The source for ``path``: the one that still loads it, or a new
        one."""
        src = self.parked.pop(_key_of(path), None)
        if src is None and self.was is not None and _is_same(path, self.was.cwd):
            src, self.was = self.was.src, None
        if src is None:
            src = LocalDirSource(path, hidden=self.hidden, mask=self.mask, dot_hidden=True,
                                 links=self.links, gate=lambda: self.may_ask(path))
            src.check_every = None      # Ctrl+R reads again, nothing else does
        src.sort(self.lst.sort_key, self.lst.sort_desc, self.lst.dirs_first)
        return src

    def _leave(self, src):
        if src.loading:
            self.parked[_key_of(src.path)] = src
        else:
            src.close()

    def _show(self, stand):
        self.src, self.cwd, self.trail, self.at = stand[:4]
        self.again = (self.src.hidden, self.src.mask) != (self.hidden, self.mask)
        self.lst.set_source(self.src)
        self.lst.top = stand.top
        self.lst.set_cursor_name(stand.name)
        self.field.base = self.cwd
        self.sync()

    def _settle(self):
        """Has the folder answered? Then it stays, or the dialog goes back."""
        src = self.src
        if src is not None and not src.loading:
            was, self.was = self.was, None
            if was is not None and src.error is not None:
                trail, at = self.trail, self.at
                self._show(was)
                if self.trail is trail:         # it came from Back or Forward
                    self._drop(at)
                src.close()
                self.say(_trouble(src.path, src.error))
            elif was is not None:
                self._leave(was.src)
            if self.again and not self.src.loading:
                self.reread()           # comes here again
            else:
                self._seek()
        self._watch()

    def _seek(self):
        """The folder has loaded: has the file to start with a row? A hidden
        one or one of another type has none. If it is there all the same, its
        path goes into the field as if the user had typed it, so that Enter
        returns it."""
        src, lst, name = self.src, self.lst, self.wanted
        if name is None or src.loading:
            return
        if src.index_of(name) is None:
            row = src.row(src.find_prefix(name, 0) or 0)
            if row is None or not _is_same(row[0], name):
                path = os.path.join(self.cwd, name)
                _Task(self.app, lambda: (self.may_ask(path) and os.path.isfile(path),),
                      lambda got: self._show_wanted(path, got[0])).take(GRACE)
                return
            lst.set_cursor_name(row[0])         # in another case
        self.wanted = None

    def _show_wanted(self, path, there):
        """``there``: is ``path``, which has no row, a file?"""
        wanted, self.wanted = self.wanted, None
        if there and wanted is not None and not (self.typed or self.waiting or self.over):
            self.show_path(path)
            self.typed = True
            if self.focus == "body":
                self.focus_on("field")
            self.app.invalidate()

    def _watch(self):
        """Look again soon while anything loads."""
        if self.timer is None and not self.over and (
                self.parked or (self.src is not None and self.src.loading)):
            self.timer = self.app.call_later(0.05, self._poll)

    def _poll(self):
        self.timer = None
        if self.over:
            return
        for key, src in list(self.parked.items()):
            src.poll()
            if not src.loading:
                src.close()
                del self.parked[key]
        if self.src is not None and self.src.poll():
            self.app.invalidate()
        self._settle()

    def reread(self):
        """A scan that still runs is left alone and followed by another: one
        that hangs would leave a thread behind every time."""
        src = self.src
        if src is None:
            return
        self.again = src.loading
        if not src.loading:
            src.hidden, src.mask = self.hidden, self.mask
            self.lst.refresh(self.app)
            src.wait(GRACE)
            self._settle()

    # -- the list and the field ----------------------------------------------
    def _selected(self, _index, _app):
        self.sync()

    def sync(self):
        """The path of the row under the cursor into the field, unless the
        user typed there."""
        if self.typed or self.waiting or self.src is None:
            return
        name = self.lst.current_name()
        row = self.src.row(self.lst.sel) if name is not None else None
        if row is not None and not row[FLAGS] & PARENT:
            self.show_path(os.path.join(self.cwd, name), bool(row[FLAGS] & DIR))
        elif row is not None or not self.src.count():
            self.show_path(self.cwd, folder=True)

    def drop_typed(self):
        """What the user typed makes room for what the cursor or the folder
        puts into the field."""
        self.typed, self.wanted = False, None

    def _moved(self):
        """The user moved the cursor of the list: typed text goes."""
        self.drop_typed()
        self.sync()

    def _path_of(self, row):
        return os.path.dirname(self.cwd) if row[FLAGS] & PARENT else os.path.join(self.cwd, row[0])

    def activate(self):
        """Enter on the row under the cursor."""
        row = self.lst.current()
        if row is None:
            return
        if row[FLAGS] & (DIR | PARENT):
            self.go(self._path_of(row))
        else:
            self.show_path(self._path_of(row))
            self.check(self._path_of(row))

    def accept(self):
        """The Open button and Enter in the field: what the field shows."""
        path = self.field.path
        if self.src is not None and path and _is_same(path, self.cwd):
            self.say(i18n.t("path.is_dir"))
        elif self.typed or self.lst.current() is None:
            if path:
                self.check(path)
            else:
                self.say(i18n.t("file.no_name"))
        else:
            self.activate()

    def checked(self, path, info):
        if info.kind == "dir":
            self.go(path)
        elif info.kind == "file":
            self.finish(path)
        else:
            self.say(self.field.error or _message("open", path, info))

    def _touch(self):
        waited = super()._touch()
        if waited:
            self.sync()                 # it did not follow the list meanwhile
        return waited

    def end_search(self):
        late, self.late = self.late, None
        if self.lst.search_text is None:
            return late is not None
        self.lst.cancel_search()
        return True

    def status(self):
        text, role = super().status()
        src = self.src
        if text:
            return text, role
        if self.focus == "places" and self.col.current() is not None:
            return safe_name(self.col.current().path), "textMuted"
        if src is None or src.loading:
            files, dirs, _size = src.totals() if src is not None else (0, 0, 0)
            return i18n.t("files.loading", n=files + dirs), "textMuted"
        if src.error is not None:
            return _trouble(self.cwd, src.error), "danger"
        return text, role

    # -- pins ----------------------------------------------------------------
    def _pinned(self, path):
        return any(_is_same(p, path) for p in self.col.pins)

    def pin(self, path):
        """Pin a folder, or unpin it."""
        on = not self._pinned(path)
        if not places.set_pin(path, on):
            self.say(i18n.t("places.pin.failed"))
            return
        self._places(pins=places.pins())
        self.say(i18n.t("places.pin.done" if on else "places.unpin.done",
                        name=_last_part(path)), "success")

    def _pin_menu(self, x, y, path):
        key = "places.unpin" if self._pinned(path) else "places.pin"
        popup_menu(self.app, x, y, [{"label": i18n.t(key),
                                     "action": lambda app: self.pin(path)}])

    # -- drawing -------------------------------------------------------------
    def body_place(self, x, y, w, h):
        lst, col = self.lst, self.col
        col.w = max(18, min(24, w // 5)) if self.with_places and self.lay.w >= _PLACES_FROM else 0
        col.x, col.y, col.h = x, y, h
        left = col.w + 1 if col.w else 0
        lst.x, lst.y, lst.w, lst.h = x + left, y, max(1, w - left - 1), h

    def more_parts(self):
        return ["places"] if self.col.w and self.col.current() is not None else []

    def _bar(self):
        """``(span, rows in all, rows shown)`` of the scrollbar."""
        lst = self.lst
        g = lst._geo()
        return (lst.x + lst.w, lst.y + g.by, g.bh), lst._n(), g.per

    def body_draw(self, scr):
        pal, lst, col, a = self.app.palette, self.lst, self.col, self.lay
        bg, line = _tpart(pal, "dialog", "bg"), _tpart(pal, "dialog", "divider")
        lst.roles.update(bg=bg, header=_tpart(pal, "dialog", "label"))
        if self.late is not None and lst._n():
            text, self.late = self.late, None
            lst.cancel_search()
            lst.quick_search(text)      # it finds more when more rows come in
            self._moved()
        lst.draw(scr, pal, self.app, self.focus == "body")
        seen = self.src, lst.current_name()
        if seen != self.seen and not self.typed and not self.waiting:
            self.seen = seen            # rows came in: the list does not report that
            self.sync()
        (sx, sy, sh), total, per = self._bar()
        if sh > 1:
            draw_scrollbar(scr, sx, sy, sh, total, per, lst.top, self.focus == "body", t=pal)
        if col.w and a.rows:
            col.draw(scr, pal, self.focus == "places")
            scr.vline(col.x + col.w, a.top, a.rows, "│", line, bg)
            if a.rule:
                scr.put(col.x + col.w, a.top - 1, "┬", line, bg)
                scr.put(col.x + col.w, a.top + a.rows, "┴", line, bg)

    def arrows(self):
        return [("◂", self.at > 0, lambda: self.step(-1)),
                ("▸", self.at < len(self.trail) - 1, lambda: self.step(1)),
                ("▴", os.path.dirname(self.cwd) != self.cwd, self.up)]

    def aside(self):
        text = self.lst.search_text
        if text is None:
            return super().aside()
        return (i18n.t("file.find", text=safe_name(text)),
                _tpart(self.app.palette, "dialog", "accent"), None)

    # -- keys ----------------------------------------------------------------
    def shared_key(self, ev):
        if ev == "ALT_LEFT":
            self.step(-1)
        elif ev == "ALT_RIGHT":
            self.step(1)
        elif ev == "ALT_UP":
            self.up()
        elif ev == "CTRL_D":
            self.pin(self.cwd)
        else:
            return super().shared_key(ev)
        return True

    def body_key(self, ev):
        if self.focus == "places":
            self._places_key(ev)
            return
        lst = self.lst
        now = time.monotonic()
        # after a pause the text of a search is only there for Backspace and Esc
        finding = lst.search_text is not None and now - self.searched <= TYPEAHEAD_RESET
        if ev == "BACKSPACE" and lst.search_text is not None:
            self.searched = now
            lst.on_key(ev, self.app)
            self.late = None if lst._n() else lst.search_text
            self._moved()
        elif is_typeahead_key(ev) or (finding and ev == " "):
            self._find(ev, finding)
        elif len(ev) == 5 and ev.startswith("ALT_") and ev[4].isprintable():
            self._find(ev[4], finding)
        else:
            self.end_search()
            row = lst.current()
            if ev == "ENTER":
                self.activate()
            elif ev in ("RIGHT", " "):
                if row is not None and row[FLAGS] & (DIR | PARENT):
                    self.activate()
            elif ev in ("LEFT", "BACKSPACE"):
                self.up()
            elif lst.on_key(ev, self.app):
                self._moved()

    def _find(self, letter, finding):
        """A letter for the search that runs, else for a new one."""
        if not finding:
            self.end_search()
        if finding or letter not in "+-*":      # they mark files in a FileList
            self.searched = time.monotonic()
            self.lst.quick_search(letter, self.app)
            self.late = None if self.lst._n() else self.lst.search_text
            self._moved()

    def _places_key(self, ev):
        col = self.col
        now = col.current()
        if col.move(ev) or now is None:
            return
        if ev in ("ENTER", " ", "RIGHT"):
            self._enter_place(now)
        elif ev == "DELETE" and now.kind == "pin":
            self.pin(now.path)

    def _enter_place(self, place):
        self.named.update(_names(os.path.abspath(place.path)))
        if self.go(place.path):
            self.focus = "body"

    # -- mouse ---------------------------------------------------------------
    def body_mouse(self, kind, mx, my, btn):
        app, lst = self.app, self.lst
        if self.grab != "body" or kind == "MOUSE_DOWN":
            if self.col.hit(mx, my):
                self._places_mouse(kind, mx, my, btn)
                return
        span, total, per = self._bar()
        lx, ly = mx - lst.x, my - lst.y
        if kind == "MOUSE_DOWN":
            self._press_list(mx, my, btn, span, total, per)
        elif kind == "MOUSE_UP":
            lst.on_release(app, lx, ly)
        elif kind == "MOUSE_DRAG":
            if lst.scroll_drag(lx, ly, total, per, span):
                self._follow_bar(per)
            else:
                lst.on_drag(app, lx, ly)
                self._moved()
        else:
            lst.on_wheel(-1 if kind == "MOUSE_WHEEL_UP" else 1, app)
            self.sync()                 # not _moved: a look around keeps typed text

    def _press_list(self, mx, my, btn, span, total, per):
        app, lst = self.app, self.lst
        lx, ly = mx - lst.x, my - lst.y
        last, self.last = self.last, None
        self.focus_on("body")
        if not btn and lst.scroll_click(lx, ly, total, per, span):
            if lst._sb_drag is None:
                self.grab = None        # an arrow or the trough: only the thumb is dragged
            self._follow_bar(per)
            return
        hit = lst._hit_drawn(lx, ly)
        if btn == 1 or hit is None or hit[0] != "item":
            self.grab = None
            if not btn:
                lst.on_click(app, lx, ly)       # a column title
            return
        lst.on_click(app, lx, ly, btn)
        self._moved()
        if btn:
            self.grab = None
            row = lst.current()
            if row is not None and row[FLAGS] & (DIR | PARENT):
                self._pin_menu(mx, my, self._path_of(row))
            return
        now = time.monotonic()
        if last and last[:2] == (self.src, hit[2]) and now - last[2] <= app.DOUBLE_CLICK_SECS:
            self.activate()
        else:
            self.last = self.src, hit[2], now

    def _follow_bar(self, per):
        """The scrollbar moved the window: the cursor stays inside it. Typed
        text stays, as with the wheel."""
        lst = self.lst
        lst.move(max(lst.top, min(lst.sel, lst.top + per - 1)) - lst.sel, self.app)
        self.sync()

    def _places_mouse(self, kind, mx, my, btn):
        col = self.col
        if kind != "MOUSE_DOWN":
            if kind != "MOUSE_UP":
                up = kind == "MOUSE_WHEEL_UP"
                if self.focus == "places":
                    col.move("UP" if up else "DOWN")
                else:
                    col.scroll(-1 if up else 1)
            return
        self.last = self.grab = None
        place = col.at(col.row_at(my))
        if place is None or btn == 1:
            return
        col.sel = col.row_at(my)
        self.focus_on("places")
        if btn:
            self._pin_menu(mx, my, place.path)
        else:
            self._enter_place(place)


def _last(text):
    """What a typed path has behind its last separator."""
    text = clean(text)
    return text[max(text.rfind(s) for s in _SEPS) + 1:]


class _SavePicker(_OpenPicker):
    """The Save dialog: the places and the list as in Open; the folder is the
    path row, the field has the name.

    ``own`` is the name the user typed last, at first the one of the caller.
    The field shows it except while the user types and while the cursor, moved
    by the user (``follows``), is on a file: then it shows the name of that
    file.

    ``fact`` is what is known to be at the path in the field. For the file
    under the cursor the list says it, for any other text the disk is asked,
    after a pause while the user types. When it is a file, the message row
    warns (``warns``). ``warned`` is the _here() a frame with that warning was
    drawn for, until the disk says that no file is there; ``checked`` returns
    no existing file but this one, whatever key or click asked for it."""
    marks = False
    field_label = "files.col.name"

    def __init__(self, *args, **kw):
        super().__init__(*args, **kw)
        self.own, self.name = self.name, ""     # ``name`` would select a row
        self.follows = False
        self.fact = None                # (_here(), PathInfo)
        self.asked = None               # the _here() that ``fact`` is, or will be, about
        self.look_timer = None
        self.warned = None
        self.uncut = None               # the text before a run of deletions, "" if not typed
        self.focus = "field"

    def make_field(self):
        return PathField(0, 0, mode="save", check=False, browse=False, on_change=self._typed)

    # -- the dialog's life ---------------------------------------------------
    def show_start(self, path):
        self._show_name(self.own)
        self._select_stem()

    def end(self):
        self._stop_look()
        super().end()

    def _found(self, got):
        first = self.src is None
        if first and got[1]:            # the start was a file
            self.own = self.own or got[1]
        super()._found(got)
        if first and self.focus == "field" and not self.typed:
            self._select_stem()
        if self.waiting:                # the name is in another folder now
            self.check(self.field.path)

    def _seek(self):
        self.wanted = None              # the field has the name, with or without a row

    # -- the name ------------------------------------------------------------
    def _text_of(self, name):
        """What to put into the field for the file ``name`` in this folder."""
        path = os.path.join(self.cwd, name)
        for text in (name, '"%s"' % name):
            if resolve(text, self.cwd) == resolve('"%s"' % path):
                return text
        return path                     # "~" means another place

    def _show_name(self, name, row=None):
        """``row``: the one of that name, when the list has it."""
        f, text = self.field, self._text_of(name) if name else ""
        if f.value != text:
            f.value = text
            f.caret, f.sel_anchor = len(text), None
        f._given = frozenset(_names(f.path))
        if row is not None and row[SIZE] is not None and not row[FLAGS] & (LINK | SPECIAL):
            self._stop_look()
            self.asked = self._here()
            self.fact = self.asked, PathInfo("file", row[SIZE], row[MTIME])

    def _select_stem(self):
        f, name = self.field, _last(self.field.value)
        if name:                        # else an empty selection would stay behind
            at = f.value.rfind(name)
            f.sel_anchor, f.caret = at, at + len(os.path.splitext(name)[0])

    def _keep(self, text):
        """Remember the name in ``text``, which the user typed, unless it is
        the name of a folder."""
        self.uncut = None
        name = _last(text)
        if name in ("", ".", "..") or _bare(name):
            return
        info = self._info() if text == self.field.value else None
        rows = self.src.rows(0, self.src.count()) if self.src is not None else ()
        if not (info is not None and info.kind == "dir") and not any(
                row[FLAGS] & DIR and _is_same(row[0], name) for row in rows):
            self.own = name

    def drop_typed(self):
        if self.typed:
            self._keep(self.field.value)
        self.uncut = None
        super().drop_typed()

    def sync(self):
        """The name of the file under the cursor into the field, else the
        user's own, unless the user types there."""
        if self.typed or self.waiting or self.src is None:
            return
        name = self.lst.current_name() if self.follows else None
        row = self.src.row(self.lst.sel) if name is not None else None
        if row is not None and not row[FLAGS] & (DIR | PARENT):
            self._show_name(name, row)
        elif row is not None or not self.follows or not self.src.count():
            self._show_name(self.own)

    def _moved(self):
        self.follows = True
        super()._moved()
        self.field.caret, self.field.sel_anchor = len(self.field.value), None

    def _show(self, stand):
        self.follows = False
        super()._show(stand)

    def _enter_place(self, place):
        # also the place of the folder shown keeps a typed name, which the
        # file under the cursor would else replace
        if self.typed:
            self.follows = False
        super()._enter_place(place)

    def reread(self):
        self.asked = None               # ask again what is there, too
        super().reread()

    def focus_on(self, part):
        if self.focus == "field" != part and self.typed:
            self._keep(self.field.value)
        super().focus_on(part)

    # -- what is there -------------------------------------------------------
    def _here(self):
        return self.field.value, self.field.path

    def _info(self):
        """What is known to be at the path in the field, or None."""
        return self.fact[1] if self.fact is not None and self.fact[0] == self._here() else None

    def _refused(self):
        """A character in the name that the system does not take. Looks at the
        text: "a:b" is a path on another drive."""
        name = _last(self.field.value)
        return "" if _bare(clean(self.field.value)) else _refused(name)

    def _look(self):
        """Ask what is at the path in the field if that is another one than
        last time."""
        here = self._here()
        if here == self.asked or self.waiting or self.over:
            return
        self._stop_look()
        self.asked = here
        if self._refused():
            self.fact = here, PathInfo("bad")
        elif here[1]:
            self.look_timer = self.app.call_later(_PAUSE if self.typed else 0, self._ask, here)

    def _stop_look(self):
        if self.look_timer is not None:
            self.look_timer.cancel()
            self.look_timer = None

    def _ask(self, here):
        self.look_timer = None

        def done(info):
            if here == self._here() and not self.over:
                self.told(here[1], info)
                self.app.invalidate()

        if here == self._here() and not self.over:
            self.field.verify(self.app, done, typed=self.chosen())

    def told(self, path, info):
        if path == self.field.path:
            self.fact = self._here(), info
            if info.kind != "file":
                self.warned = None      # a file that comes back is another one

    def warns(self):
        """Is the message row the warning that the file exists?"""
        info = self._info()
        return bool(info is not None and info.kind == "file"
                    and not self.waiting and not self.said)

    def _warning(self, room):
        """The text of the warning; a long name loses its start when the text
        is wider than ``room``."""
        path, info = self.field.path, self._info()
        name = safe_name(os.path.basename(path))
        if not _is_same(os.path.dirname(path), self.cwd):
            name = safe_name(clean(self.field.value))

        def text(name):
            return i18n.t("file.exists", name=name, size=i18n.fmt_bytes(info.size or 0),
                          date=_fmt_when(i18n.t("fmt.datetime"), info.mtime or 0))

        rest = display_width(text(""))
        return text(_tail_fit(name, max(8, room - rest)))

    def _why(self, path, info):
        """What is wrong with ``path``, the one in the field."""
        bad = self._refused()
        if bad:
            return _not_allowed(bad)
        if clean(self.field.value)[-1:] in tuple(_SEPS):
            path = os.path.join(path, "")       # "new/" names a folder
        return safe_name(_message("save", path, info))

    def status(self):
        info = self._info()
        if self.warns():
            return self._warning(self.lay.w - 4), "warning"
        if (info is not None and self.typed and self.focus == "field" and not self.field.ghost
                and not self.waiting and not self.said):
            text = self._why(self.field.path, info)
            if text:
                return text, "danger"
        return super().status()

    def draw(self, scr):
        self._look()
        before = self.warns()
        super().draw(scr)
        self._look()                    # the rows that came in may have changed the name
        if self.warns() != before:
            super().draw(scr)
        if self.warned != self._here():
            self.warned = None
        # in a very small box the message row is on the path row or outside
        if self.warns() and self.lay.message > self.lay.y + 1:
            self.warned = self._here()

    # -- the end -------------------------------------------------------------
    def buttons(self):
        """The main button keeps its width: a click never meets another one."""
        names = [i18n.t("file.save"), i18n.t("file.replace")]
        text = names[self.warns()]
        room = max(display_width(s) for s in names) - display_width(text)
        return [("cancel", i18n.t("file.cancel")),
                ("ok", " " * (room // 2) + text + " " * (room - room // 2))]

    def activate(self):
        row = self.lst.current()
        if row is None or row[FLAGS] & (DIR | PARENT):
            super().activate()
            return
        self.follows = True
        self.drop_typed()
        self._show_name(row[0], row)
        self.check(self.field.path)

    def accept(self):
        """The main button and Enter in the field: what the field shows."""
        path = self.field.path
        if not path:
            self.say(i18n.t("file.no_name"))
        elif self._refused():
            self.say(self._why(path, None))
        elif _is_same(path, self.cwd):
            self.say(i18n.t("path.is_dir"))
        else:
            self.check(path)

    def check(self, path):
        self._stop_look()
        self.asked = self._here()       # this asks for it as well
        super().check(path)

    def checked(self, path, info):
        if path != self.field.path:
            return                      # the folder is another one meanwhile
        if info.kind == "dir":
            typed, self.typed = self.typed, False       # no name for the file
            if not self.go(path):
                self.typed = typed
            return
        if self.typed:
            self._keep(self.field.value)
        if info.kind == "missing":
            self.finish(path)
        elif info.kind != "file":
            self.say(self._why(path, info))
        elif self.warned == self._here() and (not self.ask_overwrite or self._may_replace()):
            self.finish(path)

    def _may_replace(self):
        lines = textwrap.wrap(self._warning(200), max(20, min(60, self.app.screen.cols - 14)))
        return self.app.confirm(i18n.t("file.replace"), lines)

    # -- a new folder, keys --------------------------------------------------
    def new_folder(self):
        path = self.make_folder(self.cwd) if self.src is not None else None
        if path is not None:
            self.go(path)

    def aside(self):
        if self.lst.search_text is not None:
            return super().aside()
        text = "+ %s  F7" % i18n.t("file.new_folder") if self.lay.w >= 50 else "+ F7"
        return text, _tpart(self.app.palette, "dialog", "accent"), self.new_folder

    def shared_key(self, ev):
        if ev == "F7":
            self.new_folder()
            return True
        return super().shared_key(ev)

    def field_key(self, ev):
        if ev in ("DOWN", "UP"):
            self.focus_on("body")
            self.body_key(ev)
            return
        self._edit(super().field_key, ev)

    def field_paste(self, text):
        self._edit(super().field_paste, text)

    def field_tab(self):
        before = self.field.value
        self._edit(lambda _key: self.field.take_ghost(), "TAB")
        return self.field.value != before

    def _edit(self, change, what):
        """``change(what)`` on the field. A typed name that is replaced in one
        go, or deleted to the end, is remembered: as it was before the first
        deletion, for what is left of a name is none."""
        f, before, typed = self.field, self.field.value, self.typed
        whole = f.selection() == (0, len(before))
        change(what)
        after = f.value
        if after == before:
            return
        if self.uncut is None:
            self.uncut = before if typed else ""
        same = len(os.path.commonprefix([before, after]))
        if whole or not after:
            self._keep(self.uncut)
        elif len(after) > len(before) or not before.endswith(after[same:]):
            self.uncut = None           # no deletion


class _FolderPicker(_Picker):
    """The folder picker: a tree with the drives as roots.

    It starts with the root of the start folder alone, taken from the path, so
    that nothing waits for ``places.drives``; the other roots come in later.
    ``guess`` is the start folder while the disk has not said yet whether it
    is there.

    ``at`` is the cursor: ``(node, more)``, ``more`` for the row "Load more"
    of that folder. The path row and the field follow it, except while the
    user types: then the path row keeps the folder a relative path is meant
    from.

    The tree reads the hidden folders too, and ``rows`` leaves them out. So
    the switch needs no disk, and what stays in sight stays open."""
    hidden_switch = False               # only Alt+.
    remember = False                    # finish() adds the folder itself

    def __init__(self, app, title, start=".", filters=None, name="", ask_overwrite=False,
                 links=True):
        super().__init__(app, title, start, links=links)
        self.tree = None                # made in begin()
        self.guess = None
        self.at = None
        self.rows = []                  # (node, depth, more), as FolderTree.rows()
        self.shown = []                 # the rows of the last frame
        self.drives = []
        self.search = None              # the text of a search
        self.searched = 0.0             # when its last key came
        self.timer = None
        self.with_new = True            # is there room for the button?
        self.fresh = True               # no frame yet: the window is not placed
        self.lst = ListBox(0, 0, [])    # cursor, window and scrollbar, not the drawing

    def make_field(self):
        return PathField(0, 0, mode="dir", check=False, browse=False, on_change=self._typed)

    # -- the dialog's life ---------------------------------------------------
    def begin(self):
        until = time.monotonic() + GRACE
        start = self.cwd
        drives = _Task(self.app, places.drives, self._drives)
        _Task(self.app, lambda: _nearest(start, **self.asks), self._found).take(GRACE)
        if self.tree is None:
            self._plant(start)
            self.guess = self.at[0]
        self._settle(until, parents=True)
        drives.take(until - time.monotonic())

    def end(self):
        if self.timer is not None:
            self.timer.cancel()
        if self.tree is not None:
            self.tree.stop()

    def finish(self, path):
        super().finish(path)
        if path is not None:
            places.add_recent(path, self.app.recent_folders)

    def _found(self, got):
        """The start folder is known. When it is another one than the guess,
        it takes its place, unless the user is somewhere else by now."""
        if self.over:
            return
        if not callable(self.links):
            self.named.update(_names(got[0]))
        if self.tree is None:
            self._plant(got[0])
        elif self.at == (self.guess, False) and not _is_same(got[0], self.guess.path):
            self.tree.stop()
            self._plant(got[0])
            self.cwd = self.field.base = got[0]     # also for text typed meanwhile
            self.fill()
            self._watch()
            self.app.invalidate()

    def _plant(self, path):
        self.tree = FolderTree(path, roots=[_anchor(path)], hidden=True, links=self.links,
                               named=self.named)
        self.at = self.tree.current, False
        self.fresh = True
        self._add_roots()

    def _drives(self, got):
        self.drives = [place.path for place in got]
        if self.tree is not None and not self.over:
            self._add_roots()
            self.fill()
            self.app.invalidate()

    def _add_roots(self):
        """The drives that are no roots yet, in their places. A volume that is
        mounted below a root is found there."""
        roots = self.tree.roots
        have = {_key_of(root.path) for root in roots}
        roots += [Folder(path) for path in self.drives
                  if _key_of(path) not in have and _is_same(_anchor(path), path)]
        roots.sort(key=lambda root: (root.path[:2] == "\\\\", _key_of(root.path)))

    # -- reading folders -----------------------------------------------------
    def _settle(self, until, parents=False):
        """Wait for the folder that loads, with ``parents`` also for the ones
        that load by themselves after it. Then show what there is."""
        tree = self.tree
        while True:
            node = tree.active
            tree.wait(until - time.monotonic())
            if not parents or tree.active in (None, node):
                break
        self.fill()
        self._watch()

    def _watch(self):
        """Look again soon while anything loads."""
        tree = self.tree
        if self.timer is None and not self.over and (
                tree.waiting or (tree.active is not None and tree.active.state == "loading")):
            self.timer = self.app.call_later(0.05, self._poll)

    def _poll(self):
        self.timer = None
        if self.over:
            return
        if self.tree.poll():
            self.fill()
            self.app.invalidate()
        self._watch()

    def _load(self, read, node):
        """``read(node)`` starts a scan: give it ``GRACE`` seconds."""
        read(node)
        self._settle(time.monotonic() + GRACE)

    def reread(self):
        """The folder under the cursor again. A scan of it that still runs is
        left alone."""
        node = self.at[0]
        if node is not self.tree.active or node.state != "loading":
            self._load(self.tree.reload, node)

    def toggle_hidden(self):
        self.hidden = not self.hidden
        self.fill()

    # -- the rows ------------------------------------------------------------
    def _has_folders(self, node):
        """Is there a folder in it that shows, as far as is known?"""
        return any(self.hidden or not child.hidden for child in node.children.values())

    def _is_open(self, node):
        """Does a row below ``node`` belong to it, or may one come?"""
        return node.expanded and (node.state in ("loading", "partial")
                                  or self._has_folders(node))

    def _project(self):
        """The rows of the tree without the hidden folders. "Load more" stays
        while it loads if the cursor is on it: Enter twice must not return
        the folder that takes its place."""
        rows, skip = [], None
        node, more = self.at
        held = None                     # depth of the folder that keeps "Load more"
        for row in self.tree.rows():
            depth = row[1]
            if held is not None and depth <= held:
                rows.append((node, held + 1, True))
                held = None
            if skip is not None and depth > skip:
                continue
            skip = depth if row[0].hidden and not self.hidden else None
            if skip is None:
                rows.append(row)
                if more and row[0] is node and node.state == "loading" and node.expanded:
                    held = depth
        if held is not None:
            rows.append((node, held + 1, True))
        return rows

    def fill(self):
        """Make the rows anew. The cursor stays on its row, and that on its
        line of the screen, as far as both are still there."""
        lst, before = self.lst, self.lst.sel
        rows = self.rows = lst.items = self._project()
        where = {(node, more): i for i, (node, _depth, more) in enumerate(rows)}
        node, more = self.at
        i = where.get(self.at)
        if i is None and more:          # all is loaded: the row that is there now
            i = min(before, len(rows) - 1)
            if not _inside(rows[i][0], node):
                i = None
        while i is None:                # closed, hidden or gone: the folder above it
            i = where.get((node, False))
            node = node.parent
        lst.sel, self.at = i, (rows[i][0], rows[i][2])
        lst.top += i - before
        self.sync()

    def sync(self):
        """The folder under the cursor into the path row and the field, unless
        the user typed there."""
        if self.typed or self.waiting:
            return
        path = self.at[0].path
        if self.field.value != os.path.join(path, ""):
            self.show_path(path, folder=True)
        self.cwd = self.field.base = path

    def _put(self, i):
        """The cursor to row ``i``; typed text stays."""
        self.lst.sel, self.at = i, (self.rows[i][0], self.rows[i][2])
        self.sync()

    def move(self, i):
        """The user moved the cursor to row ``i``: typed text goes."""
        self.typed = self.field.check = False
        self._put(i)

    def select(self, node):
        self.move(next(i for i, row in enumerate(self.rows) if row[0] is node and not row[2]))

    def _reveal(self, path):
        """The cursor to the folder ``path``, also when nothing has read it
        yet. It is shown even if it is hidden: it was asked for."""
        node = self.tree.reveal(path)
        self._settle(time.monotonic() + GRACE)
        self.select(node)

    def go(self, path, record=True):
        """The cursor to a folder of the path row."""
        node = self.at[0]
        while node is not None and not _is_same(node.path, path):
            node = node.parent
        if node is None:
            self._reveal(path)
        else:
            self.select(node)

    # -- opening and closing -------------------------------------------------
    def open(self, node):
        """Show what is in ``node``. One that could not be read is tried
        again, and so is one that was left before anything of it came."""
        self.tree.expand(node)
        if node.state == "partial" and not node.children:
            self.tree.load_more(node)
        self._settle(time.monotonic() + GRACE)

    def close(self, node):
        self.tree.collapse(node)
        self.fill()
        self._watch()                   # the parents may go on

    def toggle(self, node):
        (self.close if self._is_open(node) else self.open)(node)

    # -- the end -------------------------------------------------------------
    def activate(self):
        """Enter in the tree."""
        node, more = self.at
        if more:
            self._load(self.tree.load_more, node)
        else:
            self.select(node)
            self.accept()

    def accept(self):
        """The main button and Enter in the field: what the field shows."""
        if self.field.path:
            self.check(self.field.path)
        else:
            self.say(i18n.t("file.no_name"))

    def checked(self, path, info):
        if info.kind == "dir":
            self.finish(path)
        else:
            self.say(self.field.error or _message("dir", path, info))
            self.sync()                 # the cursor may be elsewhere by now

    def _touch(self):
        waited = super()._touch()
        if waited:
            self.sync()                 # it did not follow the cursor meanwhile
        return waited

    def new_folder(self):
        path = self.make_folder(self.at[0].path)
        if path is not None:
            self._reveal(path)
            self.focus_on("body")

    # -- Esc and searching ---------------------------------------------------
    def end_search(self):
        was, self.search = self.search, None
        return was is not None

    def escape(self):
        tree = self.tree
        if self.end_search():
            return True
        if tree.active is None or tree.active.state != "loading" or tree.quiet:
            return False
        tree.stop()
        self.fill()
        self._watch()
        return True

    def _find(self, text):
        """Search for ``text`` from the cursor on."""
        self.search, self.searched = text or None, time.monotonic()
        rows, now = self.rows, self.lst.sel
        for i in list(range(now, len(rows))) + list(range(now)):
            node, _depth, more = rows[i]
            if text and not more and _last_part(node.path).lower().startswith(text.lower()):
                self.move(i)
                break

    # -- messages, path row, buttons -----------------------------------------
    def status(self):
        text, role = super().status()
        active, node = self.tree.active, self.at[0]
        if text or self.typed:
            return text, role
        if active is not None and active.state == "loading" and not self.tree.quiet:
            return i18n.t("files.loading", n=len(active.children)), "textMuted"
        if node.state == "error":
            return _trouble(node.path, node.why), "danger"
        return text, role

    def aside(self):
        role = _tpart(self.app.palette, "dialog", "accent")
        if self.search is not None:
            return i18n.t("file.find", text=safe_name(self.search)), role, None
        if not self.with_new:
            return "+ F7", role, self.new_folder
        return super().aside()

    def buttons(self):
        new = [("new", "+ " + i18n.t("file.new_folder"))] if self.with_new else []
        return new + [("cancel", i18n.t("file.cancel")), ("ok", i18n.t("file.choose"))]

    def press(self, button):
        if button == "new":
            self.new_folder()
        else:
            super().press(button)

    def layout(self, scr):
        self.with_new = True
        a = super().layout(scr)
        labels = [display_width(label) for _id, label in self.buttons()]
        if sum(labels) + 4 * len(labels) + 2 * (len(labels) - 1) > a.w - 4:
            self.with_new = False       # the path row has it then
            a = super().layout(scr)
        return a

    # -- drawing -------------------------------------------------------------
    def body_place(self, x, y, w, h):
        self.lst.x, self.lst.y, self.lst.w, self.lst.h = x, y, max(1, w - 1), h

    def _bar(self):
        """``(span, rows in all, rows shown)`` of the scrollbar."""
        lst = self.lst
        return (lst.x + lst.w, lst.y, lst.h), len(self.rows), max(1, lst.h)

    def _indent(self, depth):
        """Cells in front of the marker. Very deep folders share a column, so
        that there is room for their names."""
        return 1 + 2 * min(depth, max(0, self.lst.w - 14) // 2)

    def body_draw(self, scr):
        pal, lst, focused = self.app.palette, self.lst, self.focus == "body"
        span, total, per = self._bar()
        if self.fresh and lst.h > 0:
            self.fresh = False
            lst.top = lst.sel - per // 3        # the folders above it are in sight
        lst.sel, lst.top = _clamp_view(lst.sel, lst.top, total, per)
        self.shown = self.rows[lst.top:lst.top + lst.h]
        for line, row in enumerate(self.shown):
            self._draw_row(scr, pal, lst.y + line, row, lst.top + line == lst.sel, focused)
        if lst.h > 1:
            draw_scrollbar(scr, *span, total, per, lst.top, focused, t=pal)

    def _draw_row(self, scr, pal, y, row, on, focused):
        node, depth, more = row
        lst = self.lst
        fg, bg = _tpart(pal, "dialog", "fg"), _tpart(pal, "dialog", "bg")
        muted, accent = _tpart(pal, "dialog", "muted"), _tpart(pal, "dialog", "accent")
        attr = 0
        if on:
            attr = BOLD
            fg, bg = ((_tpart(pal, "dialog", "selFg"), _tpart(pal, "dialog", "selBg"))
                      if focused else ("text", "border"))
            muted = accent = fg
            scr.fill(lst.x, y, lst.w, 1, " ", fg, bg)
        note, role = "", muted
        if node.state == "loading" and (more or self.at != (node, True)):
            note = i18n.t("file.loading")
        elif node.state == "error" and not more:
            # Windows: "not ready" (21) and "in use" (32) are of that type, too
            denied = isinstance(node.why, NotFollowed) or (
                isinstance(node.why, PermissionError)
                and getattr(node.why, "winerror", None) in (None, 5))
            note = i18n.t("file.no_access") if denied else safe_name(
                getattr(node.why, "strerror", None) or node.error)
            role = fg if on else "danger"
        x = lst.x + self._indent(depth)
        room = lst.x + lst.w - 1 - (x + 2)
        if room <= 0:
            return
        if more:
            text = note or i18n.t("file.more")
            scr.text(x + 2, y, text, accent, bg, attr, clip=room, ellipsis=True)
            return
        if self._is_open(node):
            scr.put(x, y, "▾", muted, bg)
        elif node.state != "loaded" or self._has_folders(node):
            scr.put(x, y, "▸", muted, bg)
        name = _last_part(node.path)
        name = safe_name(name + "/" if node.parent else name.rstrip(_SEPS) or name)
        if note:
            note = scr.fit(note, max(0, room - min(display_width(name), room // 2) - 2),
                           ellipsis=True)
        width = room - (display_width(note) + 2 if note else 0)
        scr.text(x + 2, y, name, fg, bg, attr, clip=width, ellipsis=True)
        if note:
            scr.text(x + 2 + min(display_width(name), width) + 2, y, note, role, bg)

    # -- keys ----------------------------------------------------------------
    def shared_key(self, ev):
        if ev == "F7":
            self.new_folder()
            return True
        return super().shared_key(ev)

    def body_key(self, ev):
        # after a pause the text of a search is only there for Backspace and Esc
        finding = (self.search is not None
                   and time.monotonic() - self.searched <= TYPEAHEAD_RESET)
        text = self.search if finding else ""
        if ev == "BACKSPACE" and self.search is not None:
            self._find(self.search[:-1])
        elif is_typeahead_key(ev) or (finding and ev == " "):
            self._find(text + ev)
        elif len(ev) == 5 and ev.startswith("ALT_") and ev[4].isprintable():
            self._find(text + ev[4])
        else:
            self.end_search()
            self._tree_key(ev)

    def _tree_key(self, ev):
        node, more = self.at
        if ev == "ENTER" or (more and ev in ("RIGHT", " ")):
            self.activate()
        elif ev in ("RIGHT", " "):
            self.move(self.lst.sel)
            self.open(node)
        elif ev in ("LEFT", "BACKSPACE"):
            if more:
                self.select(node)
            elif ev == "LEFT" and self._is_open(node):
                self.move(self.lst.sel)
                self.close(node)
            elif node.parent is not None:
                self.select(node.parent)
        else:
            to = _nav(ev, self.lst.sel, len(self.rows), max(1, self.lst.h - 1))
            if to is not None:
                self.move(to)

    # -- mouse ---------------------------------------------------------------
    def body_mouse(self, kind, mx, my, btn):
        lst = self.lst
        span, total, per = self._bar()
        if kind == "MOUSE_DOWN":
            self._press_tree(mx, my, btn)
        elif kind == "MOUSE_DRAG":
            if lst.scroll_drag(mx - lst.x, my - lst.y, total, per, span):
                self._follow_bar(per)
            else:
                self.move(max(0, min(total - 1, lst.top + my - lst.y)))
        elif kind != "MOUSE_UP":        # the wheel: a look around keeps typed text
            step = -1 if kind == "MOUSE_WHEEL_UP" else 1
            self._put(max(0, min(total - 1, lst.sel + step)))

    def _press_tree(self, mx, my, btn):
        lst, line = self.lst, my - self.lst.y
        span, total, per = self._bar()
        last, self.last = self.last, None
        self.focus_on("body")
        if not btn and lst.scroll_click(mx - lst.x, line, total, per, span):
            if lst._sb_drag is None:
                self.grab = None        # an arrow or the trough: only the thumb is dragged
            self._follow_bar(per)
            return
        row = self.shown[line] if line < len(self.shown) else None
        if btn or row not in self.rows:         # it went away after the last frame
            self.grab = None
            return
        self.move(self.rows.index(row))
        node, depth, more = row
        now = time.monotonic()
        if more:
            self.grab = None
            self.activate()
        elif mx == lst.x + self._indent(depth) or (
                last and last[0] is node and now - last[1] <= self.app.DOUBLE_CLICK_SECS):
            self.grab = None
            self.toggle(node)
        else:
            self.last = node, now

    def _follow_bar(self, per):
        """The scrollbar moved the window: the cursor stays inside it. Typed
        text stays, as with the wheel."""
        lst = self.lst
        self._put(max(lst.top, min(lst.sel, lst.top + per - 1)))
