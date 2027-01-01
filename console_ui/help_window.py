"""
help_window.py — help pages in Markdown, in a window with links, Back, a
contents list and a search.

``help_window(app, book, names)`` opens the window over whatever is on the
screen; ``HelpBook`` finds and reads the pages. ``dialogs.help_popup`` stays
what it is: a box for a few lines.

The pages
---------
A folder with one folder for each language, and a table of contexts::

    help/en/index.md    the first page
    help/en/files.md
    help/de/index.md    a translation; a page it lacks is the English one
    help/context.json   {"find.form": "find.md#the-form", ...}

A link from page to page is ``files.md#the-heading``, with the anchor as
``console_ui.markdown.slug`` makes it. The window goes there itself and keeps
the way back. It opens nothing else: a link with a scheme (``https:``) is shown
as its address, and is no hyperlink for the terminal either.

``HelpBook("myapp")`` reads the folder ``help`` of the package ``myapp``
through the import system, so it works from a wheel or a zip too. Only names
that the folders list are read; what a link says is looked up in that list and
never becomes a path.

``HelpBook.check()`` finds links and contexts that lead nowhere, for a test.
"""
import json
import re

from . import i18n, markdown, markup
from .dialogs import _frame, _Win
from .screen import BOLD, display_width
from .themes import part as _tpart
from .widgets import ListBox, TextInput
from .widgets_ext import MarkdownView

__all__ = ["HelpBook", "HelpWindow", "Hit", "help_rect", "help_window"]

#: Columns a page is laid out for when it is searched: every paragraph is a row.
_WIDE = 10000
_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*:")
#: The smallest window, on a terminal that has the room.
MIN_SIZE = (40, 10)


