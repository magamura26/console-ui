"""Hotlist, bookmarks and the user menu of the file manager (F7.6).

    Ctrl+D          the folder hotlist: Enter goes there (in the active
                    panel), Ins adds the folder of the active panel, Del
                    removes, F4 edits name and path, b + digit makes the
                    entry (or, in an empty list, the current folder) bookmark
                    0 to 9, a digit goes to that bookmark
    Ctrl+6 .. 9, 0  go to bookmark 6 .. 9, 0 (the keys Ctrl+1 to Ctrl+5 are the
                    view modes; the menu and the palette have "Bookmark..."
                    for every digit through the hotlist)
    F2              the user menu from ``usermenu.json``: the command line of
                    the entry, its placeholders quoted, is typed into the
                    pane's companion shell and not run

The files and their rules (``hotlist.json``, ``usermenu.json``, owner and
permissions, the placeholders) are in ``conmux.usermenu``.
"""
import posixpath

from console_ui import widgets_files as WF

from conmux import client_forms as CF
from conmux import client_jobs as CJ
from conmux import fm_model as M
from conmux import usermenu as U

__all__ = ["hotlist_menu", "hotlist_add", "bookmark_go", "bookmark_set", "user_menu"]


def _load(app):
    try:
        return U.load_hotlist()
    except U.UserMenuError as e:
        app.toast("hotlist: %s" % CF.vis(str(e)), "danger", 5)
        return None


def _save(app, hot):
    try:
        U.save_hotlist(hot)
        return True
    except OSError as e:
        app.toast("hotlist: cannot save: %s" % CF.vis(e.strerror or str(e)), "danger", 5)
        return False


def _here(ctl):
    lst = ctl.target()
    st = ctl.state(lst)
    return lst, (M.b2s(st.path) if st.path is not None else None)


def _go(ctl, path):
    lst = ctl.target()
    ctl.open_dir(lst, M.s2b(path))
    ctl.touch()


def hotlist_add(ctl, name=None):
    app = ctl.app
    _lst, here = _here(ctl)
    if here is None:
        return
    hot = _load(app)
    if hot is None:
        return
    if any(e["path"] == here for e in hot["entries"]):
        app.toast("%s is in the hotlist already" % CF.vis(here), "info", 2)
        return
    hot["entries"].append({"name": name or posixpath.basename(here.rstrip("/")) or "/",
                           "path": here})
    if _save(app, hot):
        app.toast("added to the hotlist: %s" % CF.vis(here), "info", 2)


def bookmark_go(ctl, n):
    app = ctl.app
    hot = _load(app)
    if hot is None:
        return
    path = hot["bookmarks"].get(str(n))
    if path is None:
        app.toast("bookmark %s is not set (Commands > Set a bookmark)" % n, "warning", 3)
        return
    _go(ctl, path)


def bookmark_set(ctl):
    app = ctl.app
    _lst, here = _here(ctl)
    if here is None:
        return
    hot = _load(app)
    if hot is None:
        return
    labels = ["%s  %s" % (d, CF.vis(hot["bookmarks"].get(d, "(not set)"))) for d in "0123456789"]
    i = app.choose("Set a bookmark to %s" % CF.vis(here), labels, sel=6)
    if i is None:
        return
    hot["bookmarks"]["0123456789"[i]] = here
    if _save(app, hot):
        app.toast("bookmark %s: %s" % ("0123456789"[i], CF.vis(here)), "info", 2)


def _panel_class():
    from conmux.client_overlays import Panel

    class HotlistPanel(Panel):
        full = False

        def __init__(self, ctl, hot):
            Panel.__init__(self, ctl.app, "folder hotlist",
                           "Enter: go  Ins: add this folder  Del: remove  F4: edit  "
                           "b+digit: bookmark  digit: go to bookmark  Esc: close")
            self.ctl = ctl
            self.hot = hot
            self.sel = 0
            self.go = None
            self.pending_b = False
            self.rebuild()

        def items(self):
            out = []
            for d in "0123456789":
                p = self.hot["bookmarks"].get(d)
                if p is not None:
                    out.append(("bookmark", d, p))
            for i, e in enumerate(self.hot["entries"]):
                out.append(("entry", i, e["path"], e["name"]))
            return out

        def rebuild(self):
            self.rows = self.items()
            lines = []
            for r in self.rows:
                if r[0] == "bookmark":
                    lines.append("[%s]  %s" % (r[1], CF.vis(r[2])))
                else:
                    lines.append("%-20s %s" % (CF.vis(r[3])[:20], CF.vis(r[2])))
            self.lines = lines or ["(empty: Ins adds the folder of the active panel)"]
            self.sel = max(0, min(self.sel, len(self.rows) - 1))

        def scroll_keys(self):
            return False

        def draw_line(self, scr, x, y, w, i, line):
            on = i == self.sel and self.rows
            fg, bg = ("selFg", "selBg") if on else ("text", "winBg2")
            if on:
                scr.fill(x - 1, y, w + 2, 1, " ", fg, bg)
            scr.text(x, y, line if isinstance(line, str) else line[0], fg, bg, 0, clip=w,
                     ellipsis=True)

        def on_key(self, ev):
            app = self.app
            cont = app._CONTINUE
            if not isinstance(ev, str):
                return cont
            n = len(self.rows)
            if self.pending_b:
                self.pending_b = False
                if len(ev) == 1 and ev.isdigit():
                    path = self.rows[self.sel][2] if n else _here(self.ctl)[1]
                    if path is not None:
                        self.hot["bookmarks"][ev] = path
                        _save(app, self.hot)
                        self.rebuild()
                return cont
            if ev == "DOWN":
                self.sel = min(self.sel + 1, max(0, n - 1))
            elif ev == "UP":
                self.sel = max(0, self.sel - 1)
            elif ev == "HOME":
                self.sel = 0
            elif ev == "END":
                self.sel = max(0, n - 1)
            elif ev == "ENTER" and n:
                self.go = self.rows[self.sel][2]
                return self.go
            elif ev == "INSERT":
                _lst, here = _here(self.ctl)
                if here is not None and not any(e["path"] == here for e in self.hot["entries"]):
                    self.hot["entries"].append({"name": posixpath.basename(here.rstrip("/"))
                                                or "/", "path": here})
                    _save(app, self.hot)
                    self.rebuild()
            elif ev == "DELETE" and n:
                r = self.rows[self.sel]
                if r[0] == "bookmark":
                    del self.hot["bookmarks"][r[1]]
                else:
                    del self.hot["entries"][r[1]]
                _save(app, self.hot)
                self.rebuild()
            elif ev == "F4" and n and self.rows[self.sel][0] == "entry":
                e = self.hot["entries"][self.rows[self.sel][1]]
                name = app.input_box("Hotlist", "Name:", CF.safe_default(e["name"]))
                if name is not None:
                    path = app.input_box("Hotlist", "Folder:", CF.safe_default(e["path"]))
                    if path and path.startswith("/"):
                        e["name"], e["path"] = name or e["name"], path
                        _save(app, self.hot)
                        self.rebuild()
            elif ev == "b":
                self.pending_b = True
            elif len(ev) == 1 and ev.isdigit():
                p = self.hot["bookmarks"].get(ev)
                if p is not None:
                    self.go = p
                    return p
            return cont

        def quit_on_q(self):
            return False
    return HotlistPanel


