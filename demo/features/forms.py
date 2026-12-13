"""
forms.py: a form in code, the same form from JSON, and the JSON of the code.

Four tabs:

* **Coded.** ``FormPage().build(app)``: a ``Panel`` with five ``FieldRow``s
  (text, int, secret, bool and enum kinds), a ``HelpPane`` that follows the
  focus, two buttons and a ``StatusLog``. Test validates every row: a bad
  value gets the ``✗`` marker and its message in the status bar while the
  row has the focus, and the log lists the values and the problems. A row
  that is put right clears itself at the next tick.
* **From JSON.** The same eleven widgets read from ``demo/forms_page.json``
  with ``Page.from_spec(SPEC_PATH, actions=...)``, laid out the same way, and
  a line that compares the two widget lists property by property.
* **to_spec().** The JSON of the coded form, as ``Widget.to_spec`` writes it.
* **Unsaved changes.** A profile form spread over a ``Tabs`` (``FieldRow``s
  in a ``Flex`` on one page, a ``Slider`` and a ``TextArea`` on the other)
  under one ``reactive.ChangeTracker``: the status line says how many values
  differ from the last save and which, Save takes a new snapshot, Revert
  puts the saved values back, and typing a value back to what it was (or
  undoing) clears it too. No field is wired by hand.

Both forms are built at the absolute coordinates the JSON file holds, then
handed to the same responsive layout (``arrange``), which only moves and
sizes them.

Kept here for ``tests/test_conui_spec.py`` (same names and behaviour as
the retired ``demo_forms.py`` and ``demo_spec.py``): ``FormPage``,
``help_provider``, ``snapshot``, ``SPEC_PATH`` and ``ACTIONS``. The page
binds its own Test and Quit actions; ``ACTIONS`` stays as it was.
"""
import json
import re
from pathlib import Path

from console_ui import i18n, markup
from console_ui.forms import FieldRow, HelpPane, StatusLog
from console_ui.pages import Page
from console_ui.reactive import ChangeTracker
from console_ui.widgets import Button, Label, Panel, Slider
from console_ui.widgets_ext import TextView
from console_ui.widgets_input import TextArea
from console_ui.widgets_layout import Flex, Grid, Tabs

from demo.kit.page import DemoPage
from demo.kit.widgets import Backdrop, Framed, Line, keep_indent
from demo.registry import PageInfo, register_strings

__all__ = ["FormPage", "FormsPage", "help_provider", "snapshot", "SPEC_PATH", "ACTIONS",
           "HELP", "PAGE", "arrange", "validate", "spec_lines", "PROFILE"]

#: The JSON twin of ``FormPage`` (``console_ui/pages.py`` names this path).
SPEC_PATH = Path(__file__).resolve().parent.parent / "forms_page.json"

#: Help lines per field id: string keys, resolved when asked.
HELP = {
    "cluster.host": ("demo.forms.help.host.1", "demo.forms.help.host.2"),
    "cluster.port": ("demo.forms.help.port.1", "demo.forms.help.port.2"),
    "cluster.tls": ("demo.forms.help.tls.1", "demo.forms.help.tls.2"),
    "cluster.mode": ("demo.forms.help.mode.1",),
    "cluster.pass": ("demo.forms.help.pass.1", "demo.forms.help.pass.2"),
}
_HELP_DEFAULT = ("demo.forms.help.default.1", "demo.forms.help.default.2",
                 "demo.forms.help.default.3", "demo.forms.help.default.4")


def help_provider(focused):
    """HelpPane provider: the help of the focused field, else how to move.
    Works outside the demo too: the demo's string tables are registered on
    the way (a no-op once they are)."""
    register_strings()
    fid = getattr(focused, "field_id", None)
    if fid and fid in HELP:
        return [i18n.t(k) for k in HELP[fid]]
    return [i18n.t(k) for k in _HELP_DEFAULT]


def snapshot(app):
    """Log every field's current value. The widgets are found by name (the
    JSON gives each row one), not captured in a closure: that is how a
    data-driven page reaches its own controls."""
    log = app.find("log")
    for w in app.widgets:
        fid = getattr(w, "field_id", None)
        if fid:
            log.append("info", "%s = %s" % (fid, w.value or "(blank)"))
    log.append("ok", "Snapshot captured.")


ACTIONS = {
    "help.provider": help_provider,
    "form.test": snapshot,
    "app.quit": lambda a: a.quit(),
}


