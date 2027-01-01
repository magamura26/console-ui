"""
inputs.py: every input widget, labelled, with a live mirror of its value.

Two groups on the left: text (``TextInput``, ``PasswordInput``,
``SearchInput``, ``ComboBox``, ``MaskedInput``, ``TextArea``) and numbers,
dates and times (``SpinBox``, ``NumberInput``, ``Slider``, ``DatePicker``,
``TimePicker``). ``NumberInput`` is the library's other name for
``SpinBox``; here it carries a float step and a format pattern.
On the right a ``KeyValue`` mirrors every current value; ``tick`` refreshes
it, names the widget that changed last, and copies the values into
``self.state`` so a remount (a language switch) builds the widgets with
what was typed.

On entry the date field types a date by itself, one key a tick, and leaves
it: the short text that was typed is written out in the form of the language,
and the log says how to pick one instead. The first key or click of the
visitor in the field ends that.

Polling in ``tick`` is deliberate: ``Slider`` and ``TimePicker`` have no
change callback, and a plain ``TextInput`` calls ``on_change`` only for a
paste. One read per tick covers them all the same way.
"""
import datetime
import re

from console_ui import i18n
from console_ui.calendar_model import write_date
from console_ui.widgets import DatePicker, Label, Slider, TextInput
from console_ui.widgets_data import KeyValue
from console_ui.widgets_ext import SearchInput
from console_ui.widgets_input import (ComboBox, MaskedInput, NumberInput, PasswordInput,
                                      SpinBox, TextArea, TimePicker)
from console_ui.forms import StatusLog
from console_ui.widgets_layout import Flex, Grid

from demo.kit.page import DemoPage
from demo.kit.widgets import Backdrop, Line
from demo.registry import PageInfo

__all__ = ["InputsPage", "PAGE", "FIELDS"]

#: The mirror's rows, top to bottom: (key, widget class name).
FIELDS = (("text", "TextInput"), ("password", "PasswordInput"), ("search", "SearchInput"),
          ("combo", "ComboBox"), ("masked", "MaskedInput"), ("area", "TextArea"),
          ("spin", "SpinBox"), ("number", "NumberInput"), ("slider", "Slider"),
          ("date", "DatePicker"), ("time", "TimePicker"))

#: Options of the ComboBox: what an autocomplete is for.
CITIES = ("Amsterdam", "Berlin", "Budapest", "Copenhagen", "Dublin", "Helsinki", "Lisbon",
          "Ljubljana", "Madrid", "Oslo", "Paris", "Prague", "Reykjavik", "Rome", "Vienna")

#: Width of the mirror column.
MIRROR_W = 40
#: Lines of the change log kept in the page state.
LOG_KEEP = 60

#: First values. Fixed, so a static build draws the same frame every run.
START = {"text": "Ada Lovelace", "password": "hunter22", "search": "", "combo": "Bud",
         "masked": "192.168.100.254", "area": "", "spin": 8089, "number": 2.5,
         "slider": 42,
         "date": "2026-12-06", "time": "09:30:00"}
#: The date the field types on entry, and the ticks before its first key.
TYPED = datetime.date(2027, 1, 5)
WAIT = 6