_PANEL = []


def hotlist_menu(ctl):
    app = ctl.app
    hot = _load(app)
    if hot is None:
        return
    if not _PANEL:
        _PANEL.append(_panel_class())
    panel = _PANEL[0](ctl, hot)
    panel.run()
    if panel.go is not None:
        _go(ctl, panel.go)


# ---- the user menu -----------------------------------------------------------------------

def _usermenu_panel_class():
    from conmux.client_overlays import Panel

    class UserMenuPanel(Panel):
        def __init__(self, app, items):
            Panel.__init__(self, app, "user menu", "Enter or the hotkey: type the command line   "
                                                   "Esc: close")
            self.items = items
            self.sel = 0
            self.choice = None
            self.lines = ["%s  %s" % (it["hotkey"] or " ", CF.vis(it["title"])) for it in items]

        def scroll_keys(self):
            return False

        def quit_on_q(self):
            return False

        def draw_line(self, scr, x, y, w, i, line):
            on = i == self.sel
            fg, bg = ("selFg", "selBg") if on else ("text", "winBg2")
            if on:
                scr.fill(x - 1, y, w + 2, 1, " ", fg, bg)
            scr.text(x, y, line, fg, bg, 0, clip=w, ellipsis=True)

        def on_key(self, ev):
            cont = self.app._CONTINUE
            if not isinstance(ev, str):
                return cont
            n = len(self.items)
            if ev == "DOWN":
                self.sel = min(self.sel + 1, n - 1)
            elif ev == "UP":
                self.sel = max(0, self.sel - 1)
            elif ev == "ENTER":
                self.choice = self.items[self.sel]
                return self.choice
            elif len(ev) == 1:
                for it in self.items:
                    if it["hotkey"] and it["hotkey"].lower() == ev.lower():
                        self.choice = it
                        return it
            return cont
    return UserMenuPanel


_UM = []


def user_menu(ctl):
    """F2: choose an entry of the user's menu and type its command line."""
    app = ctl.app
    if app.readonly:
        app.toast("read-only: nothing can be typed", "warning", 3)
        return
    try:
        items = U.load_usermenu()
    except U.UserMenuError as e:
        app.toast(CF.vis(str(e)), "danger", 6)
        return
    if not items:
        app.toast("no user menu: put entries in %s" % CF.vis(U.usermenu_path()), "info", 4)
        return
    if not _UM:
        _UM.append(_usermenu_panel_class())
    panel = _UM[0](app, items)
    panel.run()
    if panel.choice is not None:
        run_entry(ctl, panel.choice)


def run_entry(ctl, item):
    """Type ``item``'s command line (placeholders expanded and quoted) into
    the pane's shell; nothing is run."""
    app = ctl.app
    lst = ctl.target()
    st = ctl.state(lst)
    other = ctl.panels.other if ctl.panels.active is lst else ctl.panels.active
    ost = ctl.state(other)
    if st.path is None:
        return
    here = M.b2s(st.path).rstrip("/") or "/"
    there = M.b2s(ost.path).rstrip("/") if ost.path is not None else here
    r = lst.current()
    cur = r[WF.NAME] if r is not None and not (r[WF.FLAGS] or 0) & WF.PARENT else None

    def finish(selected):
        text, why = U.expand(item["command"], cur, here, there or "/", selected)
        if text is None:
            app.toast("%s: %s" % (CF.vis(item["title"]), why), "warning", 4)
            return
        ctl.paste(text)
        app.toast("typed on the command line (not run)", "info", 2)
    if "!&" in item["command"]:
        CJ.selection_names(ctl, lst, finish)
    else:
        finish([])
