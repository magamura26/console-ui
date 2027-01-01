"""Multi-rename (Alt+F5): new names for all marked entries, from a pattern.

The form shows what the names become while it is filled in. That is the plan of
the engine (``core.rename``) for the first ``SEEN`` entries, made at every key,
for which it has ``GLANCE`` seconds: a pattern can need more, and then the form
says so. The plan for all of them is made on a worker thread when the form is
left, with a box that ends it, and one that cannot be done brings the form back
with the reason. Where a pattern takes longer than the engine gives it, the user
can let it go on (``PATIENCE``). The job checks everything again before the first
name changes. The rows of a temp panel are renamed each in the folder it is in;
the counter goes on from one folder to the next."""
import time

from console_ui import i18n
from console_ui.dialogs import form_dialog, progress_dialog

from .. import text
from ..core import places
from ..core import rename as _rename
from ..ui.ask_rows import ask_rows
from ..ui.fit import cut_middle, wrapped
from ..ui.jobs_view import count_of
from ..ui.pick import pick
from . import fileops
from .find import Searches

__all__ = ["ask", "register"]

#: Entries whose new names are made at every key, and the rows that show them.
SEEN, ROWS = 2000, 6
#: Seconds the plan of a preview may take on the loop thread, and the whole plan
#: when the user lets it go on.
GLANCE, PATIENCE = 0.3, 600.0
#: Columns of a name in the preview.
WIDE = 30
_NUMBERS = ("start", "step", "width")


def register(app):
    app.add_command("file.multi_rename", ask, keys=("ALT_F5",), menu="files/35")


def ask(app, pane):
    """The command."""
    if pane.held:
        app.say(text.t("files.closed"), "warning")
        return
    if fileops.refused(app, pane.location):
        return
    names = fileops.taken(app, pane)
    if names is not None:               # the counter goes down the panel
        at = {name: pane.source.index_of(name) for name in names}
        names = sorted(names, key=lambda name: at[name] if type(at[name]) is int else len(at))
    sources = None if names is None else fileops.joined(app, pane.location, names)
    if sources is None:
        return
    core, groups = app.core, {}
    for source in sources:              # a row of a temp panel stands for an entry elsewhere
        at = app.temp.real(source)
        folder = core.loc_parent(at)
        if folder is None:
            app.say_error("invalid-name", at)
            return
        groups.setdefault(folder, []).append((source, core.loc_name(at)))
    if any(fileops.refused(app, folder) for folder in groups):
        return
    _look(app, list(groups.items()), [], pane.away)


def _look(app, left, known, away):
    """What is in each folder, one after the other: a way that leads away is
    asked about first."""
    if not left:
        _Form(app, known, away).show()
        return
    folder, rows = left[0]

    def settled(_folder, _name, way):
        def looked(place):
            known.append((folder, rows, place[0], place[1]))
            _look(app, left[1:], known, places.both(away, way))
        app.work(_rename.place, app.engine, folder, None, way, done=looked)

    trusts = [app.temp.trust(source, places.PICKED) for source, _name in rows]
    fileops.settle(app, folder, None if None in trusts else places.PICKED, False, settled)


