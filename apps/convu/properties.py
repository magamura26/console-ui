"""File > Properties: what the open file is. It changes nothing.

``PropertiesBox`` is the dialog. It knows no file: whoever opens it gives the
rows and the buttons. ``show`` fills it for a document of ConVU; a host whose
documents are copies of something else overrides ``DocumentHost.properties`` and
fills a box of its own (ConNAV does).

Nothing is computed unasked: a checksum is made after a press on its button, on
a worker thread, and Cancel or Escape ends it.
"""

import hashlib
import os
import stat
import zlib
from datetime import datetime

from console_ui import i18n
from console_ui.screen import BOLD, display_width, segments
from console_ui.themes import part

from .core.document import safe

__all__ = ["CLOSE", "PropertiesBox", "SUMS", "document_rows", "show"]

#: The id of the last button, which is the default and what Escape means.
CLOSE = "close"
#: The id of a button that ends what is under way; Escape presses it.
CANCEL = "cancel"
#: The checksums, the usual one first.
SUMS = (("sha256", "SHA-256"), ("md5", "MD5"), ("crc32", "CRC-32"))
#: Bytes read at a time for a checksum.
CHUNK = 1 << 20

#: What the attributes of Windows are called.
WINDOWS = ((0x1, "Read-only"), (0x2, "Hidden"), (0x4, "System"), (0x20, "Archive"),
           (0x100, "Temporary"), (0x200, "Sparse"), (0x400, "Reparse point"),
           (0x800, "Compressed"), (0x1000, "Offline"),
           (0x2000, "Not in the index of the contents"), (0x4000, "Encrypted"))


def _pieces(text, width):
    """All of ``text`` in rows of at most ``width`` columns."""
    rows, used = [""], 0
    for piece, columns in segments(text):
        if used + columns > width and rows[-1]:
            rows.append("")
            used = 0
        rows[-1] += piece
        used += columns
    return rows


