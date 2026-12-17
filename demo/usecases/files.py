"""
files.py: a two-pane file commander over this repository, read-only.

Left, a ``Tree`` of folders and files (each folder read when it is first
shown, kept until F5). Right, a ``KeyValue`` strip (name, size, type,
modified time) over a preview picked from the file's first bytes and its
extension:

==============  ==========================================================
picture         PNG, JPEG, GIF (animated) or BMP: ``Image``
Markdown        ``.md`` / ``.markdown`` that reads as text: ``MarkdownView``
text            anything else without NUL bytes that reads as UTF-8:
                ``TextView`` with its line count
binary          everything else: ``HexView``
folder          its entries, folders first
==============  ==========================================================

Files up to ``SYNC_BYTES`` are read at once; a larger one is read in
``app.run_worker`` (a picture is decoded there too) and only the first
``CAP`` bytes are shown. A file that cannot be read shows why. The two panes
share a ``SplitPane``: drag the divider to resize them.

F3 shows the selected file in a ``FileViewer`` instead (the whole file,
read only as far as it is shown), with line numbers (``line_numbers``);
in it ``l`` turns them off and on and ``s`` shows spaces as dots
(``show_whitespace``). F3 again, or another selection, goes back
to the preview. F4 opens it in an ``EditorView`` the same way: the edits stay
in memory (the editor has no ``on_save``, so F2 saves nothing); Tab, Shift+Tab
and Backspace go to the editor while it has the focus.

Under the preview a ``PropertyGrid`` holds the preview's properties, one row
per editor kind: show as (``enum``: auto, plain, hex), wrap lines and hidden
files (``bool``), preview KB (``int``, how much of a file is read). A change
shows the selected entry again with the new setting. The grid sits after the
preview in the focus order, so Tab still goes from the tree to the preview.

The page never writes, renames or deletes anything.

With ``app.static`` the modified times are not shown, so the first frame is
the same on every machine. State kept over a remount (``self.state``):
``path`` (the entry shown), ``open`` (the folders expanded), ``hidden``
(dot files shown), ``show``, ``wrap`` and ``kb`` (the other properties),
``numbers`` and ``spaces`` (the viewer's two options).
"""
import fnmatch
import os
import time

from console_ui import BOLD, i18n, markup
from console_ui.imagefmt import ImageError, load
from console_ui.widgets import Widget
from console_ui.widgets_data import HexView, KeyValue, PropertyGrid, Tree
from console_ui.widgets_ext import MarkdownView, TextView
from console_ui.widgets_image import Image
from console_ui.widgets_layout import Flex, SplitPane
from console_ui.widgets_edit import EditorView
from console_ui.widgets_view import FileViewer

from .. import nav
from ..kit.page import DemoPage
from ..kit.widgets import Backdrop, Line, WheelGrid, focus
from ..registry import PageInfo

__all__ = ["FilesPage", "PAGE", "FileNode", "scan", "sniff", "read_entry", "human",
           "CAP", "SYNC_BYTES", "SHOW"]

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
#: Most bytes of a file the preview shows.
CAP = 256 * 1024
#: Files up to this size are read on the spot; larger ones in a worker.
SYNC_BYTES = 128 * 1024
#: Largest picture file the preview decodes.
PICTURE_BYTES = 12 * 1024 * 1024
#: Names left out unless hidden files are shown.
SKIP = ("__pycache__",)
#: How the preview may show a file (the "show as" property): picked from
#: its bytes, Markdown as its source text, or every file as a hex dump.
SHOW = ("auto", "plain", "hex")
#: The "preview KB" property: the most and the least it may be.
KB_MAX, KB_MIN = CAP // 1024, 1
#: The property rows, top to bottom (what ``on_change`` is mapped back to).
PROPS = ("show", "wrap", "hidden", "kb")
#: Height of the property grid: its rows and its box.
PROPS_H = len(PROPS) + 2

_MAGIC = ((b"\x89PNG\r\n\x1a\n", "PNG"), (b"\xff\xd8\xff", "JPEG"),
          (b"GIF87a", "GIF"), (b"GIF89a", "GIF"))


class FileNode:
    """One entry of the tree."""

    __slots__ = ("path", "name", "is_dir", "size")

    def __init__(self, path, name, is_dir, size=0):
        self.path, self.name, self.is_dir, self.size = path, name, is_dir, size

    def __repr__(self):
        return "<FileNode %s>" % self.path