class FormPage(Page):
    """The form in Python, at the coordinates ``forms_page.json`` holds."""

    title = "Form"

    def __init__(self):
        self.log = None

    def build(self, app):
        log = StatusLog(2, 24, 96, 8, title="Activity")
        self.log = log
        rows = [
            FieldRow(4, 4, "cluster.host", "Cluster master host",
                     {"kind": "text", "placeholder": "cm01.internal"}, "cm01.internal"),
            FieldRow(4, 6, "cluster.port", "REST API port", {"kind": "int"}, "8089"),
            FieldRow(4, 8, "cluster.pass", "API password", {"kind": "secret"}, ""),
            FieldRow(4, 10, "cluster.tls", "Validate TLS certificate",
                     {"kind": "bool"}, "true"),
            FieldRow(4, 12, "cluster.mode", "Cluster mode",
                     {"kind": "enum", "choices": ("none", "api", "marker", "manual")},
                     "none"),
        ]

        def do_test(a):
            for r in rows:
                log.append("info", f"{r.field_id} = {r.value or '(blank)'}")
            log.append("ok", "Snapshot captured.")

        widgets = [
            Panel(2, 2, 60, 13, "Cluster master", "accent"),
            *rows,
            HelpPane(64, 2, 34, 13, help_provider, title="Help"),
            Label(4, 16, "Buttons:"),
            Button(4, 17, "&Test", "primary", do_test),
            Button(14, 17, "&Quit", "danger", lambda a: a.quit()),
            log,
        ]
        return widgets


# --------------------------------------------------------------------------- #
# validation
# --------------------------------------------------------------------------- #
def validate(field_id, value):
    """The problem with ``value`` for the field ``field_id`` as a message
    (from the string table), or "" when there is none."""
    value = str(value)
    if field_id == "cluster.host":
        if not value.strip():
            return i18n.t("demo.forms.err.required")
        if " " in value.strip():
            return i18n.t("demo.forms.err.spaces")
    elif field_id == "cluster.port":
        if not value.strip().isdigit():
            return i18n.t("demo.forms.err.number")
        if not 1 <= int(value) <= 65535:
            return i18n.t("demo.forms.err.range", lo=1, hi=65535)
    elif field_id == "cluster.pass":
        if not value:
            return i18n.t("demo.forms.err.required")
        if len(value) < 8:
            return i18n.t("demo.forms.err.short", n=8)
    return ""


# --------------------------------------------------------------------------- #
# the JSON view
# --------------------------------------------------------------------------- #
_TOKEN = re.compile(r'"(?:[^"\\]|\\.)*"(?P<key>\s*:)?|-?\d+(?:\.\d+)?|true|false|null')


def spec_lines(specs):
    """``specs`` as indented JSON, each line with colour tags: keys in the
    accent colour, strings green, numbers and constants in the warning one."""
    out = []
    for line in json.dumps(specs, indent=2, ensure_ascii=False, default=list).split("\n"):
        parts, at = [], 0
        for m in _TOKEN.finditer(line):
            parts.append(markup.escape(line[at:m.start()]))
            text = m.group(0)
            if m.group("key"):
                name = text[:text.rindex(":")]
                parts.append("[accent]%s[-]:" % markup.escape(name))
            elif text.startswith('"'):
                parts.append("[success]%s[-]" % markup.escape(text))
            else:
                parts.append("[warning]%s[-]" % text)
            at = m.end()
        parts.append(markup.escape(line[at:]))
        out.append(keep_indent("".join(parts)))
    return out


def _plain(spec):
    """Tuples to lists, so a Python-built spec compares to a JSON one."""
    return json.loads(json.dumps(spec, default=list))


def compare(built, loaded):
    """``(same, detail)``: do the two widget lists match in kind, place and
    every property but the names and the callbacks?"""
    if len(built) != len(loaded):
        return False, "%d / %d" % (len(built), len(loaded))
    for a, b in zip(built, loaded):
        if (a.kind, a.x, a.y, a.w, a.h) != (b.kind, b.x, b.y, b.w, b.h):
            return False, a.kind
        da, db = _plain(a.to_spec()), _plain(b.to_spec())
        da.pop("name", None)
        db.pop("name", None)
        if da != db:
            return False, a.kind
    return True, ""


