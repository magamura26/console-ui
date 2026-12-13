"""
guide.py: a browser for this repository's own guide, ``docs/guide/en/``.

* **Contents.** A ``Tree`` read from the guide's ``SUMMARY.md``: a ``#``
  heading is a section, every ``- [title](page.md)`` line a page (nested
  lists nest). Moving the selection shows the page.
* **Page.** A ``MarkdownView``. A relative link is resolved against the
  folder of the page it is on, anchor included, and opened; an address
  outside the guide shows in a toast. Back and Forward walk the history.
* **Search.** The box above the page searches every page of the contents,
  in ``app.run_worker``, and lists each matching line in a
  ``HighlightListBox`` on the *Results* tab. Choosing a hit opens the page
  scrolled to that line with the word highlighted (``n`` / ``N`` in the page
  step through the other hits).
* **Open file...** shows any Markdown file through ``app.file_dialog``.

When ``docs/guide/en/`` is missing the page says so instead of failing.

State kept over a remount (``self.state``): ``path`` (the file shown),
``top`` (its scroll row), ``back`` / ``fwd`` (history), ``query``, ``hits``
(the last search's results) and ``tab``.
"""
import os
import re
from collections import namedtuple

from console_ui import i18n, markdown, markup
from console_ui.widgets import Button, TextInput
from console_ui.widgets_data import Tree
from console_ui.widgets_ext import HighlightListBox, MarkdownView, SearchInput
from console_ui.widgets_layout import Flex, Tabs

from .. import nav
from ..kit.page import DemoPage
from ..kit.widgets import Backdrop, Line, WheelGrid, focus
from ..registry import PageInfo

__all__ = ["GuidePage", "PAGE", "GUIDE", "Entry", "Hit", "read_summary", "leaves", "grep"]

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
#: The guide this page browses.
GUIDE = os.path.join(REPO, "docs", "guide", "en")
#: Most hits one search lists.
MAX_HITS = 400
#: Seconds of no typing before the search runs by itself.
DEBOUNCE = 0.35

_SECTION = re.compile(r"#{1,6}\s+(.*?)\s*#*\s*$")
_ITEM = re.compile(r"(\s*)[-*+]\s+\[([^\]]+)\]\(\s*<?([^)\s>]*)>?\s*\)")
_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*:")

Hit = namedtuple("Hit", "path title line text n")


class Entry:
    """A line of the contents: a section (``path`` None) or a page."""

    __slots__ = ("title", "path", "kids")

    def __init__(self, title, path=None):
        self.title, self.path, self.kids = title, path, []

    def __repr__(self):
        return "<Entry %s %s>" % (self.title, self.path)


