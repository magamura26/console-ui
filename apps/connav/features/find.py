"""Find files (Alt+F7).

The form asks for a mask, a text, a pattern or bytes, how to compare, where to
look and what the files must be besides (``ui.facts``). The engine checks it on a
worker thread, since a pattern with large counts takes a second or two; what it
does not take comes back in the form with the reason and, for a pattern that is
too large, a number that is not.

The search is a job that asks nothing and changes nothing; its results come into
a window while it goes on (``ui.results``). From there an entry is shown in the
panel, viewed at its line or edited, and the selected ones, or all of them, go
into a temp panel, where every command works on them.

The masks and the texts that were looked for are kept in the state file ``find``:
``{"version": 1, "masks": [...], "texts": [...]}``."""
from console_ui import i18n
from console_ui.dialogs import form_dialog

from .. import text
from ..core import find as _find
from ..core import places, state
from ..ui import facts, masks
from ..ui.fit import cut_middle, wrapped
from ..ui.jobs_view import count_of
from ..ui.results import ResultsWindow
from ..ui.screen import PaneHost
from . import fileops

__all__ = ["Searches", "register"]

STATE = "find"
#: Masks and texts that are kept.
KEPT = 30
#: Results the engine keeps.
MOST = 100_000


def register(app):
    app.searches = searches = Searches(app)
    app.save_hooks.append(searches.save)
    app.board.watch_hooks.append(searches.news)
    app.add_command("find.files", searches.ask, keys=("ALT_F7",), menu="commands/30", scope="panels")
    app.add_command("find.windows", searches.lift, menu="commands/31", scope="panels",
                    when=lambda app, pane: bool(searches.windows))

    def add(name, fn, menu, keys, when=lambda app, win: win.current is not None):
        app.add_command("found." + name, fn, keys=keys, menu="found/%d" % menu,
                        scope=ResultsWindow, when=when)

    add("go", searches.go, 10, ("ENTER",))
    add("view", lambda app, win: searches.open(win, "viewer"), 11, ("F3",))
    add("edit", lambda app, win: searches.open(win, "editor"), 12, ("F4",))
    add("panel", searches.to_panel, 20, ("F5",))
    add("copy", searches.copy_paths, 21, ("CTRL_C", "CTRL_INSERT"))
    # the keys of the panels (``features.select``)
    add("mark", lambda app, win: win.toggle(), 40, ("INSERT",))
    add("mask", lambda app, win: searches.by_mask(win, True), 41, ("KP_PLUS", "+"))
    add("unmask", lambda app, win: searches.by_mask(win, False), 42, ("KP_MINUS", "-"))
    add("invert", lambda app, win: win.invert(), 43, ("KP_STAR", "*"))
    add("all", lambda app, win: win.mark(0, len(win.rows)), 44, ("SHIFT_KP_PLUS",))
    add("none", lambda app, win: win.mark(0, len(win.rows), False), 45, ("SHIFT_KP_MINUS",))
    add("log", lambda app, win: app.board.show_log(win.entry), 30, ("l",),
        lambda app, win: win.entry is not None)
    add("stop", lambda app, win: win.stop(), 31, ("DELETE",), lambda app, win: not win.over)
    add("again", lambda app, win: searches.ask(app, None), 32, ("ALT_F7",), None)
    add("close", lambda app, win: win.close(), 90, ("ESCAPE",), None)


