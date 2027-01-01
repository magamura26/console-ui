"""Compare two folders, make them alike, and mark in the panels what differs.

"Compare folders" is a form with the two folders and what is compared; the way to
each folder is looked at as for every other one, then the engine compares them as a
quiet job, and the result is in a window (``ui.compare_view``). From there a pair of
files is shown with its difference (``ui.pair_view``), and rows are copied, deleted
or made alike.

Nothing is changed but by a plan of the engine: it is made for a rule and for some
rows or for all, it is shown with its numbers and its steps (``ui.plan_box``), and
only a yes there runs it, as a job like any other. A plan that is older than a change
is not run; the user hears it, and his next key makes a new one.

A link that leads away is entered only after a yes to that link: the job names it in
its log, and the compare is made again with the pair.

"Compare panels" compares what the two panels show, without the folders in them, and
marks the names."""
import time

from console_ui.dialogs import form_dialog, progress_dialog

from .. import text
from ..core import compare as _compare
from ..core import engine as _engine
from ..core import places
from ..ui import masks, pair_view
from ..ui.compare_view import CompareWindow
from ..ui.pick import pick
from ..ui.plan_box import plan_box
from ..ui.screen import PaneHost
from . import fileops
from .view_edit import reach

__all__ = ["Compares", "register", "send_to_panel", "sides_of"]

CONTENTS = ("none", "bytes", "hash", "text")
LINKS = ("leave", "follow", "copy")
#: The rules of a synchronise, in the order of the list.
RULES = ("mirror-right", "mirror-left", "update-right", "update-left", "both")
#: The sides a rule can delete on.
DELETES = {"mirror-right": (1,), "mirror-left": (0,), "delete-left": (0,), "delete-right": (1,),
           "delete-both": (0, 1)}
#: Places that go, for which the shell is sent away first.
_GOING = 1000
#: Seconds before it is said how to stop a quick compare, or a plan that is made.
_SLOW = 0.4


# ---------------------------------------------------------------------------
# what the forms of the compare and of the duplicates share
# ---------------------------------------------------------------------------

def sides_of(app):
    """``[(pane, location, trust), (pane or None, location, trust)]``: the
    folders a form begins with, left and right as they are on the screen."""
    if app.host is app.panels:
        panes = [app.panels.pane_at(0), app.panels.pane_at(1)]
    else:
        panes = [app.pane, app.other_pane]
    return [(None, "", None) if pane is None else
            (pane, pane.location, None if pane.held else places.PICKED) for pane in panes]


class Places:
    """The two path fields of a form: what is typed in them and how far the
    user chose it."""

    def __init__(self, app, sides, last=None):
        self.app = app
        self.sides = sides
        base = next(at for _pane, at, _trust in sides if at)
        self.bases = [at or base for _pane, at, _trust in sides]
        self.values = last or [text.shown(at) for _pane, at, _trust in sides]
        self.known = [fileops.Known(), fileops.Known()]     # what the file dialog gave

    def fields(self, labels):
        def at_of(n):
            return lambda said: self.meant({"side%d" % n: said}, n)[0]

        return [{"id": "side%d" % n, "kind": "path", "label": label, "value": self.values[n],
                 "complete": fileops.completer(self.app, self.bases[n]),
                 "browse": fileops.browser(self.app, self.bases[n], "dir",
                                           label.replace("&", "").rstrip(":"), at_of(n),
                                           self.known[n].took)}
                for n, label in enumerate(labels)]

    def meant(self, got, n):
        """``(location, trust)`` of the field ``n``; None when it is empty.
        Raises the error of what is no place."""
        said, core = got["side%d" % n], self.app.core
        _pane, at, trust = self.sides[n]
        if at and said == text.shown(at):
            return at, trust
        if self.known[n].get(said) is not None:
            return self.known[n].get(said)
        said = said.strip()
        if not said:
            return None
        base = self.bases[n]
        return (fileops.meant(core, base, said),
                places.typed(core, base, said, lambda at, said: fileops.meant(core, at, said)))

    def wrong(self, got, n, label):
        """Why the field ``n`` is no place, or None."""
        try:
            if self.meant(got, n) is not None:
                return None
        except (self.app.core.EngineError, UnicodeError, ValueError):
            pass
        return at_field(label, text.error("invalid-name"))