def read_summary(root):
    """The contents of the guide at ``root`` from its ``SUMMARY.md``, as a
    list of ``Entry`` trees. None when there is no ``SUMMARY.md``. The
    file's own title (a first heading "Summary") is not a section."""
    try:
        with open(os.path.join(root, "SUMMARY.md"), encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except (OSError, UnicodeDecodeError):
        return None
    roots, section, stack, first = [], None, [], True
    for line in lines:
        m = _SECTION.match(line)
        if m:
            title = m.group(1).strip()
            if first and title.lower() == "summary":
                first = False
                continue
            first = False
            section = Entry(title)
            roots.append(section)
            stack = []
            continue
        m = _ITEM.match(line)
        if not m:
            continue
        first = False
        indent = len(m.group(1).expandtabs(4))
        target = m.group(3)
        path = None
        if target and not _SCHEME.match(target):
            path = os.path.normpath(os.path.join(root, target.partition("#")[0]))
        node = Entry(m.group(2).strip(), path)
        while stack and stack[-1][0] >= indent:
            stack.pop()
        parent = stack[-1][1] if stack else section
        (parent.kids if parent is not None else roots).append(node)
        stack.append((indent, node))
    return roots


def walk(entries):
    for e in entries:
        yield e
        for k in walk(e.kids):
            yield k


def leaves(entries):
    """Every page of the contents, in reading order."""
    return [e for e in walk(entries) if e.path]


def _clean(line):
    """A source line as it reads: list, quote and heading marks and the
    usual inline marks dropped."""
    s = re.sub(r"^\s*(?:#{1,6}\s+|>\s*|[-*+]\s+|\d+[.)]\s+|\|)", "", line)
    s = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", s)
    return re.sub(r"[`*]|\s+\|\s*$", "", s).replace(" | ", " · ").strip()


def grep(worker, pages, query, limit=MAX_HITS):
    """Every line of ``pages`` (``[(path, title)]``) holding ``query``
    (case ignored), as ``Hit`` tuples: ``n`` counts the hits before it on
    the same page. Runs in a worker; stops early when it is cancelled and
    then returns None."""
    q = query.lower()
    out = []
    for path, title in pages:
        if worker is not None and worker.cancelled:
            return None
        try:
            with open(path, encoding="utf-8") as fh:
                lines = fh.read().splitlines()
        except (OSError, UnicodeDecodeError):
            continue
        n = 0
        for no, line in enumerate(lines, 1):
            if q in line.lower():
                out.append(Hit(path, title, no, _clean(line), n))
                n += 1
                if len(out) >= limit:
                    return out
    return out


def inner_width(view):
    """Text columns of a ``MarkdownView``: its content width, less the
    scrollbar column when it has no side border (as ``TextView`` lays out)."""
    cw = view.frame_inset()[2]
    return max(1, cw if view.frame == "box" else cw - 1)


class HitList(HighlightListBox):
    """The results, grouped by page: a row with the page's title, then one
    row per matching line, cut so the word shows, the word marked. ``items``
    holds ``Entry`` (a page title row) and ``Hit`` objects."""

    kind = "hitlist"

    def __init__(self, on_select=None, on_activate=None):
        super().__init__(0, 0, [], w=30, h=6, on_select=on_select, on_activate=on_activate,
                         render=self._row)
        self.frame = "none"
        self.term = ""

    def set_hits(self, hits, term):
        """Show ``hits`` (``Hit`` tuples in page order) for ``term``."""
        items, last = [], None
        for hit in hits:
            if hit.path != last:
                items.append(Entry(hit.title, hit.path))
                last = hit.path
            items.append(hit)
        self.items = items
        self.sel = 1 if len(items) > 1 else 0
        self.top = 0
        self.term = term
        self.highlight = [term] if term else None

    def _row(self, item):
        on = 0 <= self.sel < len(self.items) and self.items[self.sel] is item
        if isinstance(item, Entry):
            return [(item.title, "selFg" if on else "accent")]
        role = "selFg" if on else "text"
        text = item.text
        room = max(8, self.w - 5)
        at = text.lower().find(self.term.lower()) if self.term else -1
        if at > room // 3:
            text = "…" + text[at - room // 3 + 1:]
        return [("  ", role), (text, role)]


# --------------------------------------------------------------------------- #
class GuidePage(DemoPage):
    """See the module text."""

    title = "@demo.guide.title"
    help = "@demo.guide.help"
    min_size = (60, 16)

    #: The guide's folder (a test may point it elsewhere).
    root = GUIDE

    app = view = tree = hits = tabs = search = status = back_btn = fwd_btn = None
    worker = None
    contents = None

    # ---- state --------------------------------------------------------------
    @property
    def history(self):
        st = self.state
        return st.setdefault("back", []), st.setdefault("fwd", [])

    def pages(self):
        """``[(path, title)]`` of every page in the contents."""
        return [(e.path, e.title) for e in leaves(self.contents or [])]

    def title_of(self, path):
        for e in leaves(self.contents or []):
            if e.path == path:
                return e.title
        try:
            with open(path, encoding="utf-8") as fh:
                for line in fh:
                    if line.startswith("# "):
                        return line[2:].strip()
        except (OSError, UnicodeDecodeError):
            pass
        return os.path.basename(path)

    # ---- building -----------------------------------------------------------
    def content(self, app):
        self.app = app
        t = i18n.t
        self.contents = read_summary(self.root)
        if not self.contents:
            return [Backdrop(), Flex(fill=True, pad=(1, 2), children=[
                Line(t("demo.guide.missing", folder=self.root), role="warning")])]
        self.view = MarkdownView(0, 0, 40, 10, on_link=self.follow)
        self.view.status_hint = t("demo.guide.hint.page")
        self.tree = Tree(0, 0, 24, 8, roots=self.contents, children=lambda e: e.kids,
                         label=lambda e: e.title, on_select=self._chosen,
                         on_activate=self._tree_entered, lazy=False)
        self.tree.status_hint = t("demo.guide.hint.tree")
        for root in self.contents:
            self.tree.expand_all(root)
        self.hits = HitList(on_select=self._hit_moved, on_activate=self._hit_entered)
        self.hits.status_hint = t("demo.guide.hint.hits")
        self.tabs = Tabs(0, 0, 30, 10, pages=[
            (t("demo.guide.contents"), [Flex(fill=True, children=[self.tree])]),
            (t("demo.guide.results"), [Flex(fill=True, children=[self.hits])])],
            sel=self.state.get("tab", 0), on_change=self._tab)
        self.back_btn = Button(0, 0, t("demo.guide.back"), style="flat", on_activate=self.back)
        self.fwd_btn = Button(0, 0, t("demo.guide.forward"), style="flat",
                              on_activate=self.forward)
        self.search = SearchInput(0, 0, w=30, value=self.state.get("query", ""),
                                  placeholder=t("demo.guide.search.hint"),
                                  on_change=self._typed, on_submit=self._submitted)
        self.search.label = t("demo.guide.search")
        self.status = Line(role="textMuted", align="right")
        opener = Button(0, 0, t("demo.guide.open"), style="flat", on_activate=self.open_file)
        toolbar = Flex(orientation="h", gap=1, children=[
            self.back_btn, self.fwd_btn, Line(""), self.search, self.status, opener],
            sizes=["auto", "auto", 1, "2fr", "1fr", "auto"])
        footer = Line(t("demo.guide.keys"), role="textMuted")
        root = WheelGrid(
            fill=True, pad=(0, 1), gap=(0, 1),
            columns=[28, "1fr"], rows=[1, "1fr", 1],
            children=[toolbar, self.tabs, self.view, footer],
            cells=[[0, 0, 1, 2], [1, 0], [1, 1], [2, 0, 1, 2]],
            variants=[(110, 30, {"columns": [34, "1fr"]}),
                      (130, 34, {"columns": [40, "1fr"]})])
        root.wheel_fallback = self.view
        root.x, root.y, root.w, root.h = app.page_rect()
        root.layout()
        self._fill_hits(self.state.get("hits") or [])
        path = self.state.get("path")
        if not path or not os.path.isfile(path):
            first = leaves(self.contents)
            path = first[0].path if first else None
        if path:
            self.show(path, top=self.state.get("top", 0))
        self._sync()
        return [Backdrop(), root]

    def enter(self, app):
        focus(app, self.view if self.view is not None else None)
        nav.push_capture(app, self._capture)

    def leave(self, app):
        nav.pop_capture(app, self._capture)
        self.cancel()
        if self.view is not None:
            self.state["top"] = self.view.top

    def cancel(self):
        """Stop a search that is still running (it then reports nothing)."""
        if self.worker is not None:
            self.worker.cancel()
            self.worker = None

    # ---- showing pages ------------------------------------------------------
    def show(self, path, anchor=None, top=0):
        """Show the Markdown file at ``path`` without touching the history.
        False (and a toast) when it cannot be read."""
        try:
            with open(path, encoding="utf-8") as fh:
                text = fh.read()
        except (OSError, UnicodeDecodeError) as e:
            if self.app is not None:
                self.app.toast(i18n.t("demo.guide.unreadable", name=os.path.basename(path),
                                      error=type(e).__name__), "danger")
            return False
        view = self.view
        view.set_text(text)
        view.title = self.title_of(path)
        self.state["path"] = path
        self._highlight()
        if anchor:
            view.scroll_to_heading(anchor)
        elif top:
            view.scroll_to(top)
        self.state["top"] = view.top
        self._tree_to(path)
        self._sync()
        return True

    def open(self, path, anchor=None, chain=None):
        """Show ``path`` and remember the page we leave for Back. Moves that
        come one after another from the same list (``chain``: "tree",
        "hits") count as one step."""
        back, fwd = self.history
        cur = self.state.get("path")
        if cur and not (chain and self.state.get("chain") == chain):
            back.append((cur, self.view.top))
            del fwd[:]
        self.state["chain"] = chain
        ok = self.show(path, anchor)
        if not ok and back and back[-1][0] == cur and not chain:
            back.pop()
        return ok

    def follow(self, url, app):
        """A link in the page: another page (relative to this one), a
        heading, or an outside address (a toast)."""
        t = i18n.t
        if _SCHEME.match(url):
            app.toast(t("demo.guide.external", url=url), "info", 4)
            return False
        path, _, anchor = url.partition("#")
        if not path:
            return bool(self.view.scroll_to_heading(anchor))
        here = os.path.dirname(self.state.get("path") or os.path.join(self.root, "x"))
        target = os.path.normpath(os.path.join(here, path.replace("/", os.sep)))
        if os.path.isfile(target) and target.lower().endswith((".md", ".markdown")):
            return self.open(target, anchor or None)
        try:
            name = os.path.relpath(target, self.root)
        except ValueError:                  # another drive
            name = target
        app.toast(t("demo.guide.notpage", name=name), "warning")
        return False

    def back(self, app=None):
        back, fwd = self.history
        if not back:
            return False
        fwd.append((self.state.get("path"), self.view.top))
        path, top = back.pop()
        self.state["chain"] = None
        return self.show(path, top=top)

    def forward(self, app=None):
        back, fwd = self.history
        if not fwd:
            return False
        back.append((self.state.get("path"), self.view.top))
        path, top = fwd.pop()
        self.state["chain"] = None
        return self.show(path, top=top)

    def open_file(self, app=None):
        """Pick any Markdown file with the file dialog and show it."""
        app = app or self.app
        start = os.path.dirname(self.state.get("path") or self.root)
        path = app.file_dialog(i18n.t("demo.guide.open.title"), start=start, mode="open",
                               filters=[(i18n.t("demo.guide.filter.md"), "*.md"),
                                        (i18n.t("demo.guide.filter.any"), "*.*")])
        if path:
            self.open(os.path.abspath(path))
            focus(app, self.view)
        return path

    # ---- search -------------------------------------------------------------
    def start_search(self, query=None):
        """Search every page for ``query`` (the box's text by default) in a
        worker. Returns the ``Worker``, or None for an empty query."""
        app = self.app
        q = (self.state.get("query", "") if query is None else query).strip()
        self.state["query"] = q
        self.state["typed"] = None
        self.cancel()
        if not q:
            self.state["hits"] = []
            self._fill_hits([])
            self._highlight()
            self._sync()
            return None
        self.status.set_text(markup.escape(i18n.t("demo.guide.searching")))
        self.worker = app.run_worker(grep, self.pages(), q, on_done=self._found,
                                     on_error=self._failed)
        return self.worker

    def _found(self, hits, app):
        self.worker = None
        self.state["hits"] = list(hits)
        self._fill_hits(hits)
        self._highlight()
        self.tabs.select(1, app)
        self._sync()

    def _failed(self, error, app):
        self.worker = None
        app.toast(i18n.t("demo.guide.failed", error=str(error)), "danger")
        self._sync()

    def _fill_hits(self, hits):
        self.hits.set_hits(hits, self.state.get("query", ""))
        title, ws = self.tabs.pages[1]
        label = i18n.t("demo.guide.results")
        if hits:
            label = i18n.t("demo.guide.results.n", n=len(hits))
        self.tabs.pages[1] = (label, ws)

    def show_hit(self, hit, chain=None):
        """Open the page of ``hit`` scrolled to its line, the word marked."""
        if self.state.get("path") != hit.path:
            if not self.open(hit.path, chain=chain):
                return False
        view = self.view
        pattern = view.highlight
        rows = markdown.render(view.text, inner_width(view)).rows
        found = [i for i, row in enumerate(rows)
                 if pattern is not None and pattern.search(markup.plain(row))]
        if found:
            view.scroll_to(max(0, found[min(hit.n, len(found) - 1)] - 2))
        self.state["top"] = view.top
        return True

    def _highlight(self):
        q = self.state.get("query", "")
        self.view.highlight = re.compile(re.escape(q), re.I) if q else None

    # ---- widgets' callbacks -------------------------------------------------
    def _chosen(self, entry, app):
        if entry.path and entry.path != self.state.get("path"):
            self.open(entry.path, chain="tree")

    def _tree_entered(self, entry, app):
        if entry.path:
            self._chosen(entry, app)
            focus(app, self.view)

    def _hit_moved(self, idx, app):
        if 0 <= idx < len(self.hits.items):
            item = self.hits.items[idx]
            if isinstance(item, Entry):
                if item.path != self.state.get("path"):
                    self.open(item.path, chain="hits")
            else:
                self.show_hit(item, chain="hits")

    def _hit_entered(self, idx, app):
        if 0 <= idx < len(self.hits.items):
            self._hit_moved(idx, app)
            focus(app, self.view)

    def next_hit(self, app, d=1):
        """Move the results' selection to the next (``d`` 1) or previous hit
        line, around the ends, and show it."""
        lst = self.hits
        lines = [i for i, it in enumerate(lst.items) if isinstance(it, Hit)]
        if not lines:
            return False
        later = [i for i in lines if (i > lst.sel if d > 0 else i < lst.sel)]
        if later:
            lst.sel = later[0] if d > 0 else later[-1]
        else:
            lst.sel = lines[0] if d > 0 else lines[-1]
        self.tabs.select(1, app)
        return self.show_hit(lst.items[lst.sel], chain="hits")

    def _tab(self, idx, app):
        self.state["tab"] = idx

    def _typed(self, value, app):
        self.state["query"] = value
        self.state["typed"] = app.clock()

    def _submitted(self, value, app):
        self.state["query"] = value
        self.start_search(value)

    def _tree_to(self, path):
        """Select the contents line of ``path`` (no callback)."""
        for i, (entry, _d, _m) in enumerate(self.tree.rows()):
            if entry.path == path:
                self.tree.sel = i
                return

    def _sync(self):
        back, fwd = self.history
        if self.back_btn is None:
            return
        had = self.app.focused() if self.app is not None else None
        self.back_btn.disabled = not back
        self.fwd_btn.disabled = not fwd
        t = i18n.t
        if self.worker is not None:
            self.status.set_text(markup.escape(t("demo.guide.searching")))
        elif self.state.get("query") and self.state.get("hits"):
            hits = self.state["hits"]
            pages = len({h.path for h in hits})
            self.status.set_text(markup.escape(t("demo.guide.found", n=len(hits), pages=pages)))
        elif self.state.get("query") and self.state.get("hits") == []:
            self.status.set_text("[warning]%s[-]" % markup.escape(t("demo.guide.nomatch")))
        else:
            self.status.set_text("")
        app = self.app
        if app is not None:
            if had is not None and app.focused() is not had:
                if getattr(had, "disabled", False) or not focus(app, had):
                    focus(app, self.view)
            app.invalidate()

    def _capture(self, app, key):
        f = app.focused()
        if key == "CTRL_F":
            focus(app, self.search)
            return None
        if key == "CTRL_O":
            self.open_file(app)
            return None
        if key == "ALT_b" or (key == "BACKSPACE" and not isinstance(f, TextInput)):
            self.back(app)
            return None
        if key == "ALT_n":
            self.forward(app)
            return None
        if key in ("F3", "SHIFT_F3"):
            self.next_hit(app, -1 if key == "SHIFT_F3" else 1)
            return None
        return key

    def tick(self, app, now):
        typed = self.state.get("typed")
        moved = False
        if typed is not None and now - typed >= DEBOUNCE:
            self.start_search()
            moved = True
        if self.view is not None:
            self.state["top"] = self.view.top
        return None if moved else False


PAGE = PageInfo("guide", order=60, title="@demo.guide.title", blurb="@demo.guide.blurb",
                factory=GuidePage,
                tags=("docs", "documentation", "help", "markdown", "search", "worker", "tree"))