class PropertiesBox:
    """``rows``: ``(id, label, value)`` each, the texts safe to draw; a value
    that is too long goes on in the next line, so nothing of it is cut.
    ``buttons()`` answers ``[(id, label), ...]`` for every frame, the last one
    ``CLOSE``. ``press(id)`` is called for every other one, with the box still
    open; True closes the box and is what ``run`` answers with the id.

    Up, Down, PgUp, PgDn, Home, End and the wheel move the rows, Left, Right and
    Tab the buttons. Ctrl+C copies all rows, a click one value."""

    WIDE = 76

    def __init__(self, app, title, rows, buttons, press, hint=""):
        self.app, self.title, self.hint = app, title, hint
        self.rows, self.buttons, self.press = list(rows), buttons, press
        self.top, self.on = 0, CLOSE
        self.closed = False
        self._lines, self._room, self._last = [], 1, 0

    def set(self, id, label, value):  # noqa: A002
        """Change the row ``id``, or add it below the others and show it."""
        row = (id, label, value)
        for i, old in enumerate(self.rows):
            if old[0] == id:
                self.rows[i] = row
                break
        else:
            self.rows.append(row)
            self.top = len(self._lines) + len(self.rows)    # the end; the next frame says where
        self.app.invalidate()

    def drop(self, id):  # noqa: A002
        """Take the row ``id`` away."""
        self.rows = [row for row in self.rows if row[0] != id]
        self.app.invalidate()

    def value(self, id):  # noqa: A002
        return next((value for name, _label, value in self.rows if name == id), None)

    def run(self):
        """Show the box; the id of the button that closed it."""
        try:
            return self.app.modal(self._handle, self.draw) or CLOSE
        finally:
            self.closed = True

    # ---- the picture ---------------------------------------------------------
    def _layout(self, scr):
        """``(x, y, w, h, [[(button, label), ...], ...])``."""
        w = max(12, min(self.WIDE, scr.cols - 4))
        buttons = [(name, "  %s  " % label) for name, label in self.buttons()]
        names = [name for name, _label in buttons]
        if self.on not in names:
            self.on = CANCEL if CANCEL in names else CLOSE
        laid, used = [[]], -2
        for name, label in buttons:
            columns = display_width(label)
            if laid[-1] and used + 2 + columns > w - 2:
                laid.append([])
                used = -2
            laid[-1].append((name, label))
            used += 2 + columns
        head = min(max([display_width(row[1]) for row in self.rows] or [0]), (w - 4) // 2)
        room = max(1, w - 4 - head - 2)
        self._lines = [(i, label if n == 0 else "", piece)
                       for i, (_id, label, value) in enumerate(self.rows)
                       for n, piece in enumerate(_pieces(value, room))]
        self._head = head
        more = len(laid) + bool(self.hint) + 3      # the frame and a blank row
        self._room = max(1, min(len(self._lines), scr.rows - more))
        self._last = max(0, len(self._lines) - self._room)
        self.top = max(0, min(self.top, self._last))
        h = self._room + more
        return max(0, (scr.cols - w) // 2), max(0, (scr.rows - h) // 2), w, h, laid

    def _spots(self, x, y, w, h, laid):
        """``[(button, row, x0, x1, label), ...]``."""
        out = []
        for row, line in enumerate(laid, y + h - 1 - len(laid)):
            at = x + max(1, (w - sum(display_width(label) + 2 for _n, label in line) + 2) // 2)
            for name, label in line:
                wide = display_width(label)
                out.append((name, row, at, at + wide,
                            "\u25ba" + label[1:-1] + "\u25c4" if name == self.on else label))
                at += wide + 2
        return out

    def draw(self, scr):
        pal = self.app.palette
        x, y, w, h, laid = box = self._layout(scr)
        fg, bg = part(pal, "dialog", "fg"), part(pal, "dialog", "bg")
        border, dim = part(pal, "dialog", "border"), part(pal, "dialog", "dim")
        scr.shadow(x, y, w, h)
        scr.box(x, y, w, h, border, bg, "single")
        scr.fill(x + 1, y + 1, w - 2, h - 2, " ", fg, bg)
        scr.text_center(x, y, w, " %s " % self.title, part(pal, "dialog", "titleFg"),
                        part(pal, "dialog", "titleBg"), BOLD, clip=w - 4, ellipsis=True)
        for i, (_row, label, said) in enumerate(self._lines[self.top:self.top + self._room]):
            scr.text(x + 2, y + 1 + i, label, dim, bg, clip=self._head, ellipsis=True)
            scr.text(x + 4 + self._head, y + 1 + i, said, fg, bg,
                     clip=max(0, w - 6 - self._head))
        if self.top > 0:
            scr.put(x + w - 1, y + 1, "\u25b2", border, bg)
        if self.top < self._last:
            scr.put(x + w - 1, y + self._room, "\u25bc", border, bg)
        if self.hint:
            scr.text_center(x, y + h - 2 - len(laid), w, self.hint, dim, bg, 0, clip=w - 4,
                            ellipsis=True)
        for name, row, x0, _x1, label in self._spots(*box):
            on = name == self.on
            scr.text(x0, row, label, part(pal, "dialog", "selFg") if on else fg,
                     part(pal, "dialog", "selBg") if on else bg, BOLD if on else 0,
                     clip=x + w - 1 - x0)

    # ---- the keys --------------------------------------------------------------
    def _press(self, name):
        if name == CLOSE:
            return CLOSE
        return name if self.press(name) is True else self.app._CONTINUE

    def _handle(self, ev):
        app, box = self.app, self._layout(self.app.screen)
        x, y, w, _h, _laid = box
        names = [name for name, _label in self.buttons()]
        if isinstance(ev, tuple):
            if ev[0] == "MOUSE_DOWN":
                for name, row, x0, x1, _label in self._spots(*box):
                    if ev[2] == row and x0 <= ev[1] < x1:
                        self.on = name
                        return self._press(name)
                line = self.top + ev[2] - y - 1
                if x < ev[1] < x + w - 1 and self.top <= line < self.top + self._room:
                    app.copy(self.rows[self._lines[line][0]][2])
            elif ev[0] in ("MOUSE_WHEEL_UP", "MOUSE_WHEEL_DOWN"):
                self.top += -1 if ev[0] == "MOUSE_WHEEL_UP" else 1
        elif ev in ("ESCAPE", "F10", "CTRL_Q"):
            return self._press(CANCEL if CANCEL in names else CLOSE)
        elif ev == "CTRL_C":
            app.copy("".join("%s: %s\n" % row[1:] for row in self.rows))
        elif ev in ("ENTER", " "):
            return self._press(self.on)
        elif ev in ("RIGHT", "TAB"):
            self.on = names[(names.index(self.on) + 1) % len(names)]
        elif ev in ("LEFT", "BACKTAB", "SHIFT_TAB"):
            self.on = names[(names.index(self.on) - 1) % len(names)]
        elif ev in ("UP", "DOWN", "PGUP", "PGDN", "HOME", "END"):
            self.top = {"UP": self.top - 1, "DOWN": self.top + 1, "PGUP": self.top - self._room,
                        "PGDN": self.top + self._room, "HOME": 0, "END": self._last}[ev]
        return app._CONTINUE


# ---------------------------------------------------------------------------
# a document of ConVU
# ---------------------------------------------------------------------------

def document_rows(doc):
    """``[(id, value), ...]``: what the open document says besides about itself.
    ``memory``: the size of a text that has changes; ``encoding``; ``picture``;
    ``byte`` or ``row``: where the page is."""
    out = []
    if getattr(doc, "dirty", False):
        out.append(("memory", i18n.fmt_size_both(doc.buffer.size)))
    if doc.state.mode == "image" and doc.picture is not None:
        width, height = doc.picture.pixels
        out.append(("picture", "%s, %s x %s" % (doc.image.format, format(width, ","),
                                                format(height, ","))))
        return out
    out.append(("encoding", str(doc.view.encoding)))
    if doc.state.mode == "editor":
        out.append(("byte", str(doc.buffer.cursor)))
    elif doc.widget is doc.view:
        out.append(("byte", str(doc.view.visible_range()[0])))
    else:
        out.append(("row", str(doc.preview.top + 1)))
    return out


_LABELS = {"memory": "In memory", "encoding": "Encoding", "picture": "Picture", "byte": "Byte",
           "row": "Preview row"}


def _kind(doc):
    if doc.image:
        return "Picture"
    if doc.binary:
        return "Binary"
    return "Text" + (", " + safe(doc.view.syntax) if doc.view.syntax else "")


def _time(seconds):
    try:
        return i18n.fmt_datetime(datetime.fromtimestamp(seconds))
    except (OSError, ValueError, OverflowError):
        return "unavailable"


def _file_rows(path):
    """The rows the system gives for ``path``. Owner and group are numbers: a
    name can be a question to a directory service."""
    st, out = os.stat(path), []
    out += [("size", "Size", i18n.fmt_size_both(st.st_size)),
            ("modified", "Modified", _time(st.st_mtime)),
            ("accessed", "Accessed", _time(st.st_atime))]
    bits = getattr(st, "st_file_attributes", None)
    if bits is None:
        out += [("changed", "Status changed", _time(st.st_ctime)),
                ("rights", "Rights", "%04o  %s" % (stat.S_IMODE(st.st_mode),
                                                   stat.filemode(st.st_mode))),
                ("owner", "Owner", str(st.st_uid)), ("group", "Group", str(st.st_gid))]
    else:
        made = getattr(st, "st_birthtime", st.st_ctime)
        out += [("made", "Created", _time(made)),
                ("attributes", "Attributes",
                 ", ".join(name for bit, name in WINDOWS if bits & bit) or "-")]
    if os.path.islink(path):
        try:
            target = safe(os.readlink(path))
        except OSError:
            target = "?"
        out.append(("target", "Link target", target))
    if st.st_nlink > 1:
        out.append(("links", "Hard links", str(st.st_nlink)))
    return out


def _sum(worker, path, algo):
    """The checksum of the file ``path``, None after a cancel. On a worker."""
    # (none of them protects anything here: they tell whether two files are the same)
    made = hashlib.new(algo, usedforsecurity=False) if algo != "crc32" else None
    crc = done = told = 0
    with open(path, "rb") as stream:
        total = os.fstat(stream.fileno()).st_size
        while not worker.cancelled:
            data = stream.read(CHUNK)
            if not data:
                return "%08x" % crc if made is None else made.hexdigest()
            if made is None:
                crc = zlib.crc32(data, crc)
            else:
                made.update(data)
            done += len(data)
            part_of = min(100, done * 100 // total) if total else 0
            if part_of != told:
                told = part_of
                worker.progress(told)
    return None


def show(host, doc):
    """The box for ``doc``, in English as all of ConVU."""
    app, state = host.app, {"worker": None, "algo": None}
    rows = [("name", "Name", safe(doc.name)), ("place", "Full path", safe(host.place(doc))),
            ("type", "Type", _kind(doc))]
    a_file = False
    if not doc.virtual:
        try:
            found = _file_rows(doc.path)
            rows += found
            a_file = not any(row[0] == "target" for row in found)
        except FileNotFoundError:
            rows.append(("size", "Size", "not saved yet" if doc.identity is None else
                         "The file is gone"))
        except (OSError, ValueError) as e:
            rows.append(("size", "Size", safe(host.reason(e))))
    else:
        rows.append(("size", "Size", i18n.fmt_size_both(doc.source.size)))
    rows += [(name, _LABELS[name], value) for name, value in document_rows(doc)]
    names = dict(SUMS)

    def buttons():
        out = []
        if state["worker"] is not None:
            out.append((CANCEL, "Cancel"))
        elif a_file:
            out += [("sha256", "SHA-256"), ("other", "Other checksum\u2026")]
        return out + [(CLOSE, "Close")]

    def end():
        worker, state["worker"] = state["worker"], None
        if worker is not None:
            worker.cancel()

    def start(algo):
        state["algo"] = algo

        def mine(fn):
            def told(value, _app):
                if state["worker"] is worker:
                    fn(value)
            return told

        def done(said):
            state["worker"] = None
            box.set(algo, names[algo], said)

        def failed(e):
            state["worker"] = None
            box.set(algo, names[algo], safe(host.reason(e)))

        box.set(algo, names[algo], "0%")
        worker = state["worker"] = app.run_worker(
            _sum, doc.path, algo, on_done=mine(done), on_error=mine(failed),
            on_progress=mine(lambda part_of: box.set(algo, names[algo], "%d%%" % part_of)))

    def press(name):
        if name == CANCEL:
            end()
            box.drop(state["algo"])
        elif name == "other":
            at = app.popup_list(max(0, app.cols // 2 - 8), app.rows // 2, None, [label for _algo, label in SUMS[1:]])
            if at is not None:
                start(SUMS[1 + at][0])
        else:
            start(name)

    box = PropertiesBox(app, "Properties", rows, buttons, press,
                        "Ctrl+C copies all rows, a click one value")
    try:
        box.run()
    finally:
        end()