def at_field(label, why):
    """What is wrong, and in which field."""
    return text.t("cmp.at_field", field=label.replace("&", "").rstrip(":"), why=why)


def bad_mask(core, check, name, label, got):
    """What is wrong with the mask in the field ``name``, or None."""
    said = got[name].strip()
    if not said:
        return None
    why = masks.wrong(core, said)
    if why is None:
        try:
            check(**{name: said})
            return None
        except (core.EngineError, UnicodeError, ValueError) as e:
            why = text.error(getattr(e, "code", "invalid-mask"))
    return at_field(label, why)


def ways(app, sides, then, lost):
    """Look at the ways to ``sides`` (``(location, trust)``), one after the
    other, with the usual questions; ``then([away, ...])``. ``lost()``: it came
    to nothing."""
    found = []

    def looked(way):
        if way.missing is not None:
            app.say_error("not-found", way.missing)
            lost()
            return
        found.append(tuple(way.away))
        go_on()

    def go_on():
        if len(found) == len(sides):
            then(found)
            return
        at, trust = sides[len(found)]
        fileops.way_to(app, at, trust, text.t("cmp.way.title"), looked, lost)

    go_on()


def send_to_panel(app, win, read):
    """What ``read()`` finds, on a worker, goes into a temp panel. The job
    went through no link that was not allowed, so all of it was looked at."""
    panel = app.temp.choose(text.t("cmp.panel.title"))
    if panel is None:
        return
    token = win.wait()

    def placed(found):
        if not win.arrived(token):
            return
        if not found:
            app.say(text.t("files.nothing"), "warning")
            return
        app.temp.add(panel, found, True, places.both(*(tuple(win.away) + ((),))[:2]))
        pane = win.pane if win.pane in app.panes else app.panels.pane or app.panels.panes[0]
        show_pane(app, pane)
        pane.go(app.temp.location(panel), trust=places.PICKED)

    app.work(read, done=placed, failed=lambda e: failed(app, win, token, e))


def failed(app, win, token, e):
    """The answer ``token`` of a worker is an error."""
    win.arrived(token)
    app.say_error(getattr(e, "code", "internal"), getattr(e, "path", None),
                  getattr(e, "reason", None))


def show_pane(app, pane):
    """Bring ``pane`` to the front."""
    window = next((win for win in app.desk.wins if isinstance(win.child, PaneHost)
                   and pane in win.child.panes), None)
    if window is not None:
        app.desk.lift(window)
        if window.child is app.panels:
            app.panels.reveal(pane)


def seconds(said):
    """The seconds of "90", "-3600" or "+1:30" (hours and minutes); None for
    what is neither."""
    said = said.strip()
    sign, digits = (-1 if said[:1] == "-" else 1), said.lstrip("+-")
    if len(said) - len(digits) > 1 or not digits.isascii():
        return None
    parts = digits.split(":")
    if len(parts) > 3 or not all(part.isdigit() and len(part) < 7 for part in parts):
        return None
    numbers = [int(part) for part in parts]
    if len(numbers) == 1:
        return sign * numbers[0]
    if any(number > 59 for number in numbers[1:]):
        return None
    hours, minutes, rest = (numbers + [0])[:3]
    return sign * (hours * 3600 + minutes * 60 + rest)


# ---------------------------------------------------------------------------
# the compares
# ---------------------------------------------------------------------------