# --------------------------------------------------------------------------- #
# the shared layout
# --------------------------------------------------------------------------- #
def arrange(widgets, caption):
    """The eleven form widgets (in ``FormPage`` / JSON order) in one
    responsive ``Grid`` under a ``caption`` row: the panel with the field
    rows inside it, the help pane beside it, the buttons, the log."""
    panel, rows, help_pane = widgets[0], widgets[1:6], widgets[6]
    label, test, quit_, log = widgets[7], widgets[8], widgets[9], widgets[10]
    fields = Grid(columns=["1fr"], rows=[1] * 5, children=list(rows),
                  variants=[(0, 9, {"rows": [1] * 9,
                                    "cells": [[0, 0], [2, 0], [4, 0], [6, 0], [8, 0]]})])
    form = Framed(panel, fields)
    buttons = Flex(children=[label, test, quit_], sizes=[10, "auto", "auto"], gap=1)
    return Grid(fill=True, pad=(0, 1), gap=(0, 1), columns=["1fr", 28],
                rows=[1, 7, 1, "1fr"],
                children=[caption, form, help_pane, buttons, log],
                cells=[[0, 0, 1, 2], [1, 0], [1, 1], [2, 0, 1, 2], [3, 0, 1, 2]],
                variants=[(0, 23, {"rows": [1, 11, 1, "1fr"]}),
                          (96, 0, {"columns": ["1fr", 34]}),
                          (96, 23, {"columns": ["1fr", 34], "rows": [1, 11, 1, "1fr"]}),
                          # wide: the rows stop growing, the help takes the rest
                          (120, 0, {"columns": [76, "1fr"]}),
                          (120, 23, {"columns": [76, "1fr"], "rows": [1, 11, 1, "1fr"]})])


# --------------------------------------------------------------------------- #
# the tracked form
# --------------------------------------------------------------------------- #
#: The tracked form's saved values to begin with: widget name -> value.
PROFILE = {"profile.name": "Ada Lovelace", "profile.email": "ada@example.org",
           "profile.admin": "false", "profile.role": "editor",
           "profile.level": 3, "profile.notes": ""}


def tracked_widgets(values):
    """The tracked form's widgets, named, holding ``values``:
    ``(account_rows, level, notes)``."""
    t = i18n.t
    rows = [
        FieldRow(0, 0, "profile.name", t("demo.forms.tracked.name"), {"kind": "text"},
                 values["profile.name"], label_w=16),
        FieldRow(0, 0, "profile.email", t("demo.forms.tracked.email"), {"kind": "text"},
                 values["profile.email"], label_w=16),
        FieldRow(0, 0, "profile.admin", t("demo.forms.tracked.admin"), {"kind": "bool"},
                 values["profile.admin"], label_w=16),
        FieldRow(0, 0, "profile.role", t("demo.forms.tracked.role"),
                 {"kind": "enum", "choices": ("viewer", "editor", "owner")},
                 values["profile.role"], label_w=16),
    ]
    for r in rows:
        r.name = r.field_id
    level = Slider(0, 0, value=values["profile.level"], lo=0, hi=10, w=24, unit="")
    level.name = "profile.level"
    notes = TextArea(0, 0, 40, 4, text=values["profile.notes"])
    notes.name = "profile.notes"
    return rows, level, notes


def field_value(w):
    """What the tracked form keeps of a widget: a row's text value, the
    slider's number, the notes' text."""
    if isinstance(w, FieldRow):
        return w.value
    if isinstance(w, Slider):
        return w.value
    return w.text