class Searches:
    """``app.searches``: the form, and the windows with results."""

    def __init__(self, app):
        self.app = app
        self.finder = _find.Finder(app.board.jobs)
        self.windows = []
        self._last = {}                 # what the form had the last time
        self._kept = data = state.load(STATE)
        data = data if isinstance(data, dict) else {}
        self.masks, self.texts = (
            [said for said in (data.get(name) if isinstance(data.get(name), list) else [])
             if isinstance(said, str) and said][:KEPT] for name in ("masks", "texts"))

    def save(self, app):
        data = {"version": 1, "masks": self.masks, "texts": self.texts}
        if self._kept is not None or self.masks or self.texts:
            app.save(STATE, data, self._kept)

    # ---- the form ------------------------------------------------------------------
    def ask(self, app, pane, why=None):
        """The form, with what it had the last time; ``why``: what was wrong
        with that."""
        pane = pane or app.pane or app.panels.pane
        if pane is None:
            return False
        last, marked = self._last, pane.list.selected_count()
        scope = "marked" if marked else last.get("scope", "here")
        if scope == "marked" and not marked:
            scope = "here"
        scopes = ["here"] + ["marked"] * bool(marked) + \
            ["both"] * (app.other_pane is not None) + ["all"]

        def field(name, kind, value, **more):
            return dict({"id": name, "kind": kind, "label": text.t("find." + name),
                         "value": last.get(name, value)}, **more)

        def choices(name, values):
            return [(value, text.t("find.%s.%s" % (name, value))) for value in values]

        fields = [{"kind": "label", "label": line} for line in wrapped(why, 60)] if why else []
        fields += [
            field("mask", "combo", "*", history=[text.shown(m) for m in self.masks]),
            field("contains", "combo", "", history=[text.shown(m) for m in self.texts]),
            field("search", "radio", "plain", choices=choices("search", _find.SEARCHES)),
            field("case", "check", False), field("words", "check", False),
            field("every_line", "check", True),
            field("encoding", "combo", _find.encodings()[0], history=list(_find.encodings())),
            dict(field("scope", "radio", scope, choices=choices("scope", scopes)), value=scope),
            field("depth", "text", ""), field("folders", "check", True),
            field("follow_links", "check", False)]
        said = facts.words(last.get("facts"))
        if said:
            fields.append({"kind": "label", "label": text.t("find.facts", facts=said)})
        got = form_dialog(
            app, text.t("find.files.title"), fields, validate=self._wrong,
            buttons=[("ok", text.t("find.start")), ("facts", text.t("find.more")),
                     ("cancel", i18n.t("dialog.cancel"))])
        if got is None:
            return True
        self._last = got = dict(last, **got)
        if got["button"] == "facts":
            more = facts.ask(app, text.t("find.facts.title"), got.get("facts"))
            if more is not None:
                got["facts"] = more["facts"]
            return self.ask(app, pane, why)
        self._begin(pane, got)

    def _wrong(self, got):
        """What can be said at once."""
        depth = got["depth"].strip()
        if depth and not (depth.isascii() and depth.isdigit() and len(depth) < 5):
            return text.t("find.bad_depth")
        if got["encoding"].strip() not in _find.encodings():
            return text.t("find.bad_encoding")
        return None

    @staticmethod
    def options(got):
        """The options of the engine for what the form says."""
        out = {"max_results": MOST, "follow_links": got["follow_links"],
               "folders": got["folders"]}
        if got["mask"].strip():
            out["mask"] = got["mask"].strip()
        if got["depth"].strip():
            out["depth"] = int(got["depth"])
        if got["contains"]:
            out.update((name, got[name]) for name in (
                "contains", "search", "case", "words", "every_line"))
            out["encoding"] = got["encoding"].strip()
        out.update(got.get("facts") or {})
        return out

    @staticmethod
    def why(e):
        """The sentence for what the engine does not take."""
        said, limit = text.error(e.code), _find.limit(e)
        if e.code == "pattern-too-large" and limit is not None:
            return said + ". " + (
                text.t("find.limit.text", number=limit.number) if limit.shape is None else
                text.t("find.limit", shape=cut_middle(text.shown(limit.shape), 40),
                       number=limit.number))
        at = _find.position(e)
        return said if at is None else said + " " + text.t("find.position", number=at + 1)

    def _begin(self, pane, got):
        app, options = self.app, self.options(got)

        def failed(e):
            if isinstance(e, app.core.EngineError):
                app.when_free(self.ask, app, pane if pane in app.panes else None, self.why(e))
            else:
                app.say_error("invalid-pattern")    # a text that is none

        # the counts of a pattern are tried out for it
        app.work(self.finder.check, **options, done=lambda _ok: self._start(pane, got, options),
                 failed=failed)

    def _start(self, pane, got, options):
        app = self.app
        if pane not in app.panes:
            return
        for known, said in ((self.masks, got["mask"].strip()), (self.texts, got["contains"])):
            if said:
                known[:] = [said] + [other for other in known if other != said][:KEPT - 1]
        panes = [pane]
        if got["scope"] == "both":
            other = app.other_pane if app.pane is pane else app.pane
            panes += [other] * (other not in (None, pane))
        panes = [at for at in panes if not at.held]
        away = ()
        for at in panes if got["scope"] != "all" else ():
            away = places.both(away, at.away)
        if got["scope"] == "all":
            sources, what = [], text.t("find.scope.all")
        elif got["scope"] == "marked":
            names = pane.selected()
            sources = fileops.joined(app, pane.location, names) if isinstance(names, list) else []
            what = count_of(names) if sources else ""
        else:
            sources = [at.location for at in panes]
            what = "; ".join(text.shown(at) for at in sources)
        if got["scope"] != "all":
            if not sources:
                app.say(text.t("files.nothing"), "warning")
                return
        else:
            options = dict(options, roots=True)
        title = got["contains"] or got["mask"].strip() or "*"
        win = ResultsWindow(app, self.finder, text.t("found.title", what=title), pane, away)
        entry = app.board.submit("find", sources, away=away, what=what, quiet=True, more=options)
        if entry is None:
            return
        win.entry, win.on_close = entry, self._closed
        self.windows.append(win)
        app.desk_mode.add(win, app.desk_mode.key("found"))

    # ---- the windows ---------------------------------------------------------------
    def news(self, entry):
        for win in self.windows:
            if win.entry is entry:
                win.news()

    def _closed(self, win):
        if win in self.windows:
            self.windows.remove(win)
        self.app.board.jobs.forget(win.entry.id)

    def lift(self, app, _pane):
        """Bring the results back to the front, at each call those that were
        not there for the longest time."""
        self.windows.append(self.windows.pop(0))
        win = self.windows[-1]
        app.desk.lift(app.desk_mode.window_of(win))

    def _show(self, pane):
        """Bring ``pane`` to the front."""
        app = self.app
        window = next((win for win in app.desk.wins if isinstance(win.child, PaneHost)
                       and pane in win.child.panes), None)
        if window is not None:
            app.desk.lift(window)
            if window.child is app.panels:
                app.panels.reveal(pane)

    def _pane(self, win):
        return win.pane if win.pane in self.app.panes else self.app.panels.pane or \
            self.app.panels.panes[0]

    def go(self, app, win):
        """The folder of the entry in the panel, with the cursor on it. The
        results stay behind it."""
        at, pane, core = win.current.location, self._pane(win), app.core
        above = core.loc_parent(at)
        self._show(pane)
        if above is None:
            pane.go(at, trust=places.PICKED)
        else:
            pane.go(above, places.own_name(core, at), trust=places.PICKED)

    def open(self, win, which):
        row = win.current
        if row.flags & places.DIR:
            return self.go(self.app, win)
        self.app.documents.use(which, self._pane(win), row.location, trust=places.PICKED,
                               line=row.line, offset=row.offset)

    def by_mask(self, win, on):
        """Select the rows whose file name a mask matches, or take it back."""
        mask = self.app.ask_select(on)
        if mask is not None:
            masks.matching(self.app, win.names(), mask, lambda found: win.mark_names(found, on))

    def to_panel(self, app, win):
        """What is selected, or all that was found, goes into a temp panel. The
        search went through no link that was not allowed, so all of it was
        looked at already."""
        found = win.locations()
        panel = app.temp.choose(text.t("temp.send.title",
                                       what=text.t("files.count", count=len(found))))
        if panel is None:
            return
        app.temp.add(panel, found, True, win.away)
        pane = self._pane(win)
        self._show(pane)
        pane.go(app.temp.location(panel), trust=places.PICKED)

    def copy_paths(self, app, win):
        found = win.locations()
        app.copy("\n".join(app.temp.path(at) for at in found))
        app.say(text.t("paths.copied", count=len(found)))
