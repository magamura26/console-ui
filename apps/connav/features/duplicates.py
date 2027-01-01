"""Find files that are there twice, in one folder or in two.

The form begins with the folders of the panels. The search is a quiet job, its
groups come into a window (``ui.duplicates_view``). Nothing is deleted from there:
the files go into a temp panel, all of them or all but the first of each group, and
every command works on them there."""
import sys

from console_ui.dialogs import form_dialog

from .. import text
from ..core import places
from ..ui.duplicates_view import DuplicatesWindow, each
from ..ui.pick import pick
from .compare import Places, bad_mask, send_to_panel, show_pane, sides_of, ways

__all__ = ["Duplicates", "register"]

#: Is there a choice about mounts? None: a mounted volume is a link here, and no
#: link is followed (Windows). False: the system has no table of mounts (macOS, the
#: BSDs), so nobody could say which mounts are of another machine.
_MOUNTS = {"win32": None, "linux": True}.get(sys.platform, False)


class Duplicates:
    """``app.duplicates``. The windows are on the list of ``app.compares``,
    because the engine keeps the results of both kinds together."""

    def __init__(self, app):
        self.app = app
        self.compares = app.compares
        self.cmp = app.compares.cmp
        self._last = {}

    def forget_form(self, *names):
        """The next form takes these fields from the settings again."""
        for name in names:
            self._last.pop(name, None)

    # ---- the form --------------------------------------------------------------------
    def ask(self, app, _pane):
        if self.compares.full():
            return
        last, sides = self._last, sides_of(app)
        sides.sort(key=lambda side: side[0] is not app.pane)    # the active panel first
        fields = Places(app, sides)
        labels = [text.t("dup.place"), text.t("dup.second")]

        def field(name, kind, value, **more):
            return dict({"id": name, "kind": kind, "label": text.t("dup." + name),
                         "value": last.get(name, value)}, **more)

        def wrong(got):
            for n, label in enumerate(labels):
                if n and not got["side1"].strip():
                    continue            # one folder is enough
                why = fields.wrong(got, n, label)
                if why:
                    return why
            for name in ("include", "exclude", "ignore"):
                why = bad_mask(app.core, self.cmp.check_duplicates, name,
                               text.t("cmp." + name), got)
                if why:
                    return why
            return None

        def mask(name):
            return dict(field(name, "text", ""), label=text.t("cmp." + name))

        got = form_dialog(app, text.t("dup.title"), fields.fields(labels) + [
            field("proof", "radio", "bytes",
                  choices=[(value, text.t("dup.proof." + value)) for value in ("bytes", "hash")]),
            field("empty", "check", False),
            dict(field("recursive", "check", True), label=text.t("cmp.recursive")),
        ] + ([] if _MOUNTS is None else [
            field("enter_mounts", "check", app.options.start("duplicates_enter_mounts"))
            if _MOUNTS else
            dict(field("enter_mounts", "check", False), value=False, enabled=False)]) + [
            mask("include"), mask("exclude"), mask("ignore"),
        ], buttons=[("ok", text.t("dup.start")), ("cancel", text.t("dest.cancel"))],
            validate=wrong)
        if got is None:
            return
        self._last = got
        found = [one for one in (fields.meant(got, n) for n in (0, 1)) if one is not None]
        if len(found) == 2 and places.folded(found[0][0]) == places.folded(found[1][0]):
            del found[1]
        options = {name: got[name] for name in ("proof", "empty", "recursive")}
        if _MOUNTS:
            options["enter_mounts"] = got["enter_mounts"]
        options.update((name, got[name].strip()) for name in ("include", "exclude", "ignore")
                       if got[name].strip())
        self._begin(app.pane or app.panels.panes[0], found, options)

    def _begin(self, pane, sides, options):
        app = self.app
        front = app.front

        def then(away):
            if app.front is not front or app.overlay is not None or not app.command_empty():
                app.say(text.t("cmp.late"), "warning", 6)
                return
            if self.compares.full():
                return
            at = [place for place, _trust in sides]
            entry = self.compares.begin("duplicates", at, lambda: self.cmp.find_duplicates(
                at, away=away, **options))
            if entry is not None:
                name = " | ".join(self.compares.name(place) for place in at)
                self.compares.add(DuplicatesWindow(
                    app, self.cmp, text.t("dup.window", what=name), pane, at, away,
                    options["proof"]), entry)

        ways(app, sides, then, lambda: None)

    # ---- the commands of the window --------------------------------------------------
    def _pane(self, win):
        return win.pane if win.pane in self.app.panes else self.app.panels.pane or \
            self.app.panels.panes[0]

    def go(self, app, win):
        """The folder of the file in the panel, with the cursor on it."""
        at, pane = win.current.location, self._pane(win)
        show_pane(app, pane)
        pane.go(app.core.loc_parent(at), places.own_name(app.core, at))

    def view(self, app, win):
        app.documents.use("viewer", self._pane(win), win.current.location)

    def to_panel(self, app, win):
        got = pick(app, text.t("cmp.panel.title"), [text.t("dup.panel.all"),
                                                    text.t("dup.panel.others")], 0, (),
                   text.t("cmp.sync.hint"))
        if got is None or got[1] is None:
            return
        first, id = got[1] == 1, win.id  # noqa: A001
        send_to_panel(app, win, lambda: self.locations(id, first))

    def locations(self, id, but_first):  # noqa: A002
        """The files of all groups, on a worker. ``but_first``: without the
        first file of each group, and without every other name of that file:
        one place can be in the other, and then the second name is the file that
        is to stay."""
        out, group, stays = [], None, None
        for row in each(self.cmp, id):
            if row.group != group:
                group, stays = row.group, row.file
            if not but_first or row.file != stays:
                out.append(row.location)
        return list(dict.fromkeys(out))


def register(app):
    app.duplicates = dup = Duplicates(app)
    app.add_command("duplicates.find", dup.ask, menu="commands/82")

    def add(name, fn, menu, keys, when=lambda app, win: win.waiting is None
            and win.current is not None):
        app.add_command("dup." + name, fn, keys=keys, menu="dup/%d" % menu,
                        scope=DuplicatesWindow, when=when)

    def free(app, win):
        return win.waiting is None

    add("go", dup.go, 10, ("ENTER",))
    add("view", dup.view, 11, ("F3",))
    add("panel", dup.to_panel, 20, ("F5",), lambda app, win: win.waiting is None and win.count)
    add("log", lambda app, win: app.board.show_log(win.entry), 30, ("l",), free)
    add("stop", lambda app, win: win.stop(), 31, ("DELETE",), lambda app, win: not win.over)
    add("close", lambda app, win: win.close(), 90, ("ESCAPE",), free)