def ignore_rules(root):
    """The patterns of ``root/.gitignore`` as ``(pattern, folders only,
    anchored)``; empty without the file. Enough of the format for a
    preview: no negation, no ``**``."""
    rules = []
    try:
        with open(os.path.join(root, ".gitignore"), encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except (OSError, UnicodeDecodeError):
        return rules
    for line in lines:
        line = line.strip()
        if not line or line.startswith(("#", "!")):
            continue
        folder = line.endswith("/")
        line = line.rstrip("/")
        anchored = "/" in line
        rules.append((line.lstrip("/"), folder, anchored))
    return rules


def ignored(rel, name, is_dir, rules):
    """Does one of ``rules`` match the entry ``rel`` (its path below the
    root, ``/`` separated) called ``name``?"""
    for pattern, folder, anchored in rules:
        if folder and not is_dir:
            continue
        if fnmatch.fnmatch(rel if anchored else name, pattern):
            return True
    return False


def scan(path, hidden=False, root=None, rules=()):
    """The entries of folder ``path`` as ``FileNode`` objects: folders
    first, then files, each by name without regard to case. Dot files,
    ``SKIP`` names and what ``rules`` (see ``ignore_rules``, paths taken
    below ``root``) ignore come only with ``hidden``. An unreadable folder
    is empty."""
    try:
        entries = list(os.scandir(path))
    except OSError:
        return []
    out = []
    for e in entries:
        try:
            is_dir = e.is_dir()
            size = 0 if is_dir else e.stat().st_size
        except OSError:
            is_dir, size = False, 0
        if not hidden:
            if e.name.startswith(".") or e.name in SKIP:
                continue
            if rules and root is not None:
                rel = os.path.relpath(e.path, root).replace(os.sep, "/")
                if ignored(rel, e.name, is_dir, rules):
                    continue
        out.append(FileNode(e.path, e.name, is_dir, size))
    out.sort(key=lambda n: (not n.is_dir, n.name.lower(), n.name))
    return out


def human(n):
    """A byte count for people: ``"812 bytes"``, ``"12.4 KB"``, ``"3.1 MB"``."""
    if n < 1024:
        return i18n.t("demo.files.bytes", n=n)
    for unit in ("KB", "MB", "GB", "TB"):
        n /= 1024.0
        if n < 1024 or unit == "TB":
            return "%.1f %s" % (n, unit)
    return str(n)


def sniff(head, name):
    """``(kind, label)`` of a file from its first bytes and its name: kind
    is ``picture``, ``markdown``, ``text``, ``binary`` or ``empty``; label
    names the format (``"PNG"``, ``"Markdown"``, ``"UTF-8 text"``)."""
    low = name.lower()
    for magic, label in _MAGIC:
        if head.startswith(magic):
            return "picture", label
    if head.startswith(b"BM") and low.endswith(".bmp"):
        return "picture", "BMP"
    if not head:
        return "empty", ""
    if b"\x00" in head[:8192]:
        return "binary", ""
    sample = head[:8192]
    try:
        sample.decode("utf-8")
    except UnicodeDecodeError as e:
        # a character cut at the end of the sample is still text
        if e.start < len(sample) - 3:
            return "binary", ""
    if low.endswith((".md", ".markdown")):
        return "markdown", "Markdown"
    return "text", "UTF-8"


def read_entry(worker, path, cap=CAP, show="auto"):
    """Read ``path`` for the preview (in a worker or on the spot). Returns
    a dict: ``kind``, ``label``, ``size``, ``mtime``, ``shown`` (bytes
    read), ``data`` (str for text, bytes for binary, a ``Bitmap`` or GIF
    bytes for a picture) and ``error`` (a message, or "").

    ``show`` (one of ``SHOW``) overrides what the bytes say: ``"hex"``
    reads any file that is not empty as binary, ``"plain"`` reads Markdown
    as text."""
    out = {"path": path, "kind": "error", "label": "", "size": 0, "mtime": None,
           "shown": 0, "data": None, "error": ""}
    try:
        st = os.stat(path)
        out["size"], out["mtime"] = st.st_size, st.st_mtime
        with open(path, "rb") as fh:
            head = fh.read(min(cap, 64 * 1024))
            kind, label = sniff(head, os.path.basename(path))
            if show == "hex" and kind != "empty":
                kind, label = "binary", ""
            elif show == "plain" and kind == "markdown":
                kind, label = "text", "UTF-8"
            out["kind"], out["label"] = kind, label
            if kind == "picture":
                if st.st_size > PICTURE_BYTES:
                    out["error"] = i18n.t("demo.files.toobig", size=human(st.st_size))
                    out["kind"] = "error"
                    return out
                data = head + fh.read()
            else:
                data = head + fh.read(max(0, cap - len(head)))
    except OSError as e:
        out["kind"] = "error"
        out["error"] = "%s: %s" % (type(e).__name__, e.strerror or e)
        return out
    if worker is not None and worker.cancelled:
        return None
    out["shown"] = len(data)
    if out["kind"] == "picture":
        if label == "GIF" and len(data) <= 2 * 1024 * 1024:
            out["data"] = data              # the Image widget plays it
        else:
            try:
                out["data"] = load(data)
            except ImageError as e:
                out["kind"], out["error"] = "error", str(e)
    elif out["kind"] in ("text", "markdown"):
        out["data"] = data.decode("utf-8", "replace").replace("\r\n", "\n")
    else:
        out["data"] = data
    return out


def _caption(text, role="title"):
    """An ``after_draw`` hook writing `` text `` on a widget's top border."""
    def hook(w, scr, app, focused):
        if w.w >= 8 and w.frame == "box":
            scr.text(w.x + 2, w.y, " %s " % text, "accent" if focused else role, "winBg2",
                     BOLD, clip=w.w - 4, ellipsis=True)
    return hook


class FileTree(Tree):
    """The left pane: a boxed ``Tree`` with a title on its border."""

    kind = "filetree"
    caption = ""

    def __init__(self, **kw):
        super().__init__(0, 0, 30, 10, **kw)
        self.frame = "box"

    def draw(self, scr, t, app, focused):
        super().draw(scr, t, app, focused)
        if self.caption and self.w >= 8:
            scr.text(self.x + 2, self.y, " %s " % self.caption,
                     "accent" if focused else "title", "winBg2", BOLD,
                     clip=self.w - 4, ellipsis=True)


class Message(Widget):
    """A boxed note in place of a preview: a title, then centred lines."""

    kind = "message"
    stretch = "both"
    min_wh = (3, 3)

    def __init__(self, title, lines, role="textMuted"):
        super().__init__(0, 0, 20, 5, focusable=False)
        self.title, self.lines, self.role = title, list(lines), role

    def draw(self, scr, t, app, focused):
        self.draw_frame(scr, self.title, "border", "winBg2")
        dx, dy, cw, ch = self.frame_inset()
        top = self.y + dy + max(0, (ch - len(self.lines)) // 2)
        for i, line in enumerate(self.lines[:ch]):
            scr.text_center(self.x + dx, top + i, cw, line, self.role if i else "text",
                            "winBg2", BOLD if i == 0 and len(self.lines) > 1 else 0,
                            clip=cw, ellipsis=True)


# --------------------------------------------------------------------------- #
class FilesPage(DemoPage):
    """See the module text."""

    title = "@demo.files.title"
    help = "@demo.files.help"
    min_size = (64, 16)

    #: The folder the commander starts in (a test may point it elsewhere).
    root = REPO
    #: What is selected first when nothing was: a name in ``root``.
    first = "README.md"

    app = tree = preview = info_l = info_r = right = split = path_line = status = None
    props = worker = None

    # ---- the preview's properties ---------------------------------------------
    def mode(self):
        """The "show as" property: one of ``SHOW``."""
        mode = self.state.get("show", "auto")
        return mode if mode in SHOW else "auto"

    def kb(self):
        """The "preview KB" property: how much of a file is read."""
        return self.state.get("kb", KB_MAX)

    def prop_items(self):
        """The ``PropertyGrid`` rows from the page state, in ``PROPS`` order."""
        t = i18n.t
        shows = [t("demo.files.show." + s) for s in SHOW]
        return [(t("demo.files.prop.show"), shows[SHOW.index(self.mode())],
                 "enum:" + "|".join(shows)),
                (t("demo.files.prop.wrap"), bool(self.state.get("wrap", False)), "bool"),
                (t("demo.files.prop.hidden"), bool(self.state.get("hidden", False)), "bool"),
                (t("demo.files.prop.kb"), self.kb(), "int")]

    def sync_props(self):
        """Put the page state back into the grid (not while a row is edited)."""
        if self.props is not None and not self.props.editing:
            self.props.items = self.prop_items()
            self.props.invalidate()

    def _prop_changed(self, key, value, app):
        names = [k for k, _v, _s in self.props.items]
        name = PROPS[names.index(key)] if key in names else None
        if name == "show":
            shows = [i18n.t("demo.files.show." + s) for s in SHOW]
            self.state["show"] = SHOW[shows.index(value)] if value in shows else "auto"
        elif name == "wrap":
            self.state["wrap"] = bool(value)
        elif name == "hidden":
            self.toggle_hidden(app)
            return
        elif name == "kb":
            self.state["kb"] = max(KB_MIN, min(KB_MAX, int(value)))
            self.sync_props()
        else:
            return
        self.select(self.state.get("path") or os.path.join(self.root, self.first))

    # ---- folders ------------------------------------------------------------
    def kids(self, node):
        """The entries of a folder node, read once until ``refresh``."""
        if not node.is_dir:
            return ()
        cache = self.state.setdefault("cache", {})
        hidden = self.state.get("hidden", False)
        key = (node.path, hidden)
        if key not in cache:
            if "rules" not in self.state:
                self.state["rules"] = ignore_rules(self.root)
            cache[key] = scan(node.path, hidden, self.root, self.state["rules"])
        return cache[key]

    def roots(self):
        return self.kids(FileNode(self.root, "", True))

    def expanded(self):
        """Paths of the folders open in the tree."""
        tree = self.tree
        return [n.path for n, _d, _m in tree.rows() if n.is_dir and tree.is_expanded(n)]

    def reopen(self, paths):
        """Open the folders in ``paths`` again (after a refresh or remount)."""
        want = set(paths)
        changed = True
        while changed and want:
            changed = False
            for n, _d, _m in list(self.tree.rows()):
                if n.is_dir and n.path in want and not self.tree.is_expanded(n):
                    self.tree.expand(n)
                    want.discard(n.path)
                    changed = True

    def rel(self, path):
        """``path`` relative to ``root``, with ``/`` separators."""
        try:
            rel = os.path.relpath(path, self.root)
        except ValueError:
            return path
        return "" if rel == "." else rel.replace(os.sep, "/")

    # ---- building -----------------------------------------------------------
    def content(self, app):
        self.app = app
        t = i18n.t
        self.tree = FileTree(roots=self.roots(), children=self.kids,
                             label=lambda n: n.name + ("/" if n.is_dir else ""),
                             on_select=self._selected, on_activate=self._activated,
                             lazy=False)
        self.tree.caption = t("demo.files.tree")
        self.tree.status_hint = t("demo.files.hint.tree")
        self.info_l = KeyValue(0, 0, 20, [("", "")] * 2)
        self.info_r = KeyValue(0, 0, 20, [("", "")] * 2)
        strip = Flex(orientation="h", gap=2, children=[self.info_l, self.info_r],
                     sizes=["1fr", "1fr"])
        self.preview = Message("", [""])
        self.props = PropertyGrid(0, 0, 30, PROPS_H, items=self.prop_items(),
                                  on_change=self._prop_changed)
        self.props.frame = "box"
        self.props.after_draw = _caption(t("demo.files.props"))
        self.props.tooltip = t("demo.files.tip.props")
        self.right = Flex(orientation="v", gap=0, pad=(0, 0, 0, 1),
                          children=[strip, self.preview, self.props],
                          sizes=[2, "1fr", PROPS_H])
        self.split = SplitPane(0, 0, 80, 20, orientation="h",
                               ratio=self.state.get("ratio", 0.32),
                               first=Flex(children=[self.tree]), second=self.right,
                               min_size=(20, 30))
        self.path_line = Line(role="text")
        self.status = Line(role="textMuted", align="right")
        top = Flex(orientation="h", gap=2, children=[self.path_line, self.status],
                   sizes=["1fr", 30])
        footer = Line(t("demo.files.keys"), role="textMuted")
        root = WheelGrid(fill=True, pad=(0, 1), rows=[1, "1fr", 1], columns=["1fr"],
                         children=[top, self.split, footer])
        # the wheel goes to the focused pane, else to the preview of the moment
        root.wheel_fallback = lambda: self.preview
        root.x, root.y, root.w, root.h = app.page_rect()
        root.layout()
        self.reopen(self.state.get("open", ()))
        self.select(self.state.get("path") or os.path.join(self.root, self.first))
        return [Backdrop(), root]

    def enter(self, app):
        focus(app, self.tree)
        nav.push_capture(app, self._capture)

    def leave(self, app):
        nav.pop_capture(app, self._capture)
        self.cancel()
        if isinstance(self.preview, (FileViewer, EditorView)):
            self.preview.close()
        if self.tree is not None:
            self.state["open"] = self.expanded()
        if self.split is not None:
            self.state["ratio"] = self.split.ratio

    def cancel(self):
        if self.worker is not None:
            self.worker.cancel()
            self.worker = None

    # ---- selection ----------------------------------------------------------
    def select(self, path):
        """Select ``path`` in the tree, opening the folders above it, and
        preview it. Falls back to the first entry."""
        rel = self.rel(path)
        parts = []
        if rel and not os.path.isabs(rel):
            parts = [p for p in rel.split("/") if p and p != ".."]
        here = self.root
        for p in parts[:-1]:
            here = os.path.join(here, p)
            for n, _d, _m in self.tree.rows():
                if n.path == here and n.is_dir and not self.tree.is_expanded(n):
                    self.tree.expand(n)
        rows = self.tree.rows()
        for i, (n, _d, _m) in enumerate(rows):
            if os.path.normcase(n.path) == os.path.normcase(os.path.join(self.root, *parts)) \
                    and parts:
                self.tree.sel = i
                self.show(n)
                return True
        if rows:
            self.tree.sel = 0
            self.show(rows[0][0])
        else:
            self.show(FileNode(self.root, os.path.basename(self.root) or self.root, True))
        return False

    def show(self, node):
        """Preview ``node``: at once for a folder or a small file, else
        through a worker."""
        self.cancel()
        self.state["path"] = node.path
        t = i18n.t
        crumbs = [t("demo.files.root")] + [p for p in self.rel(node.path).split("/") if p]
        self.path_line.set_text("[accent]%s[-]" % markup.escape("  ›  ".join(crumbs)))
        if node.is_dir:
            self.status.set_text("")
            self._show_folder(node)
            return
        try:
            size = os.path.getsize(node.path)
        except OSError:
            size = 0
        cap = self.kb() * 1024
        if size <= SYNC_BYTES:
            self.apply(read_entry(None, node.path, cap, self.mode()), self.app)
            return
        self.status.set_text(markup.escape(t("demo.files.loading")))
        self._set_preview(Message(node.name, [t("demo.files.loading")]))
        self._info(node.name, size, t("demo.files.reading"), None)
        self.worker = self.app.run_worker(read_entry, node.path, cap, self.mode(),
                                          on_done=self.apply, on_error=self._failed)

    def apply(self, result, app):
        """Put what ``read_entry`` found in the preview."""
        self.worker = None
        if result is None or result["path"] != self.state.get("path"):
            return
        t = i18n.t
        name = os.path.basename(result["path"])
        kind, data = result["kind"], result["data"]
        size, shown = result["size"], result["shown"]
        cut = shown < size and kind in ("text", "markdown", "binary")
        self.status.set_text(markup.escape(t("demo.files.capped", shown=human(shown),
                                             size=human(size))) if cut else "")
        if kind == "error":
            self._set_preview(Message(name, [t("demo.files.unreadable"), result["error"]],
                                      role="danger"))
            self._info(name, size, t("demo.files.kind.error"), result["mtime"])
            return
        if kind == "picture":
            pic = Image(0, 0, 20, 6, source=data, frame="box", title=name, bg="winBg2")
            bm = pic.bitmap
            if bm is None:
                self._set_preview(Message(name, [t("demo.files.unreadable"), pic.error],
                                          role="danger"))
                self._info(name, size, t("demo.files.kind.error"), result["mtime"])
                return
            w, h = bm.w, bm.h
            frames = len(pic.frames)
            what = t("demo.files.kind.picture", fmt=result["label"], w=w, h=h)
            if frames > 1:
                what += " · " + t("demo.files.frames", n=frames)
            self._set_preview(pic)
        elif kind == "markdown":
            view = MarkdownView(0, 0, 20, 6, text=data, title=name)
            view.on_link = lambda url, app: app.toast(t("demo.files.link", url=url), "info")
            n = data.count("\n") + (0 if data.endswith("\n") else 1)
            what = t("demo.files.kind.markdown", n=n)
            self._set_preview(view)
        elif kind == "text":
            lines = data.split("\n")
            if lines and lines[-1] == "":
                lines.pop()
            what = t("demo.files.kind.text", n=len(lines))
            view = TextView(0, 0, 20, 6, lines=lines, title=name,
                            wrap=bool(self.state.get("wrap", False)))
            view.after_draw = _caption("%s · %s" % (name, t("demo.files.lines", n=len(lines))))
            self._set_preview(view)
        elif kind == "empty":
            what = t("demo.files.kind.empty")
            self._set_preview(Message(name, [t("demo.files.kind.empty")]))
        else:
            what = t("demo.files.kind.binary")
            hexv = HexView(0, 0, 20, 6, data=data)
            hexv.frame = "box"
            hexv.after_draw = _caption(name)
            self._set_preview(hexv)
        self._info(name, size, what, result["mtime"])

    def _failed(self, error, app):
        self.worker = None
        self._set_preview(Message("", [i18n.t("demo.files.unreadable"), str(error)],
                                  role="danger"))

    def _show_folder(self, node):
        t = i18n.t
        kids = self.kids(node)
        dirs = [k for k in kids if k.is_dir]
        files = [k for k in kids if not k.is_dir]
        total = sum(k.size for k in files)
        lines = []
        for k in kids:
            if k.is_dir:
                lines.append("[accent]%s/[-]" % markup.escape(k.name))
            else:
                lines.append("%s  [textMuted]%s[-]" % (markup.escape(k.name), human(k.size)))
        if not lines:
            lines = ["[textMuted]%s[-]" % markup.escape(t("demo.files.empty"))]
        name = node.name or t("demo.files.root")
        view = TextView(0, 0, 20, 6, lines=lines, title=name + "/", markup="tags")
        self._set_preview(view)
        try:
            mtime = os.stat(node.path).st_mtime
        except OSError:
            mtime = None
        self._info(name + "/", total,
                   t("demo.files.kind.folder", dirs=len(dirs), files=len(files)), mtime)

    def _info(self, name, size, what, mtime):
        t = i18n.t
        if mtime is None or self.app.static:
            when = "—"
        else:
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(mtime))
        size_text = human(size)
        if size >= 1024:
            size_text += "  (%s)" % t("demo.files.bytes", n="{:,}".format(size))
        self.info_l.pairs = [(t("demo.files.name"), name), (t("demo.files.size"), size_text)]
        self.info_r.pairs = [(t("demo.files.type"), what), (t("demo.files.modified"), when)]
        self.info_l.invalidate()
        self.info_r.invalidate()

    def _set_preview(self, widget):
        """Swap the preview widget, keeping the focus where it was."""
        app = self.app
        old = self.preview
        if isinstance(old, (FileViewer, EditorView)) and old is not widget:
            old.close()
        had = app.focused() if app is not None else None
        widget.status_hint = i18n.t("demo.files.hint.preview")
        # the preview stays between the strip and the properties
        self.right.remove(old)
        self.right.remove(self.props)
        self.right.add(widget, "1fr")
        self.right.add(self.props, PROPS_H)
        self.preview = widget
        self.right.layout()
        if app is not None:
            if had is old:
                if not focus(app, widget):
                    focus(app, self.tree)
            elif had is not None and app.focused() is not had:
                focus(app, had)
            app.invalidate()

    # ---- actions ------------------------------------------------------------
    def _selected(self, node, app):
        self.show(node)

    def _activated(self, node, app):
        if node.is_dir:
            if self.tree.is_expanded(node):
                self.tree.collapse(node)
            else:
                self.tree.expand(node)
        elif not focus(app, self.preview):
            self.show(node)

    def up(self, app=None):
        """Go to the folder above the selection, closing it."""
        tree = self.tree
        rows = tree.rows()
        if not rows:
            return False
        node, depth, _m = rows[tree.sel]
        if node.is_dir and tree.is_expanded(node):
            tree.collapse(node)
            return True
        for i in range(tree.sel - 1, -1, -1):
            if rows[i][1] < depth:
                parent = rows[i][0]
                tree.collapse(parent)
                tree.sel = i
                self.show(parent)
                if app is not None:
                    focus(app, tree)
                return True
        return False

    def refresh(self, app=None):
        """Read every folder again, keeping the open ones and the selection."""
        keep = self.expanded()
        path = self.state.get("path")
        self.state["cache"] = {}
        self.state.pop("rules", None)
        self.tree.roots = self.roots()
        self.tree.sel = self.tree.top = 0
        self.tree.invalidate()
        self.reopen(keep)
        if path and os.path.exists(path):
            self.select(path)
        else:
            self.select(os.path.join(self.root, self.first))
        if app is not None:
            app.toast(i18n.t("demo.files.refreshed"), "info", 2)
        return True

    def toggle_hidden(self, app=None):
        self.state["hidden"] = not self.state.get("hidden", False)
        self.sync_props()
        return self.refresh(None)

    def view_file(self, app=None):
        """F3: the selected file in a ``FileViewer``; F3 again: back to the
        preview. False for a folder or nothing selected."""
        path = self.state.get("path")
        if isinstance(self.preview, FileViewer):
            self.select(path or os.path.join(self.root, self.first))
            if app is not None:
                focus(app, self.tree)
            return True
        if not path or os.path.isdir(path):
            return False
        self.cancel()
        viewer = FileViewer(0, 0, 20, 6, path=path, wrap=bool(self.state.get("wrap", False)),
                            hex=self.mode() == "hex")
        viewer.line_numbers = bool(self.state.get("numbers", True))
        viewer.show_whitespace = bool(self.state.get("spaces", False))
        self._set_preview(viewer)
        if app is not None:
            focus(app, viewer)
        return True

    def viewer_option(self, key):
        """In the ``FileViewer``: ``l`` line numbers on or off, ``s`` spaces
        shown as dots or not. Kept in the page state for the next F3. False
        when no viewer is shown or the key is neither."""
        name = {"l": ("numbers", "line_numbers", True),
                "s": ("spaces", "show_whitespace", False)}.get(key)
        viewer = self.preview
        if name is None or not isinstance(viewer, FileViewer):
            return False
        state, attr, default = name
        value = not bool(self.state.get(state, default))
        self.state[state] = value
        setattr(viewer, attr, value)
        return True

    def edit_file(self, app=None):
        """F4: the selected file in an ``EditorView`` (nothing is saved);
        F4 again: back to the preview. False for a folder or nothing
        selected."""
        path = self.state.get("path")
        if isinstance(self.preview, EditorView):
            self.select(path or os.path.join(self.root, self.first))
            if app is not None:
                focus(app, self.tree)
            return True
        if not path or os.path.isdir(path):
            return False
        self.cancel()
        editor = EditorView(0, 0, 20, 6, path=path)
        self._set_preview(editor)
        if app is not None:
            focus(app, editor)
        return True

    def other_pane(self, app):
        f = app.focused()
        if f is self.tree:
            return focus(app, self.preview)
        return focus(app, self.tree)

    def _capture(self, app, key):
        if key == "F5":
            self.refresh(app)
            return None
        if key == "F6":
            self.other_pane(app)
            return None
        if key == "F3":
            self.view_file(app)
            return None
        if key == "F4":
            self.edit_file(app)
            return None
        if (key in ("l", "s") and isinstance(self.preview, FileViewer)
                and app.focused() is self.preview and self.viewer_option(key)):
            app.invalidate()
            return None
        editor =self.preview if isinstance(self.preview, EditorView) else None
        if editor is not None and app.focused() is editor:
            if key in ("TAB", "BACKTAB"):
                return editor.capture(app, key)
            if key == "BACKSPACE":
                return key                       # it edits the text
        if key == "BACKSPACE":
            if app.focused() is self.props and self.props.editing:
                return key                       # it edits the property's value
            self.up(app)
            return None
        if key == "." and app.focused() is self.tree:
            self.toggle_hidden(app)
            return None
        return key


PAGE = PageInfo("files", order=70, title="@demo.files.title", blurb="@demo.files.blurb",
                factory=FilesPage,
                tags=("file", "commander", "tree", "preview", "hex", "image", "splitpane"))