class Compares:
    """``app.compares``: the forms and the windows with results."""

    def __init__(self, app):
        self.app = app
        self.cmp = _compare.Comparer(app.board.jobs)
        #: The windows whose result the engine keeps: compares and duplicates.
        self.windows = []
        self._last = {}                 # what the form had the last time

    def forget_form(self, *names):
        """The next form takes these fields from the settings again."""
        for name in names:
            self._last.pop(name, None)

    # ---- the engine keeps a few results -----------------------------------------------
    def full(self):
        """Says so when the engine would drop a result for another one."""
        if len(self.windows) < _compare.MAX_RESULTS:
            return False
        self.app.say(text.t("cmp.full", count=_compare.MAX_RESULTS), "warning", 8)
        return True

    def begin(self, kind, sides, start, **more):
        """Start the quiet job ``kind`` with ``start() -> id``, which gives the
        engine the links that may be passed, for each side its own."""
        core = self.app.core

        def limited():
            try:
                return start()
            except core.EngineError as e:
                if e.code != "limit":
                    raise
                # all the results belong to jobs that run
                raise core.EngineError("results-full", 0, None, None, None) from e

        return self.app.board.submit(kind, list(sides), away=(), quiet=True, start=limited,
                                     what="; ".join(text.shown(at) for at in sides), **more)

    def add(self, win, entry):
        """Show the window ``win`` of the job ``entry``."""
        win.on_close = self._closed
        self.windows.append(win)
        self.app.desk_mode.add(win, self.app.desk_mode.key(win.MENUS[0]))
        win.begin(entry)

    def _closed(self, win):
        if win in self.windows:
            self.windows.remove(win)
        self.cmp.forget(win.id)
        self.cmp.jobs.forget(win.id)

    def news(self, entry):
        for win in self.windows:
            if win.entry is entry and entry.over:
                win.news()
            elif win.entry is entry:
                self.app.invalidate()

    def lift(self, app, _pane):
        """Bring the results back to the front, at each call those that were
        not there for the longest time."""
        self.windows.append(self.windows.pop(0))
        app.desk.lift(app.desk_mode.window_of(self.windows[-1]))

    # ---- the form --------------------------------------------------------------------
    def ask(self, app, _pane):
        if self.full():
            return
        last, sides = self._last, sides_of(app)
        fields = Places(app, sides)
        labels = [text.t("cmp.left"), text.t("cmp.right")]

        def field(name, kind, value, **more):
            return dict({"id": name, "kind": kind, "label": text.t("cmp." + name),
                         "value": last.get(name, value)}, **more)

        def wrong(got):
            for n, label in enumerate(labels):
                why = fields.wrong(got, n, label)
                if why:
                    return why
            slack, offset = seconds(got["tolerance"]), seconds(got["offset"])
            if slack is None or not 0 <= slack <= 86400:
                return at_field(text.t("cmp.tolerance"), text.t("cmp.bad_tolerance"))
            if offset is None or abs(offset) > 172800:
                return at_field(text.t("cmp.offset"), text.t("cmp.bad_offset"))
            for name in ("include", "exclude", "ignore"):
                why = bad_mask(app.core, self.cmp.check, name, text.t("cmp." + name), got)
                if why:
                    return why
            try:
                self.cmp.check(**self.options(got))
            except (app.core.EngineError, UnicodeError, ValueError) as e:
                return text.error(getattr(e, "code", "invalid-argument"))
            return None

        got = form_dialog(app, text.t("cmp.title"), fields.fields(labels) + [
            field("recursive", "check", True), field("size", "check", True),
            field("time", "check", True), field("tolerance", "text", "2"),
            field("offset", "text", "0"),
            field("content", "radio", "none",
                  choices=[(value, text.t("cmp.content." + value)) for value in CONTENTS]),
            field("white_space", "check", True),
            field("include", "text", ""), field("exclude", "text", ""),
            field("ignore", "text", ""),
            field("links", "radio", app.options.start("sync_links"),
                  choices=[(value, text.t("cmp.links." + value)) for value in LINKS]),
            field("verify", "check", app.options.start("sync_verify")),
        ], buttons=[("ok", text.t("cmp.start")), ("cancel", text.t("dest.cancel"))],
            validate=wrong)
        if got is None:
            return
        self._last = got
        self._begin(sides[0][0] or app.panels.panes[0], [fields.meant(got, n) for n in (0, 1)],
                    self.options(got))

    @staticmethod
    def options(got):
        """The options of ``Comparer.start`` for what the form says."""
        out = {name: got[name] for name in ("recursive", "size", "time", "content", "white_space",
                                            "links", "verify")}
        out["tolerance_ns"] = seconds(got["tolerance"]) * 10 ** 9
        out["offset"] = seconds(got["offset"])
        out.update((name, got[name].strip()) for name in ("include", "exclude", "ignore")
                   if got[name].strip())
        return out

    def _begin(self, pane, sides, options):
        """Look at the ways to the two folders, then compare them."""
        app = self.app
        front = app.front

        def then(away):
            if app.front is not front or app.overlay is not None or not app.command_empty():
                app.say(text.t("cmp.late"), "warning", 6)
                return
            if self.full():
                return
            left, right = (at for at, _trust in sides)
            entry = self.begin("compare", (left, right), self._start((left, right), away, options))
            if entry is not None:
                title = text.t("cmp.window", left=self.name(left), right=self.name(right))
                self.add(CompareWindow(app, self.cmp, title, pane, (left, right), away, options),
                         entry)

        ways(app, sides, then, lambda: None)

    def _start(self, sides, away, options):
        return lambda: self.cmp.start(sides[0], sides[1], away_left=away[0], away_right=away[1],
                                      **options)

    def name(self, at):
        """The last name of a side, as it is drawn."""
        return text.shown(places.own_name(self.app.core, at) or at)

    def again(self, app, win):
        """The same compare once more, in the same window."""
        if win.busy:
            app.say(text.t("cmp.busy"), "warning")
            return
        old = win.id
        if len(self.windows) >= _compare.MAX_RESULTS:
            # there is no room for both: the engine would drop the result of
            # another window
            self.cmp.jobs.cancel(old)
            self.cmp.forget(old)
        entry = self.begin("compare", win.sides, self._start(win.sides, win.away, win.options))
        if entry is not None:
            self.cmp.jobs.cancel(old)
            self.cmp.forget(old)
            win.begin(entry)

    # ---- a pair of files -------------------------------------------------------------
    def look(self, app, win, side=None):
        """Enter and F3: the difference of the two files, the file only one
        side has, or the folder unfolded. ``side``: only that file."""
        row = win.current
        if row is None:
            return
        cells = (row.left, row.right)
        if row.why == "network-link" and side is None:
            self.ask_link(win, row)
            return
        there = [n for n in (0, 1) if cells[n] is not None and side in (None, n)]
        if not there:
            app.say(text.t("cmp.not_there"))
            return
        held = [text.shown(cells[n].link) for n in there if cells[n].link is not None]
        if held:                        # links as links: their texts, and no way through
            app.say(text.t("cmp.link_text", target=held[0]) if len(set(held)) == 1 else
                    text.t("cmp.link_texts", left=held[0], right=held[1]))
            return
        folders = [n for n in there if cells[n].flags & places.DIR]
        if folders:
            if len(folders) < len(there) or row.open is None or side is not None:
                app.say(text.t("cmp.no_pair" if len(folders) < len(there) else "cmp.no_view"))
            elif row.open:
                win.fold()
            else:
                win.unfold()
            return
        pair = self.cmp.pairs(win.id, [row.id])[0]
        spots = [(pair.left, pair.right)[n] for n in there]
        # of a temp panel the entries the rows stand for; the ways to the two
        # sides were looked at, so only another link is asked about
        spots = [(app.temp.real(at), app.temp.trust(at)) for at in spots]
        if len(there) == 1:
            pane = win.pane if win.pane in app.panes else app.panels.panes[0]
            app.documents.use("viewer", pane, spots[0][0], trust=spots[0][1])
        else:
            self._difference(win, spots)

    def _difference(self, win, spots):
        app, token = self.app, win.wait()
        away = []

        def lost():
            if win.waiting is token:
                win.waiting = None

        def ask_when_free(ask):
            # the window waits, and the question is about what it waits for
            app.when_free(lambda: ask() if win.waiting is token and not win.closed else None)

        def looked(links):
            away.append(links)
            if win.waiting is not token:
                return
            if len(away) < len(spots):
                at, trust = spots[len(away)]
                reach(app, at, trust, looked, lost=lost, blocked=ask_when_free)
                return
            sources = [_engine.EngineSource(at, engine=app.engine, away=links)
                       for (at, _trust), links in zip(spots, away)]
            names = [text.shown(app.core.loc_name(at)) for at, _trust in spots]
            app.work(pair_view.read_pair, sources, names, done=show, failed=cannot)

        def show(view):
            if win.arrived(token):
                app.desk_mode.add(pair_view.PairWindow(app, view, [at for at, _trust in spots]),
                                  app.desk_mode.key("pair"))

        def cannot(e):
            if win.arrived(token):
                app.say(text.t("pair.large") if isinstance(e, pair_view.TooLarge) else
                        text.t("pair.cannot", why=e), "warning", 8)

        at, trust = spots[0]
        reach(app, at, trust, looked, lost=lost, blocked=ask_when_free)

    # ---- a link that leads away ------------------------------------------------------
    def ask_link(self, win, row):
        """May the compare go through the link of ``row``? On a yes it is
        made again with that link."""
        app = self.app
        if not win.over or win.busy:
            app.say(text.t("cmp.not_yet"), "warning")
            return
        pair = self.cmp.pairs(win.id, [row.id])[0]
        spots = [places.folded(at) for at in (pair.left, pair.right)]
        away, asked = [list(links) for links in win.away], False
        for line in self.cmp.jobs.whole_log(win.id):
            if line.code != "network-link" or not line.link or line.link[1] is None or \
                    not line.path or places.folded(line.path) not in spots:
                continue
            at, said = line.link
            asked = True
            block = places.Block(at, "network-link", said, line.reason)
            question, rows = places.question(block)
            if app.ask_yes(text.t("cmp.way.title"), question, rows, whole=True):
                places.allow(app.allowed, (block,))
                away[spots.index(places.folded(line.path))].append((at, said))
        if not asked:
            app.say(text.t("cmp.no_link"), "warning", 6)
        elif away != [list(links) for links in win.away] and not win.closed:
            win.away = tuple(tuple(links) for links in away)
            self.again(app, win)

    # ---- plans -----------------------------------------------------------------------
    def synchronise(self, app, win):
        """Choose a rule for the whole result."""
        if not self._can_plan(win):
            return
        got = pick(app, text.t("cmp.sync.title"), [text.t("cmp.rule." + rule) for rule in RULES],
                   0, (), text.t("cmp.sync.hint"), cut=lambda said, wide: said)
        if got is not None and got[1] is not None:
            self.act(win, RULES[got[1]], None)

    def copy(self, win, rule):
        rows = win.chosen()
        if rows and self._can_plan(win):
            self.act(win, rule, rows)

    def delete(self, app, win):
        """F8: on which side? Asked when both have it."""
        rows, row = win.chosen(), win.current
        if not rows or not self._can_plan(win):
            return
        rules = ["delete-left", "delete-right", "delete-both"]
        if not win.marked and (row.left is None or row.right is None):
            rule = rules[1 if row.left is None else 0]
        else:
            got = pick(app, text.t("cmp.delete.title"), [text.t("cmp.rule." + r) for r in rules],
                       0, (), text.t("cmp.sync.hint"), cut=lambda said, wide: said)
            if got is None or got[1] is None:
                return
            rule = rules[got[1]]
        self.act(win, rule, rows)

    def _can_plan(self, win):
        """Can there be a plan now? Says why not."""
        app, info = self.app, win.info
        why = "cmp.lost" if info is None or win.lost else "cmp.not_yet" if not win.over else \
            "cmp.busy" if win.busy else "cmp.overlap" if info.overlap else \
            "cmp.no_plan" if not info.done else None
        if why is not None:
            app.say(text.t(why), "warning", 6)
        elif info.stale:
            self._offer_again(win)
        return why is None and not info.stale

    def _offer_again(self, win):
        """The result is older than a change: compare again?"""
        if self.app.ask_yes(text.t("cmp.void.title"), text.t("cmp.void.compare")) \
                and not win.closed:
            self.again(self.app, win)

    def act(self, win, rule, rows):
        """Make the plan of ``rule`` for the rows with the ids ``rows``, or
        for all, and show it."""
        app, cmp, token = self.app, self.cmp, win.wait()
        filtered = len(win.states) < len(_compare.STATES)
        box = []

        def leave(_app=None):
            """The box is closed; the plan is dropped when it comes."""
            if win.waiting is token:
                win.waiting = None
            box.pop().close()

        def show_box():
            # the engine looks at the files again, which can take a while
            if win.waiting is token and app.front is win and app.overlay is None:
                box.append(progress_dialog(app, text.t("cmp.planning"), on_cancel=leave))

        def make():
            plan = cmp.plan(win.id, rule, rows)
            return plan, cmp.plan_info(plan), self._going(plan) if rule in DELETES else []

        def made(got):
            plan, info, going = got
            if box:
                box.pop().close()
            if not win.arrived(token):
                cmp.drop(plan)
                return
            if not info.steps and not info.left_out:
                cmp.drop(plan)
                app.say(text.t("cmp.no_steps"))
                return
            self._show_plan(win, rule, rows, plan, info, going, filtered)

        def bad(e):
            if box:
                box.pop().close()
            there, code = win.arrived(token), getattr(e, "code", "internal")
            if there and code == "plan-void":
                self._void(win, rule, rows)
            else:
                app.say(text.t("cmp.overlap") if code == "into-itself" else text.error(code),
                        "danger", 6)

        app.work(make, done=made, failed=bad)
        app.call_later(_SLOW, show_box)

    def _going(self, plan):
        """What a plan deletes, the first ``_GOING`` of it."""
        out, at, info = [], 0, self.cmp.plan_info(plan)
        while at < info.steps and len(out) < min(_GOING, info.deletes):
            found = self.cmp.steps(plan, at, at + 1000)
            out += [step.right if step.side else step.left for step in found
                    if step.what in ("delete", "delete-link")]
            at += 1000
        return out[:_GOING]

    def _trash(self, win, rule):
        """Is there a trash where this rule deletes? See ``plan_box``."""
        app = self.app
        at = [app.temp.real(win.sides[n]) for n in DELETES.get(rule, ())]
        if at and all(app.core.loc_archive_parts(place) is not None for place in at):
            return "none"
        return "yes" if all(fileops.has_trash(app, place, win.away[n])
                            for n, place in zip(DELETES.get(rule, ()), at)) else "maybe"

    def _show_plan(self, win, rule, rows, plan, info, going, filtered):
        app, cmp = self.app, self.cmp

        def void():
            try:
                return not cmp.plan_info(plan).good
            except app.core.EngineError:
                return True

        notes = []
        if filtered:
            notes.append(text.t("plan.all" if rows is None else "plan.filtered"))
        if win.options.get("offset") and (info.copies or info.replaces):
            notes.append(text.t("plan.offset", seconds=win.options["offset"]))
        got = app.unasked(plan_box, app, cmp, plan, text.t("cmp.rule." + rule), notes,
                          self._trash(win, rule), until=void)
        if got is None:
            if void() and info.steps:
                self._void(win, rule, rows)
            cmp.drop(plan)
            return
        self._run(win, rule, rows, plan, info, going, got)

    def _void(self, win, rule, rows):
        """The plan is out of date. A new one is made after a yes."""
        app = self.app
        win.news()
        if win.closed or win.info is None:
            return
        if win.busy:                    # a sync of this result has not ended
            app.say(text.t("cmp.busy"), "warning", 6)
        elif win.info.stale:
            self._offer_again(win)
        elif app.ask_yes(text.t("cmp.void.title"), text.t("cmp.void.plan")) and not win.closed \
                and self._can_plan(win):
            self.act(win, rule, rows)

    def _run(self, win, rule, rows, plan, info, going, options):
        """The user said yes to the plan."""
        app, cmp = self.app, self.cmp
        writes = [0, 1] if rule in ("both", "delete-both") else \
            [0] if rule.endswith("left") else [1]
        sides = [win.sides[n] for n in writes]
        refused = []

        def begin():
            try:
                return cmp.run(plan, **options)
            except app.core.EngineError as e:
                refused.append(e.code)
                raise

        def done(_job):
            win.sync = None
            win.marked.clear()
            win.news()

        def start():
            # a temp panel has rows of many folders: then every panel is read again
            folders = () if any(places.panel_of(app.core, at) is not None for at in sides) \
                else sides
            entry = app.board.submit(
                "sync", sides, away=(), folders=folders, done=done, start=begin,
                what=text.t("cmp.window", left=self.name(win.sides[0]),
                            right=self.name(win.sides[1])))
            if entry is not None:
                win.sync = entry
                app.invalidate()
            elif "plan-void" in refused:
                self._void(win, rule, rows)

        app.console.make_way([app.temp.real(at) for at in going], start)

    # ---- other commands of the window ------------------------------------------------
    def to_panel(self, app, win):
        """The rows that are shown go into a temp panel, from one side or
        from both."""
        if not win.count:
            app.say(text.t("files.nothing"), "warning")
            return
        got = pick(app, text.t("cmp.panel.title"), [text.t("cmp.panel." + side) for side in (
            "left", "right", "both")], 0, (), text.t("cmp.sync.hint"))
        if got is None or got[1] is None:
            return
        left, right, id, count = got[1] != 1, got[1] != 0, win.id, win.count  # noqa: A001
        send_to_panel(app, win, lambda: self.cmp.places(id, 0, count, left, right))

    def mark_all(self, app, win):
        """Every row that is shown; read on a worker."""
        token, id, count = win.wait(), win.id, win.count  # noqa: A001

        def read():
            return {row.id for at in range(0, count, 2000)
                    for row in self.cmp.rows(id, at, min(count, at + 2000))}

        def there(found):
            if win.arrived(token):
                win.marked = found

        app.work(read, done=there, failed=lambda e: failed(app, win, token, e))

    # ---- the quick compare -----------------------------------------------------------
    def quick(self, app, _pane):
        """Mark in both panels what the other one does not have or has older."""
        panes = [pane for pane, _at, _trust in sides_of(app)]
        if None in panes or any(pane.held for pane in panes):
            app.say(text.t("cmp.quick.two"), "warning")
            return
        if self.full():
            return
        at = [pane.location for pane in panes]
        entry = self.begin("compare", at, lambda: self.cmp.start(
            at[0], at[1], away_left=panes[0].away, away_right=panes[1].away, recursive=False))
        if entry is None:
            return
        try:
            if not self._watch(entry):
                app.say(text.t("cmp.quick.stopped"))
                return
            job = entry.job
            if job.error is not None or job.state != "done":
                error = job.error
                app.say_error(error.code if error else "cancelled", error and error.path,
                              error and error.reason)
                return
            names = self.cmp.marks(entry.id)
        finally:
            self.cmp.jobs.cancel(entry.id)
            self.cmp.forget(entry.id)
            self.cmp.jobs.forget(entry.id)
        if [pane.location for pane in panes] != at:
            return
        for pane, found in zip(panes, names):
            pane.keep_marks()
            pane.list.set_selection(found)
        said = text.t("cmp.quick.marked", left=len(names[0]), right=len(names[1])) \
            if names[0] or names[1] else text.t("cmp.quick.same")
        if job.errors or job.skipped:
            said += " " + text.t("cmp.quick.left_out", count=job.errors + job.skipped)
        app.say(said, "warning" if job.errors else "info", 6)
        app.invalidate()

    def _watch(self, entry):
        """Wait for the job of a quick compare in a loop of its own, where a
        key or a click ends it: none of them is for a row of a panel, which will
        look different in a moment. False: it was ended."""
        app, began = self.app, time.monotonic()
        if entry.over:
            return True

        def draw(scr):
            if time.monotonic() - began > _SLOW:
                said = " %s " % text.t("cmp.quick.running")
                scr.text(max(0, (scr.cols - len(said)) // 2), scr.rows // 2, said, "selFg", "selBg",
                         clip=scr.cols)

        def handle(ev):
            if isinstance(ev, tuple):
                return "stop" if ev[0] == "MOUSE_DOWN" else app._CONTINUE
            return app._CONTINUE if ev in ("FOCUS_IN", "FOCUS_OUT") else "stop"

        app.call_later(_SLOW + 0.05, app.invalidate)
        return app.modal(handle, draw, finished=lambda: entry.over) != "stop" and entry.over


# ---------------------------------------------------------------------------
# the commands
# ---------------------------------------------------------------------------

def register(app):
    app.compares = compares = Compares(app)
    app.board.watch_hooks.append(compares.news)
    app.add_command("compare.folders", compares.ask, keys=("SHIFT_F3",), menu="commands/80")
    app.add_command("compare.panels", compares.quick, menu="commands/81")
    app.add_command("compare.windows", compares.lift, menu="commands/83", scope="panels",
                    when=lambda app, pane: bool(compares.windows))

    def add(name, fn, menu, keys=(), when=None, checked=None):
        app.add_command("cmp." + name, fn, keys=keys, menu=menu, scope=CompareWindow,
                        checked=checked, when=lambda app, win: win.waiting is None and (
                            when is None or when(win)))

    def row(win):
        return win.current is not None

    def writes(win):
        """Can the sides be changed? What is against it is in the last line
        of the window."""
        return row(win) and not win.busy and not (win.info is not None and win.info.overlap)

    add("open", compares.look, "cmp/10", ("ENTER", "F3"), row)
    add("view_left", lambda app, win: compares.look(app, win, 0), "cmp/11", (), row)
    add("view_right", lambda app, win: compares.look(app, win, 1), "cmp/12", (), row)
    add("copy_right", lambda app, win: compares.copy(win, "copy-right"), "cmp/20", ("F5",), writes)
    add("copy_left", lambda app, win: compares.copy(win, "copy-left"), "cmp/21", ("F6",), writes)
    add("delete", compares.delete, "cmp/22", ("F8", "DELETE"), writes)
    add("sync", compares.synchronise, "cmp/23", ("F2", "s"), writes)
    add("exclude", lambda app, win: win.exclude(True), "cmp/30", ("x",), row)
    add("include", lambda app, win: win.exclude(False), "cmp/31", ("i",), row)
    add("mark", lambda app, win: win.mark(), "cmp/32", ("INSERT", " "), row)
    add("mark_all", compares.mark_all, "cmp/33", ("CTRL_A", "SHIFT_KP_PLUS"), row)
    add("unmark", lambda app, win: win.marked.clear(), "cmp/34", ("u", "SHIFT_KP_MINUS"),
        lambda win: bool(win.marked))
    add("panel", compares.to_panel, "cmp/40", ("F7",), row)
    add("again", compares.again, "cmp/41", ("CTRL_R",))
    add("log", lambda app, win: app.board.show_log(win.entry), "cmp/42", ("l",))
    add("stop", lambda app, win: win.stop(), "cmp/43", ("k",), lambda win: not win.over)
    add("close", lambda app, win: win.close(), "cmp/90", ("ESCAPE",))
    # the usual keys of a selection
    add("mark_down", lambda app, win: win.mark(), None, ("SHIFT_DOWN",), row)
    add("mark_up", lambda app, win: win.mark(-1), None, ("SHIFT_UP",), row)

    def toggle(win, state):
        win.show(states=win.states ^ {state})

    for n, state in enumerate(_compare.STATES):
        add("state." + state.replace("-", "_"), lambda app, win, state=state: toggle(win, state),
            "cmp_view/%d" % (10 + n), (str(n + 1),),
            checked=lambda app, win, state=state: state in win.states)
    add("state.all", lambda app, win: win.show(states=set(_compare.STATES)), "cmp_view/18", ("0",))
    for n, (sort, key) in enumerate(zip(_compare.SORTS, ("CTRL_F3", "CTRL_F6", "CTRL_F5",
                                                         "CTRL_F4"))):
        add("sort." + sort, lambda app, win, sort=sort: win.show(sort=sort),
            "cmp_view/%d" % (20 + n), (key,),
            checked=lambda app, win, sort=sort: win.sort == sort)
    add("reverse", lambda app, win: win.show(reverse=not win.reverse), "cmp_view/24",
        ("CTRL_F10",), checked=lambda app, win: win.reverse)
    add("flat", lambda app, win: win.show(flat=not win.flat), "cmp_view/30", ("t",),
        checked=lambda app, win: win.flat)
    add("excluded", lambda app, win: win.show(excluded=not win.excluded), "cmp_view/31", ("e",),
        checked=lambda app, win: win.excluded)
    add("unfold", lambda app, win: win.unfold(), "cmp_view/40", ("RIGHT", "+", "KP_PLUS"), row)
    add("fold", lambda app, win: win.fold(), "cmp_view/41", ("LEFT", "-", "KP_MINUS"), row)
    add("unfold_all", lambda app, win: win.fold_all(True), "cmp_view/42", ("*", "KP_STAR"))
    add("fold_all", lambda app, win: win.fold_all(False), "cmp_view/43", ("/", "KP_SLASH"))
    pair_view.register(app)