class _Form:
    """The form and its plan. ``groups``: ``(folder, [(source, name)], names in
    the folder, blind to case?)``."""

    def __init__(self, app, groups, away):
        self.app, self.groups, self.away = app, groups, away
        self.count = sum(len(rows) for _f, rows, _n, _b in groups)
        self.got = {"name": "[N]", "ext": "[E]", "search": "", "replace": "", "regex": False,
                    "ignore_case": False, "case": text.t("multi.case.keep"),
                    "ext_case": text.t("multi.case.keep"), "start": "1",
                    "step": "1", "width": "1"}

    # ---- the plan ------------------------------------------------------------------
    def rules(self, got):
        """The rules of the engine. ``ValueError`` with a sentence."""
        out = dict(got)
        for name in _NUMBERS:
            said = got[name].strip()
            digits = said[1:] if said[:1] == "-" and name != "width" else said
            if not (digits.isascii() and digits.isdigit() and len(digits) < 10):
                raise ValueError(text.t("multi.bad_number", field=text.t("multi." + name)))
            out[name] = int(said)
        known = {text.t("multi.case." + case).casefold(): case for case in _rename.CASES}
        for name in ("case", "ext_case"):
            out[name] = known.get(got[name].strip().casefold())
            if out[name] is None:
                raise ValueError(text.t("multi.bad_case", cases=", ".join(
                    text.t("multi.case." + case) for case in _rename.CASES)))
        return out

    def plan(self, rules, most=None, budget=None, stop=None):
        """``[(source, Planned)]`` for the first ``most`` entries. ``budget``
        and ``stop``: those of ``core.rename.plan``, for all folders."""
        out, core = [], self.app.core
        end = None if budget is None else time.monotonic() + budget
        rules = dict(rules)
        for folder, rows, names, blind in self.groups:
            if most is not None:
                rows = rows[:most - len(out)]
            if not rows:
                break
            called = places.own_name(core, folder) or ""
            planned = _rename.plan(
                [name for _s, name in rows], called, names, rules, blind, stop=stop,
                budget=None if end is None else max(0.0, end - time.monotonic()))
            out += zip([source for source, _n in rows], planned)
            rules["start"] += rules["step"] * len(rows)
        return out

    def _slow(self, e):
        """Is the pattern not too large by itself, but too slow for the names?"""
        return isinstance(e, self.app.core.EngineError) and e.code == "pattern-too-large" \
            and "for these names" in (e.detail or "")

    def _why(self, e):
        if isinstance(e, self.app.core.EngineError):
            return Searches.why(e)
        return str(e) or text.error("invalid-pattern")

    # ---- the preview -----------------------------------------------------------------
    def preview(self, got):
        """The lines under the fields: ``{id: text}``."""
        lines = []
        try:
            rows = [row for _s, row in self.plan(self.rules(got), SEEN, GLANCE)]
        except (self.app.core.EngineError, UnicodeError, ValueError) as e:
            lines = wrapped(text.t("multi.no_preview") if self._slow(e) else self._why(e), 2 * WIDE)
        else:
            lines.append(self.counts(rows))
            bad = [row for row in rows if row.status not in ("ok", "same")]
            for row in (bad + [row for row in rows if row.status == "ok"])[:ROWS - 1]:
                lines.append(self.line(row))
        lines += [""] * ROWS
        return {"line%d" % n: lines[n] for n in range(ROWS)}

    def counts(self, rows):
        new = sum(row.status == "ok" for row in rows)
        bad = sum(row.status not in ("ok", "same") for row in rows)
        said = text.t("multi.counts", new=new, same=len(rows) - new - bad, bad=bad)
        return said if len(rows) == self.count else \
            text.t("multi.first", count=len(rows)) + " " + said

    @staticmethod
    def line(row, wide=WIDE):
        said = "%s \u2192 %s" % (cut_middle(text.shown(row.old), wide),
                                 cut_middle(text.shown(row.new), wide))
        if row.status in ("ok", "same"):
            return said
        return "%s  (%s)" % (said, text.error(row.why) if row.status == "invalid" and row.why
                             else text.t("multi.status." + row.status))

    # ---- the form ----------------------------------------------------------------------
    def show(self, why=None):
        app, was = self.app, self.got

        def line(name, **more):
            return dict({"id": name, "kind": "text", "label": text.t("multi." + name),
                         "value": was[name]}, **more)

        # the preview has to be on a small screen, so the cases are no list of dots
        cases = [text.t("multi.case." + case) for case in _rename.CASES]
        first = self.preview(was)
        fields = [{"kind": "label", "label": said} for said in wrapped(why, 60)] if why else []
        fields += [line("name"), line("ext"),
                   {"kind": "label", "label": text.t("multi.about")}]
        fields += [{"id": name, "kind": "label", "label": said} for name, said in first.items()]
        fields += [line("search"), line("replace"), line("regex", kind="check"),
                   line("ignore_case", kind="check")]
        fields += [line(name) for name in _NUMBERS]
        fields += [line("case", kind="combo", history=cases),
                   line("ext_case", kind="combo", history=cases)]
        names = [name for _f, rows, _n, _b in self.groups for _s, name in rows[:2]]
        got = form_dialog(
            app, text.t("multi.title", what=cut_middle(
                count_of(names if self.count == 1 else range(self.count)), 40)), fields,
            validate=self._wrong, on_change=lambda got, _field: self.preview(got),
            buttons=[("ok", text.t("multi.do")), ("list", text.t("multi.list")),
                     ("cancel", i18n.t("dialog.cancel"))])
        if got is None:
            return
        self.got = {name: got[name] for name in was}
        self.whole(self.listed if got["button"] == "list" else self.start)

    def whole(self, then, budget=None):
        """``then(rows)`` with the plan for all of them. A worker makes it, and
        Escape in the box brings the form back."""
        app, stop = self.app, _rename.stopper()

        def leave(_app=None):
            stop.cancel()
            box.close()
            app.when_free(self.show)

        def done(rows):
            if not stop.cancelled:
                box.close()
                then(rows)

        def failed(e):
            if stop.cancelled:
                return
            box.close()
            if self._slow(e):
                app.when_free(self._go_on, then)
            else:
                app.when_free(self.show, self._why(e))

        box = progress_dialog(app, text.t("multi.works"), on_cancel=leave)
        app.work(self.plan, self.rules(self.got), None, budget, stop, done=done, failed=failed)

    def _go_on(self, then):
        """The time of the engine was over."""
        if self.app.unasked(ask_rows, self.app, text.t("multi.slow.title"), text.t("multi.slow"),
                            (), [text.t("multi.go_on"), i18n.t("dialog.cancel")], whole=True) == 0:
            self.whole(then, PATIENCE)
        else:
            self.show()

    def _wrong(self, got):
        try:
            self.rules(got)
        except ValueError as e:
            return str(e)
        return None

    def listed(self, rows):
        """All new names, in a list; then the form again."""
        def show():
            planned = [row for _s, row in rows]
            pick(self.app, self.counts(planned), [
                self.line(row) for row in sorted(planned, key=lambda r: r.status in ("ok", "same"))
            ], 0, (), text.t("jobs.log.hint"))
            self.show()

        self.app.when_free(show)

    def start(self, rows):
        app, core = self.app, self.app.core
        planned = [row for _s, row in rows]
        if not any(row.status != "same" for row in planned):
            app.when_free(self.show, text.t("multi.nothing"))
            return
        if not _rename.clean(planned):
            app.when_free(self.show, self.counts(planned))
            return
        rows = [(source, row.new) for source, row in rows if row.status == "ok"]
        sources = [source for source, _new in rows]
        app.console.make_way([app.temp.real(at) for at in sources], lambda: app.board.submit(
            "rename", sources, away=self.away, what=count_of(sources) if len(sources) > 1 else
            core.loc_name(app.temp.real(sources[0])),
            folders=tuple(folder for folder, _r, _n, _b in self.groups),
            new_names=[new for _source, new in rows]))