class InputsPage(DemoPage):
    """The input widgets; see the module text."""

    title = "@demo.inputs.title"
    help = "@demo.inputs.help"
    min_size = (64, 20)
    tick_interval = 0.1

    app = None
    w = None            # key -> widget
    mirror = last = None

    def values(self):
        """The values the widgets are built with: what was there at the last
        tick, else the first ones."""
        st = self.state.setdefault("values", dict(START))
        if "area" not in self.state:
            self.state["area"] = i18n.t("demo.inputs.area.text")
        st["area"] = self.state["area"]
        return st

    # ---- the page -----------------------------------------------------------
    def content(self, app):
        self.app = app
        t = i18n.t
        v = self.values()
        w = self.w = {}
        w["text"] = TextInput(0, 0, w=24, value=v["text"], placeholder=t("demo.inputs.text.hint"))
        w["password"] = PasswordInput(0, 0, w=24, value=v["password"])
        w["search"] = SearchInput(0, 0, w=24, value=v["search"],
                                  placeholder=t("demo.inputs.search.hint"))
        w["combo"] = ComboBox(0, 0, w=24, options=list(CITIES), value=v["combo"])
        w["masked"] = MaskedInput(0, 0, mask="999.999.999.999", value=v["masked"])
        w["area"] = TextArea(0, 0, w=30, h=3, text=v["area"], wrap=True)
        w["spin"] = SpinBox(0, 0, w=12, value=v["spin"], lo=1, hi=65535)
        w["number"] = NumberInput(0, 0, w=12, value=v["number"], lo=0, hi=10, step=0.25,
                                  fmt="{:.2f}")
        w["slider"] = Slider(0, 0, value=v["slider"], w=24)
        w["date"] = DatePicker(0, 0, w=16, date=datetime.date.fromisoformat(v["date"]))
        w["time"] = TimePicker(0, 0, value=datetime.time.fromisoformat(v["time"]), seconds=True)
        for key, widget in w.items():
            widget.tooltip = t("demo.inputs.tip." + key)
        # a plain TextInput has no on_change of its own: assigned, not passed
        w["text"].on_change = lambda value, app: self.refresh()

        def label(name):
            return Label(0, 0, name, role="label")

        def group(title, keys, rows):
            kids, cells = [], []
            for r, key in enumerate(keys):
                kids += [label(dict(FIELDS)[key]), w[key]]
                cells += [[r, 0], [r, 1]]
            return Grid(frame="box", title=title, pad=(0, 1), gap=(0, 2),
                        columns=[13, "1fr"], rows=rows, children=kids, cells=cells)

        text = group(t("demo.inputs.group.text"),
                     ("text", "password", "search", "combo", "masked", "area"),
                     [1, 1, 1, 1, 1, 4])
        numbers = group(t("demo.inputs.group.numbers"),
                        ("spin", "number", "slider", "date", "time"), [1, 1, 1, 1, 1])
        self.mirror = KeyValue(0, 0, 30, pairs=self.pairs())
        self.last = Line(role="accent")
        mirror = Flex(orientation="v", frame="box", title=t("demo.inputs.mirror"), pad=(0, 1),
                      children=[self.mirror, Line(""), self.last,
                                Line(t("demo.inputs.mirror.note"), role="textMuted")],
                      sizes=["auto", 1, 1, 1])
        self.log = StatusLog(0, 0, 30, 4, title=t("demo.inputs.log"))
        for role, line in self.state.get("events", ()):
            self.log.append(role, line)
        self._seen = self.read()
        self._changed = self.state.get("changed")
        self.show_last()
        root = Grid(fill=True, pad=(0, 1), gap=(0, 1),
                    columns=["1fr", MIRROR_W], rows=["auto", "auto", "1fr"],
                    children=[text, numbers, self.log, mirror],
                    cells=[[0, 0], [1, 0], [2, 0], [0, 1, 3, 1]],
                    variants=[(120, 0, {"columns": ["1fr", "1fr", MIRROR_W + 4],
                                        "rows": ["auto", "1fr"],
                                        "cells": [[0, 0], [0, 1], [1, 0, 1, 2], [0, 2, 2, 1]]})])
        return [Backdrop(), root]

    # ---- the date that types itself -------------------------------------------
    _keys = None        # the keys still to come, None when there are none

    def enter(self, app):
        if app.live and not self.state.get("typed"):
            self.state["typed"] = True
            # as somebody types it: "5.1.2027" for 05.01.2027
            text = re.sub(r"\b0| ", "", write_date(TYPED, i18n.t("fmt.date"))).rstrip(".")
            self._wait, self._stands = WAIT, self.w["date"].text
            self._keys = [None] + list(text)        # None: empty the field

    def leave(self, app):
        self._keys = None
        return True

    def type_on(self, app):
        """The next key, unless the visitor has the field."""
        field = self.w["date"]
        if field.text != self._stands or app.focused() is field:
            self._keys = None
            return
        if self._wait:
            self._wait -= 1
            return
        if self._keys:
            key = self._keys.pop(0)
            if key is None:
                field.text = ""
            else:
                field.on_key(key, app)
            self._stands = field.text
            return
        self._keys, typed = None, field.text
        field.commit(app)
        self.log.append("accent", i18n.t("demo.inputs.date.typed", text=typed, date=field.text))

    # ---- reading the widgets ------------------------------------------------
    def read(self):
        """Every widget's raw value, by key."""
        w = self.w
        return {"text": w["text"].value, "password": w["password"].value,
                "revealed": w["password"].revealed, "search": w["search"].value,
                "combo": w["combo"].value, "masked": w["masked"].value,
                "area": w["area"].text, "spin": w["spin"].value, "number": w["number"].value,
                "slider": w["slider"].value, "date": w["date"].value or "",
                "time": w["time"].value.isoformat()}

    def shown(self, key, raw):
        """How the mirror prints one value."""
        t = i18n.t
        w = self.w
        if key in ("text", "search", "combo") and not raw.get(key):
            return t("demo.inputs.empty")
        if key in ("text", "search"):
            return '"%s"' % raw[key]
        if key == "password":
            n = len(raw[key])
            if raw["revealed"]:
                return t("demo.inputs.password.shown", value=raw[key], n=n)
            return t("demo.inputs.password.hidden", dots="•" * min(n, 8), n=n)
        if key == "combo":
            return i18n.plural("demo.inputs.combo", len(w["combo"].matches()), value=raw[key])
        if key == "masked":
            done = w["masked"].is_complete()
            return t("demo.inputs.masked.done" if done else "demo.inputs.masked.part",
                     value=raw[key])
        if key == "area":
            text = raw[key]
            return t("demo.inputs.area", lines=len(text.split("\n")), chars=len(text))
        if key == "slider":
            return "%d%s" % (raw[key], w["slider"].unit)
        if key == "date":
            if not raw[key]:
                return t("demo.inputs.empty")
            return "%s · %s" % (raw[key], w["date"].date.strftime("%A"))
        if key == "time":
            return w["time"].text
        if key == "number":
            return w["number"].fmt.format(raw[key])
        return str(raw[key])

    def pairs(self, raw=None):
        raw = raw or self.read()
        return [(name, self.shown(key, raw)) for key, name in FIELDS]

    def show_last(self):
        key = self._changed
        if key is None:
            self.last.set_text(i18n.t("demo.inputs.last.none"))
        else:
            self.last.set_text(i18n.t("demo.inputs.last", name=dict(FIELDS)[key]))

    def refresh(self):
        """Read every widget; update the mirror, the "last edit" line and the
        state. Returns the keys that changed since the last call."""
        if self.w is None:
            return []
        raw = self.read()
        seen = self._seen or {}
        changed = [k for k, _n in FIELDS if raw.get(k) != seen.get(k)]
        if raw.get("revealed") != seen.get("revealed"):
            changed.append("password")
        self._seen = raw
        pairs = self.pairs(raw)
        if changed:
            self._changed = changed[-1]
            self.state["changed"] = self._changed
            shown = dict(pairs)
            events = self.state.setdefault("events", [])
            for key in dict.fromkeys(changed):
                name = dict(FIELDS)[key]
                line = i18n.t("demo.inputs.log.line", n="%3d" % (len(events) + 1), name=name,
                              value=shown[name])
                events.append(("info", line))
                self.log.append("info", line)
            del events[:-LOG_KEEP]
        if pairs != self.mirror.pairs:
            self.mirror.pairs = pairs
        self.show_last()
        st = self.values()
        for key in START:
            if key == "area" or (key == "date" and not raw["date"]):
                continue
            st[key] = raw[key]
        self.state["area"] = raw["area"]
        return changed

    def tick(self, app, now):
        if self._keys is not None:
            self.type_on(app)
        if self.refresh() and self.app is not None:
            self.app.invalidate()
        return False            # a change is in the invalidate() above


PAGE = PageInfo("inputs", order=30, title="@demo.inputs.title", blurb="@demo.inputs.blurb",
                factory=InputsPage, tags=("textinput", "password", "masked", "spinbox",
                                          "numberinput", "slider", "textarea", "search", "date", "time",
                                          "combobox", "keyvalue"))