def help_rect(cols, rows):
    """``(x, y, w, h)`` of the window at first: 60 % of the width and 70 % of
    the height of the terminal, in its middle; not under 40 by 10, and never
    larger than the terminal."""
    w = min(cols, max(MIN_SIZE[0], cols * 60 // 100))
    h = min(rows, max(MIN_SIZE[1], rows * 70 // 100))
    return (cols - w) // 2, (rows - h) // 2, w, h


# ---------------------------------------------------------------------------
# HelpBook
# ---------------------------------------------------------------------------
class Hit:
    """A place ``HelpBook.search`` found: the ``line`` of ``page`` under
    ``heading``, with the match number ``nth`` of that page."""

    __slots__ = ("page", "heading", "line", "nth")

    def __init__(self, page, heading, line, nth):
        self.page, self.heading, self.line, self.nth = page, heading, line, nth


def _pattern(word):
    """What finds ``word`` in any case; a blank in it is any blank."""
    return re.compile(r"\s+".join(re.escape(part) for part in word.split()), re.I)


def _entries(folder):
    """The names in ``folder``, none when it is not there."""
    try:
        return sorted(entry.name for entry in folder.iterdir()) if folder.is_dir() else []
    except OSError:
        return []


class HelpBook:
    """The help pages of a program.

    ``source``  the name of a package that has the folder ``folder``, or a
                ``pathlib.Path`` (or the like) of what holds that folder
    ``lang``    the language, a folder of that name (default: the one of
                ``i18n``)
    ``extra``   pages made at run time: name -> text, or a function that
                returns it. They count for every language.

    ``pages`` are the names there are: the first page, those it links to in
    that order, the others by name. A book without a page is False, whatever
    ``extra`` has."""

    FIRST = "index.md"
    CONTEXT = "context.json"

    def __init__(self, source, folder="help", lang=None, extra=None):
        self.source, self.folder = source, folder
        self.lang = (i18n.lang or i18n.DEFAULT) if lang is None else lang
        self.extra = dict(extra or {})
        if isinstance(source, str):
            from importlib.resources import files
            source = files(source)
        self._root = source.joinpath(folder)
        self._there = {}                # page -> the folder it is read from
        for code in (i18n.DEFAULT, self.lang):
            if code in self.languages():
                self._there.update((page, code) for page in self._own(code))
        self.pages = self._ordered(set(self._there) | set(self.extra))

    def __bool__(self):
        return bool(self._there)

    def languages(self):
        """The languages that have a folder."""
        return [name for name in _entries(self._root)
                if _entries(self._root.joinpath(name))]

    def _own(self, code):
        return [name for name in _entries(self._root.joinpath(code)) if name.endswith(".md")]

    def _ordered(self, names):
        first = self.FIRST if self.FIRST in names else min(self._there or names, default=None)
        if first is None:
            return []
        linked = [url.partition("#")[0] for url in self._laid(first, names).links]
        rest = [first] + [name for name in linked if name in names] + sorted(names)
        return list(dict.fromkeys(rest))

    def _laid(self, page, names=None, width=_WIDE):
        return markdown.render(self.read(page) or "", width)

    def _file(self, *names):
        try:
            return self._root.joinpath(*names).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None

    @property
    def first(self):
        """The first page, None in an empty book."""
        return self.pages[0] if self.pages else None

    def read(self, page):
        """The text of ``page``, or None when there is no such page. A page of
        ``extra`` goes before a file of that name."""
        made = self.extra.get(page)
        if made is not None:
            return made() if callable(made) else made
        code = self._there.get(page)
        return None if code is None else self._file(code, page)

    def title(self, page):
        """The first heading of ``page``, else its name."""
        for line in (self.read(page) or "").splitlines():
            if line.startswith("#"):
                found = markdown.render(line, _WIDE).headings
                if found:
                    return found[0][1]
        return page[:-3] if page.endswith(".md") else page

    def context(self):
        """The table of contexts: name -> ``"page.md#heading"``."""
        try:
            table = json.loads(self._file(self.CONTEXT) or "{}")
        except ValueError:
            return {}
        return {name: at for name, at in table.items()
                if isinstance(at, str)} if isinstance(table, dict) else {}

    def find(self, names):
        """``(page, anchor)`` for the first of ``names`` that the table of
        contexts has. The first page when it has none, or when the page of its
        line is missing."""
        table = self.context()
        for name in names:
            if name in table:
                page, _, anchor = table[name].partition("#")
                return (page, anchor) if page in self.pages else (self.first, "")
        return self.first, ""

    def search(self, word, most=500):
        """The lines of all pages that have ``word``, as ``Hit``; read anew at
        every call."""
        if not word.split():
            return []
        pattern, hits = _pattern(word), []
        for page in self.pages:
            doc, nth, heading, left = self._laid(page), 0, "", 0
            for i, row in enumerate(doc.rows):
                while left < len(doc.headings) and doc.headings[left][2] <= i:
                    heading, left = doc.headings[left][1], left + 1
                line = " ".join(markup.plain(row).split())
                found = sum(1 for _m in pattern.finditer(line))
                if found:
                    if len(hits) >= most:
                        return hits
                    hits.append(Hit(page, heading, line, nth))
                    nth += found
        return hits

    def check(self):
        """What leads nowhere, one line for each: a link to a page or to a
        heading that is not there, a translated page that English lacks, a
        context whose target is missing. Every language is looked at."""
        out = []
        english = self._own(i18n.DEFAULT) if i18n.DEFAULT in self.languages() else []
        for code in self.languages():
            book = HelpBook(self.source, self.folder, code, self.extra)
            anchors = {page: {markdown.slug(said) for _l, said, _r in book._laid(page).headings}
                       for page in book.pages}

            def wrong(target, page=None):
                name, hashed, anchor = target.partition("#")
                name = name or page
                if name not in anchors:
                    return "no page %s" % name
                return "no heading #%s in %s" % (anchor, name) \
                    if hashed and anchor not in anchors[name] else None

            for page in book._own(code) + (list(self.extra) if code == i18n.DEFAULT else []):
                if page in self.extra and page in book._there:
                    out.append("%s/%s: a page of that name is made at run time" % (code, page))
                elif page not in self.extra and page not in english:
                    out.append("%s/%s: English has no such page" % (code, page))
                for url in dict.fromkeys(book._laid(page).links):
                    said = None if _SCHEME.match(url) else wrong(url, page)
                    if said:
                        out.append("%s/%s: link %s: %s" % (code, page, url, said))
            for name, target in book.context().items():
                said = wrong(target)
                if said:
                    out.append("%s: context %s: %s: %s" % (code, name, target, said))
        return out


# ---------------------------------------------------------------------------
# the window
# ---------------------------------------------------------------------------
class _Page(MarkdownView):
    """The page. Every link goes to ``on_link``, one to a heading of the same
    page too (the way back starts there), and none is given to the terminal.
    Another width keeps the place.

    ``choose`` goes to a heading or to a match and draws it as selected: at
    the end of a page it cannot come to the top row."""

    chosen = None               # the number of a heading, or (pattern, number of the match)
    _put = None                 # the top row and the height that ``choose`` left

    def _rows(self):
        was, count, top = self._cache_key, len(self._wrapped or ()), self.top
        stands = self.stands()
        rows = super()._rows()
        self._links = None
        same = was and was[0] == self.text and count
        if stands and same and (was != self._cache_key or self._put[1] != self._vis()):
            self._go_to_chosen(rows)
        elif was != self._cache_key and same:
            self.top = top * len(rows) // count
        return rows

    def stands(self):
        """Is the text where ``choose`` put it? Not after a scroll by hand."""
        return self.chosen is not None and self._put is not None and self.top == self._put[0]

    def choose(self, ref):
        """Go to a heading (its number, text or anchor) or to a match
        ``(pattern, number)`` and mark it. False when it is not there."""
        rows = self._rows()
        if isinstance(ref, str):
            want = markdown.slug(ref.lstrip("#"))
            ref = next((n for n, (_l, said, _r) in enumerate(self.headings)
                        if markdown.slug(said) == want), None)
        self.chosen = ref
        if not self._spans(rows):
            self.chosen = None
            return False
        self._go_to_chosen(rows)
        return True

    def forget(self):
        self.chosen = self._put = None

    def _go_to_chosen(self, rows):
        """A heading to the top row, a match to the upper third, as far as the
        end of the page lets them."""
        spans, vis = self._spans(rows), self._vis()
        if spans:
            row = spans[0][0] - (0 if isinstance(self.chosen, int) else vis // 3)
            self.top = max(0, min(row, len(rows) - vis))
        self._put = (self.top, vis)

    def _spans(self, rows):
        """``[(row, first character, end), ...]`` of what is chosen."""
        if isinstance(self.chosen, int):
            return self._heading_spans(rows)
        if self.chosen is None:
            return []
        pattern, nth = self.chosen
        starts, said = [], ""
        for _src, row in rows:
            starts.append(len(said))
            said += row + " "
        match = None
        for k, match in enumerate(pattern.finditer(said)):
            if k == nth:
                break
        if match is None:
            return []
        out = []
        for i, start in enumerate(starts):
            a, b = max(match.start(), start), min(match.end(), start + len(rows[i][1]))
            if a < b:
                out.append((i, a - start, b - start))
        return out

    def _heading_spans(self, rows):
        if not 0 <= self.chosen < len(self.headings):
            return []
        _level, said, row = self.headings[self.chosen]
        out, words = [], said.split()
        for i in range(row, len(rows)):
            text = rows[i][1]
            here = text.split()
            if out and (not here or here != words[:len(here)]):
                break
            words = words[len(here):]
            out.append((i, len(text) - len(text.lstrip()), len(text.rstrip())))
            if not words:
                break
        return out

    def draw(self, scr, t, app, focused):
        super().draw(scr, t, app, focused)
        if self.chosen is None:
            return
        rows = self._rows()
        for row, a, b in self._spans(rows):
            if 0 <= row - self.top < self._vis():
                text = rows[row][1]
                scr.text(self.x + display_width(text[:a]), self.y + row - self.top, text[a:b],
                         "selFg", "selBg")

    def _follow(self, rid, app):
        if rid.isdigit() and int(rid) < len(self.links):
            self.on_link(self.links[int(rid)], app)

    def on_click(self, app, lx, ly, btn=0):
        if not self.scroll_click(lx, ly, len(self._rows()), self._vis()):
            super().on_click(app, lx, ly, btn)

    def on_drag(self, app, lx, ly):
        self.scroll_drag(lx, ly, len(self._rows()), self._vis())


class HelpWindow:
    """The help window of ``app`` over ``book``; ``run()`` shows it until the
    user closes it. ``go(page, anchor)`` shows a page.

    Keys: those of a ``MarkdownView``; Tab and Shift+Tab mark a link, Enter
    follows it; Backspace or Alt+Left goes back, Alt+Right forward; F2 the
    contents; F7, Ctrl+F or / the search; Escape closes. While a list is
    shown Tab goes between it and the text. The mouse moves the window by its
    title and sizes it by its lower right corner."""

    def __init__(self, app, book):
        self.app, self.book = app, book
        self.win = _Win(min_size=MIN_SIZE)
        self.view = _Page(0, 0, 10, 3, on_link=self.follow)
        self.view.frame = "none"
        self.list = ListBox(0, 0, [], w=10, h=3)
        self.list.frame = "none"
        self.field = TextInput(0, 0, w=10)
        self.side = None                # what the list has: "contents", "hits" or None
        self.focus = "text"             # or "list", "field"
        self.rows = []                  # what each row of the list leads to
        self.trail, self.at = [], -1    # [page, top row, rows it had] of the pages seen
        self.said = ""                  # a remark on the lower border, up to the next key
        self.word, self.hits = "", []
        self.over = False
        self._grab = None               # the widget that has the mouse button
        self._place(app.screen)

    @property
    def page(self):
        """The name of the page that is shown."""
        return self.trail[self.at][0] if self.trail else None

    # ---- the way ---------------------------------------------------------------
    def go(self, page, anchor=""):
        """Show ``page`` at the heading ``anchor`` (or at the one of that
        number, or at a match ``(pattern, number)``), which is marked. False
        when there is no such page. What stays at the place where the window is
        adds nothing to the way back."""
        if page not in self.book.pages:
            self.said = i18n.t("help.no_page", page=str(page))
            return False
        self._keep()
        was, later = (self.page, self.view.top), self.trail[self.at + 1:]
        self.trail[self.at + 1:] = [[page, 0, 0]]
        self.at += 1
        self._show(anchor)
        if self.at and was == (page, self.view.top):
            self.at -= 1
            self.trail[self.at + 1:] = later
        return True

    def _keep(self):
        """Remember the place on the page that is left."""
        if self.trail:
            self.trail[self.at][1:] = [self.view.top, len(self.view._rows())]

    def _show(self, anchor=""):
        page, top, count = self.trail[self.at]
        self.view.forget()
        self.view.set_text(self.book.read(page) or "")
        self.view.highlight = anchor[0] if isinstance(anchor, tuple) else None
        rows = len(self.view._rows())
        self.view.scroll_to(top * rows // count if count else 0)
        if anchor != "":
            self.view.choose(anchor)
        if self.side == "contents":
            self._contents()

    def step(self, by):
        """Back (-1) or forward (1) through the pages seen."""
        if 0 <= self.at + by < len(self.trail):
            self._keep()
            self.at += by
            self._show()

    def follow(self, url, _app=None):
        """A link of the page."""
        if _SCHEME.match(url):
            self.said = i18n.t("help.outside", url=url)
            return
        page, _, anchor = url.partition("#")
        self.go(page or self.page, anchor)

    # ---- the lists -------------------------------------------------------------
    def _contents(self):
        """The pages, and under the one that is shown its headings. The cursor
        is on the heading that was picked, and after a scroll by hand on the
        one the top row belongs to."""
        self.rows, items, here = [], [], 0
        for page in self.book.pages:
            title = self.book.title(page)
            self.rows.append((page, ""))
            items.append(title)
            if page != self.page:
                continue
            here = len(items) - 1
            self.view._rows()
            picked = self.view.chosen if self.view.stands() else None
            for n, (level, said, row) in enumerate(self.view.headings):
                if n == 0 and said == title:
                    continue
                if n == picked if isinstance(picked, int) else row <= self.view.top:
                    here = len(items)
                self.rows.append((page, n))
                items.append("  " * max(1, level - 1) + said)
        self.list.items, self.list.sel = items, here

    def show_contents(self):
        """F2: the contents list, with the keys; again: away with it."""
        if self.side == "contents" and self.focus == "list":
            self.hide_list()
            return
        self.side, self.focus = "contents", "list"
        self._contents()

    def hide_list(self):
        self.side, self.focus = None, "text"

    def ask(self):
        """F7: the field for a search."""
        self.focus = "field"
        self.field.value, self.field.caret = self.word, len(self.word)
        self.field.sel_anchor = 0 if self.word else None

    def look_for(self, word):
        """The list of the places that have ``word``."""
        self.word, self.focus = word, "text"
        self.hits = self.book.search(word)
        if not self.hits:
            if self.side == "hits":
                self.side = None
            if word.split():
                self.said = i18n.t("help.search.none", text=word)
            return
        self.side, self.focus, self.rows = "hits", "list", self.hits
        self.list.items = ["%s \u203a %s: %s" % (self.book.title(hit.page), hit.heading, hit.line)
                           for hit in self.hits]
        self.list.sel = self.list.top = 0

    def pick(self):
        """Go where the row under the cursor of the list leads."""
        if not 0 <= self.list.sel < len(self.rows):
            return
        to = self.rows[self.list.sel]
        self.focus = "text"
        if isinstance(to, Hit):
            self._place(self.app.screen)
            self.go(to.page, (_pattern(self.word), to.nth))
        else:
            self.go(*to)

    # ---- the box ---------------------------------------------------------------
    def geometry(self, scr):
        """``(x, y, w, h)`` of the window."""
        _x, _y, w, h = help_rect(scr.cols, scr.rows)
        return self.win.rect(scr, w, h)

    def _place(self, scr):
        x, y, w, h = self.geometry(scr)
        view, box, field = self.view, self.list, self.field
        top, rows, left = y + 1, max(1, h - 2), x + 2
        if self.focus == "field":
            rows = max(1, rows - 1)
            lead = display_width(i18n.t("help.search.label")) + 1
            field.x, field.y, field.w = left + lead, y + h - 2, max(4, w - 4 - lead)
        if self.side == "contents":
            wide = max(12, min(34, w * 2 // 5))
            box.x, box.y, box.w, box.h = x + 1, top, wide, rows
            left += wide + 1
        elif self.side == "hits":
            high = max(1, min(len(self.hits), rows // 3))
            box.x, box.y, box.w, box.h = x + 1, top, w - 2, high
            top, rows = top + high + 1, max(1, rows - high - 1)
        view.x, view.y = left, top
        view.w, view.h = max(2, x + w - 1 - left), rows
        return x, y, w, h

    def buttons(self, w):
        """``[(first column, end, key, label, on, function), ...]`` of the
        lower border, from the left corner of the window; the ones that find
        no room are left out."""
        every = [("back", "\u2190", "help.back", self.at > 0, lambda: self.step(-1)),
                 ("forward", "\u2192", "help.forward", self.at + 1 < len(self.trail),
                  lambda: self.step(1)),
                 ("contents", "F2", "help.contents", True, self.show_contents),
                 ("search", "F7", "help.search", True, self.ask),
                 ("close", "Esc", "help.close", True, self.close)]
        for gone in ("", "forward", "close", "back", "search"):
            every = [entry for entry in every if entry[0] != gone]
            out, at = [], 2
            for _name, key, label, on, fn in every:
                said = i18n.t(label)
                end = at + display_width(key) + display_width(said) + 3
                out.append((at, end, key, said, on, fn))
                at = end + 1
            if at <= w - 1:
                return out
        return []

    def draw(self, scr):
        x, y, w, h = self._place(scr)
        app, pal, view = self.app, self.app.palette, self.view
        bg = _tpart(pal, "dialog", "bg")
        title = "%s: %s" % (i18n.t("help.title"), self.book.title(self.page)) \
            if self.page else i18n.t("help.title")
        _frame(scr, x, y, w, h, title, pal=pal)
        scr.fill(x + 1, y + 1, w - 2, h - 2, " ", "text", "winBg2")
        view.draw(scr, pal, app, self.focus == "text")
        line = _tpart(pal, "dialog", "divider")
        if self.side is not None:
            box = self.list
            box.draw(scr, pal, app, self.focus == "list")
            if self.side == "contents":
                scr.fill(box.x + box.w, box.y, 1, box.h, "\u2502", line, "winBg2")
            else:
                scr.fill(x + 1, box.y + box.h, w - 2, 1, "\u2500", line, "winBg2")
        if self.focus == "field":
            scr.fill(x + 1, self.field.y, w - 2, 1, " ", "text", bg)
            scr.text(x + 2, self.field.y, i18n.t("help.search.label"),
                     _tpart(pal, "dialog", "label"), bg, clip=w - 4)
            self.field.draw(scr, pal, app, True)
        muted = _tpart(pal, "dialog", "muted")
        if self.said:
            scr.text(x + 2, y + h - 1, " %s " % self.said, _tpart(pal, "dialog", "fg"), bg, BOLD,
                     clip=w - 4, ellipsis=True)
            return
        for at, _end, key, said, on, _fn in self.buttons(w):
            scr.text(x + at, y + h - 1, " %s " % key,
                     _tpart(pal, "dialog", "accent") if on else muted, bg, BOLD if on else 0)
            scr.text(x + at + display_width(key) + 2, y + h - 1, said + " ",
                     _tpart(pal, "dialog", "fg") if on else muted, bg)

    # ---- keys and mouse --------------------------------------------------------
    def close(self):
        self.over = True

    def handle(self, ev):
        """One event of the modal loop."""
        self._place(self.app.screen)
        if isinstance(ev, tuple):
            self._mouse(ev)
        elif ev not in ("FOCUS_IN", "FOCUS_OUT"):
            self.said = ""
            self._key(ev)
        return None if self.over else self.app._CONTINUE

    def _key(self, key):
        if key in ("CTRL_C", "CTRL_Q", "F10"):
            self.close()
        elif key == "F2":
            self.show_contents()
        elif key in ("F7", "CTRL_F") or key == "/" and self.focus == "text":
            self.ask()
        elif self.focus == "field":
            if key == "ENTER":
                self.look_for(self.field.value)
            elif key == "ESCAPE":
                self.focus = "text"
            else:
                self.field.on_key(key, self.app)
        elif key == "ESCAPE":
            if self.focus == "list":
                self.hide_list()
            else:
                self.close()
        elif key in ("BACKSPACE", "ALT_LEFT"):
            self.step(-1)
        elif key == "ALT_RIGHT":
            self.step(1)
        elif key in ("TAB", "BACKTAB", "SHIFT_TAB"):
            if self.side is not None:
                self.focus = "text" if self.focus == "list" else "list"
            else:
                self.view._step_region(1 if key == "TAB" else -1)
        elif self.focus == "list":
            if key == "ENTER":
                self.pick()
            else:
                self.list.on_key(key, self.app)
        else:
            self.view.on_key(key, self.app)

    def _mouse(self, ev):
        kind = ev[0]
        if kind == "PASTE":
            if self.focus == "field":
                self.field.on_paste(ev[1], self.app)
            return
        if len(ev) < 3 or kind == "MOUSE_MOVE":
            return
        x, y, w, h = box = self.geometry(self.app.screen)
        mx, my = ev[1], ev[2]
        if self.win.handle(ev, box):
            return
        hit = next((part for part in [self.field] * (self.focus == "field")
                    + [self.list] * (self.side is not None) + [self.view]
                    if part.x <= mx < part.x + part.w
                    and part.y <= my < part.y + (1 if part is self.field else part.h)), None)
        if kind in ("MOUSE_WHEEL_UP", "MOUSE_WHEEL_DOWN"):
            if hit in (self.list, self.view):
                hit.on_wheel(-1 if kind == "MOUSE_WHEEL_UP" else 1, self.app)
        elif kind == "MOUSE_DOWN":
            self.said, self._grab = "", hit
            if my == y + h - 1:
                for at, end, _key, _said, on, fn in self.buttons(w):
                    if at <= mx - x < end and on:
                        fn()
                        break
            elif hit is self.list:
                self.focus = "list"
                on_bar = mx >= hit.x + hit.w - 1
                hit.on_click(self.app, mx - hit.x, my - hit.y)
                if not on_bar and hit.top + my - hit.y < len(self.rows):
                    self.pick()
            elif hit is self.field:
                hit.on_click(self.app, mx - hit.x, 0)
            elif hit is self.view:
                self.focus = "text"
                hit.on_click(self.app, mx - hit.x, my - hit.y)
        elif kind == "MOUSE_DRAG" and self._grab in (self.field, self.view):
            self._grab.on_drag(self.app, mx - self._grab.x, my - self._grab.y)
        elif kind == "MOUSE_UP":
            self._grab = None

    def run(self):
        """Show the window until it is closed. What is open already (a dialog
        whose help this is) stays drawn under it."""
        under = self.app.overlay

        def draw(scr):
            if under is not None:
                under(scr)
            self.draw(scr)

        self.app.modal(self.handle, draw)


def help_window(app, book, names=()):
    """Open the help window at the first of ``names`` that the table of
    contexts of ``book`` has, else at the first page, and wait until it is
    closed."""
    window = HelpWindow(app, book)
    page, anchor = book.find(names)
    if page is not None:
        window.go(page, anchor)
    window.run()