# --------------------------------------------------------------------------- #
class FormsPage(DemoPage):
    """The forms page; see the module text."""

    title = "@demo.forms.title"
    help = "@demo.forms.help"
    min_size = (64, 20)
    tick_interval = 0.2

    app = None
    tabs = verdict = None
    forms = None        # "coded" / "json" -> {"rows": [...], "log": StatusLog}
    tracker = tracked = tracked_status = tracked_save = tracked_revert = None

    # ---- the page -----------------------------------------------------------
    def content(self, app):
        self.app = app
        t = i18n.t
        self.forms = {}
        coded = FormPage().build(app)
        loaded = Page.from_spec(SPEC_PATH, actions=self.actions("json")).build(app)
        same, detail = compare(FormPage().build(app), Page.from_spec(
            SPEC_PATH, actions=ACTIONS).build(app))
        self.same = same
        self.wire("coded", coded)
        self.wire("json", loaded)
        coded_caption = Line(t("demo.forms.caption.coded"), role="textDim")
        if same:
            verdict = t("demo.forms.same", n=len(loaded))
            self.verdict = Line("[success]✓[-] [textDim]%s[-]" % markup.escape(verdict))
        else:
            verdict = t("demo.forms.differs", what=detail)
            self.verdict = Line("[danger]✗[-] [textDim]%s[-]" % markup.escape(verdict))
        json_caption = Flex(children=[
            Line("[textDim]Page.from_spec(SPEC_PATH, actions=...)[-]"),
            self.verdict], sizes=["1fr", "1fr"], gap=2)
        self.coded = coded
        self.spec_view = view = TextView(0, 0, 20, 5, title=t("demo.forms.spec.title"),
                                         wrap=False, markup="tags")
        self._spec = None
        self.refresh_spec()
        view.tooltip = t("demo.forms.tip.spec")
        spec_tab = Flex(orientation="v", fill=True, pad=(0, 1), children=[
            Line(t("demo.forms.caption.spec"), role="textDim"), view], sizes=[1, "1fr"])
        self.tabs = Tabs(0, 0, 40, 10, pages=[
            (t("demo.forms.tab.coded"), [arrange(coded, coded_caption)]),
            (t("demo.forms.tab.json"), [arrange(loaded, json_caption)]),
            (t("demo.forms.tab.spec"), [spec_tab]),
            (t("demo.forms.tab.tracked"), [self.tracked_tab(app)])],
            sel=self.state.get("tab", 0), on_change=self._tab)
        self.tabs.tooltip = t("demo.forms.tip.tabs")
        return [Backdrop(), Flex(orientation="v", fill=True, children=[self.tabs])]

    def _tab(self, index, app):
        self.state["tab"] = index

    # ---- the tracked form ---------------------------------------------------
    def tracked_tab(self, app):
        """A form over a nested ``Tabs`` / ``Flex`` / ``FieldRow`` tree with
        one ``ChangeTracker`` over all of it; the saved and the current
        values survive a remount."""
        t = i18n.t
        st = self.state.setdefault("tracked", {"saved": dict(PROFILE), "now": {}})
        rows, level, notes = tracked_widgets(st["saved"])
        self.tracked = rows + [level, notes]
        account = Flex(orientation="v", fill=True, pad=(1, 1), gap=1,
                       children=list(rows), sizes=[1, 1, 1, 1])
        more = Flex(orientation="v", fill=True, pad=(1, 1), children=[
            Line(t("demo.forms.tracked.level"), role="label"), level,
            Line(t("demo.forms.tracked.notes"), role="label"), notes],
            sizes=[1, 1, 1, "1fr"])
        inner = Tabs(0, 0, 40, 8, pages=[(t("demo.forms.tracked.tab.account"), [account]),
                                         (t("demo.forms.tracked.tab.more"), [more])])
        self.tracked_status = Line("", role="textDim")
        save = Button(0, 0, t("demo.forms.tracked.save"), "primary", self.save_tracked)
        revert = Button(0, 0, t("demo.forms.tracked.revert"), on_activate=self.revert_tracked)
        self.tracked_save, self.tracked_revert = save, revert
        bar = Flex(children=[save, revert, self.tracked_status],
                   sizes=["auto", "auto", "1fr"], gap=2)
        form = Flex(orientation="v", fill=True, pad=(0, 1), children=[
            Line(t("demo.forms.caption.tracked"), role="textDim"), inner, bar],
            sizes=[1, "1fr", 1])
        self.tracker = ChangeTracker(form, app, on_dirty=lambda d: self.show_tracked())
        form.on("changed", lambda msg, a: self.show_tracked())
        # what was typed before a remount: changes against the saved values
        # (the form is not on the page yet, so no Changed reaches it: check)
        for w in self.tracked:
            if w.name in st["now"]:
                self._put(w, st["now"][w.name])
        self.tracker.check()
        self.show_tracked()
        return form

    @staticmethod
    def _put(w, value):
        if isinstance(w, FieldRow):
            w.value = value
        elif isinstance(w, Slider):
            w.value = value
        else:
            w.text = value

    def show_tracked(self):
        """The status line: how many values differ from the last save, and
        which (also called on every change, so the list stays current)."""
        if self.tracker is None:
            return
        changed = self.tracker.changed_fields()
        names = []
        for f in changed:
            if f.name and f.name not in names:
                names.append(f.name)
        if names:
            text = i18n.plural("demo.forms.tracked.dirty", len(names),
                               fields=", ".join(n.split(".")[-1] for n in names))
            self.tracked_status.set_text("[warning]●[-] [text]%s[-]" % markup.escape(text))
        else:
            self.tracked_status.set_text("[success]✓[-] [textDim]%s[-]"
                                         % markup.escape(i18n.t("demo.forms.tracked.clean")))
        self.state.setdefault("tracked", {"saved": dict(PROFILE), "now": {}})["now"] = {
            w.name: field_value(w) for w in self.tracked}

    def save_tracked(self, app=None):
        """Save: the current values become the saved ones."""
        st = self.state["tracked"]
        st["saved"] = {w.name: field_value(w) for w in self.tracked}
        self.tracker.reset()
        self.show_tracked()

    def revert_tracked(self, app=None):
        """Revert: the saved values back into the form."""
        self.tracker.revert()
        self.show_tracked()

    def actions(self, which):
        """The JSON's three action names, bound to this page's form
        ``which``: Test validates, Quit asks first."""
        return {"help.provider": help_provider,
                "form.test": lambda a: self.check(which, a),
                "app.quit": self.quit}

    def wire(self, which, widgets):
        """Keep the rows and the log of one form; put back what was typed
        and logged before a remount; bind Test and Quit."""
        rows = [w for w in widgets if isinstance(w, FieldRow)]
        log = widgets[-1]
        widgets[8].on_activate = lambda a: self.check(which, a)
        widgets[9].on_activate = self.quit
        saved = self.state.setdefault(which, {"values": {}, "log": [], "errors": {}})
        for row in rows:
            if row.field_id in saved["values"]:
                row.value = saved["values"][row.field_id]
            if saved["errors"].get(row.field_id):
                row.set_error(saved["errors"][row.field_id])
        log.append("info", i18n.t("demo.forms.log.start"))
        for role, text in saved["log"]:
            log.append(role, text)
        self.forms[which] = {"rows": rows, "log": log, "saved": saved}

    def say(self, which, role, text):
        form = self.forms[which]
        form["log"].append(role, text)
        form["saved"]["log"].append((role, text))
        del form["saved"]["log"][:-100]

    # ---- actions ------------------------------------------------------------
    def check(self, which, app=None):
        """Test: validate every row, log the values and the problems.
        Returns the number of problems."""
        form = self.forms[which]
        bad = 0
        for row in form["rows"]:
            err = validate(row.field_id, row.value)
            row.set_error(err)
            form["saved"]["errors"][row.field_id] = err
            shown = "•" * len(row.value) if row.spec.get("kind") == "secret" else row.value
            if err:
                bad += 1
                self.say(which, "error", i18n.t("demo.forms.log.bad", field=row.field_id,
                                                problem=err))
            else:
                self.say(which, "info", "%s = %s" % (row.field_id,
                                                     shown or i18n.t("demo.forms.blank")))
        if bad:
            self.say(which, "warn", i18n.plural("demo.forms.log.problems", bad))
        else:
            self.say(which, "ok", i18n.t("demo.forms.log.ok"))
        return bad

    def quit(self, app):
        if app.confirm(i18n.t("demo.forms.quit.title"), i18n.t("demo.forms.quit.text")):
            app.quit()

    def refresh_spec(self):
        """Write the coded form's ``to_spec()`` into the JSON view when it
        changed (a value typed, a row marked), keeping the scroll position."""
        specs = [w.to_spec() for w in self.coded]
        text = json.dumps(specs, default=list)
        if text == self._spec:
            return False
        self._spec = text
        view = self.spec_view
        top = view.top
        view.set_lines(spec_lines(specs))
        view.top = top
        return True

    # ---- time ---------------------------------------------------------------
    def tick(self, app, now):
        """Remember the values; clear a marked row once it is put right;
        keep the JSON view live."""
        changed = False
        if self.forms is not None:
            changed = self.refresh_spec()
        for which, form in (self.forms or {}).items():
            saved = form["saved"]
            for row in form["rows"]:
                saved["values"][row.field_id] = row.value
                if row.error and not validate(row.field_id, row.value):
                    row.clear_error()
                    saved["errors"][row.field_id] = ""
                    self.say(which, "ok", i18n.t("demo.forms.log.fixed", field=row.field_id))
                    changed = True
        return None if changed else False


PAGE = PageInfo("forms", order=50, title="@demo.forms.title", blurb="@demo.forms.blurb",
                factory=FormsPage, tags=("fieldrow", "helppane", "statuslog", "validation",
                                         "spec", "json", "to_spec", "from_spec"))
