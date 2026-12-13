#!/usr/bin/env python3
"""
fixture_app.py — the small, stable app the tests drive (the former root
demo.py, kept as a fixture). Kitchen-sink page that mirrors the HTML control
library: buttons, checks, radios, toggles, badges, inputs, selects, list boxes,
sliders, progress bars, a sortable table, a menu bar with live theme switching,
and modal dialogs.

Run:   python3 tests/fixture_app.py
Keys:  Tab move · arrows adjust · Enter activate · F10 menu · Ctrl+Q quit
Needs a terminal at least ~100 cols x 34 rows, truecolor enabled.
"""
import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from console_ui import App
from console_ui.menus import theme_menu
from console_ui.widgets import (
    Panel, Label, Button, Checkbox, RadioGroup, Toggle, Badge,
    TextInput, Select, ListBox, Slider, ProgressBar, Table,
)


def status_role(v, row):
    return {"running": "success", "degraded": "warning"}.get(v, "danger")


def build():
    app = App(theme="syard", title="Syard Console")
    app.intro_duration = 1
    app.intro = "windows"      # first-frame reveal: desktop dissolves, windows curtain down
    app.intro_fade = True      # ...and fade in from the terminal's background colour first

    app.menubar = [
        ("&File", [
            {"label": "&New Cluster…", "hint": "^N", "action": lambda a: a.flash("New cluster template")},
            {"label": "&Open…", "hint": "^O", "action": lambda a: a.flash("Open…")},
            {"label": "&Save", "hint": "^S", "action": lambda a: a.message_box("success", "Saved", ["Configuration written."])},
            {"sep": True},
            {"label": "E&xit", "hint": "^Q", "action": lambda a: a.quit()},
        ]),
        ("&Edit", [
            {"label": "&Copy", "hint": "^C", "action": lambda a: a.flash("Copied")},
            {"label": "&Paste", "hint": "^V", "disabled": True},
        ]),
        ("&Theme", theme_menu()),
        ("&Help", [
            {"label": "&About", "action": lambda a: a.message_box(
                "info", "About", ["Syard Console UI Kit", "Text-mode control framework"])},
        ]),
    ]

    LX, LW, RX, RW = 2, 46, 50, 46

    # ---- Buttons
    app.add(Panel(LX, 2, LW, 6, "Buttons", "accent"))
    app.add(Label(LX + 2, 3, "PRIMARY / DEFAULT / DANGER"))
    app.add(Button(LX + 2, 4, "&Deploy", "primary", lambda a: a.flash("Deploy started")))
    app.add(Button(LX + 13, 4, "&Validate", "default", lambda a: a.flash("Validating…")))
    app.add(Button(LX + 25, 4, "De&stroy", "danger",
                   lambda a: a.message_box("warning", "Confirm Destroy",
                                           ["Delete all 8 VMs and their data?"],
                                           buttons=("Cancel", "Destroy")) == "Destroy" and a.flash("Destroyed")))
    app.add(Button(LX + 2, 6, "Offline", "default", disabled=True))

    # ---- Checks & radios
    app.add(Panel(LX, 9, LW, 6, "Checkboxes & Radio", "info"))
    app.add(Label(LX + 2, 10, "CHECKBOXES"))
    app.add(Checkbox(LX + 2, 11, "&Enable TLS", checked=True))
    app.add(Checkbox(LX + 2, 12, "Auto-&restart splunkd"))
    app.add(Label(LX + 26, 10, "RADIO"))
    app.add(RadioGroup(LX + 26, 11, ["Single site", "Multi-site", "SHC only"], sel=1))

    # ---- Toggles & badges
    app.add(Panel(LX, 16, LW, 5, "Toggles & Badges", "warning"))
    app.add(Label(LX + 2, 17, "SWITCH"))
    app.add(Toggle(LX + 10, 17, on=True))
    app.add(Label(LX + 2, 19, "STATUS"))
    app.add(Badge(LX + 10, 19, "RUNNING", "success", solid=True))
    app.add(Badge(LX + 20, 19, "WARN", "warning"))
    app.add(Badge(LX + 27, 19, "ERROR", "danger"))

    # ---- Text fields
    app.add(Panel(LX, 22, LW, 6, "Text Fields", "accent"))
    app.add(Label(LX + 2, 23, "HOSTNAME"))
    app.add(TextInput(LX + 2, 24, w=26, value="splunk-idx-01"))
    app.add(Label(LX + 2, 26, "PASSWORD"))
    app.add(TextInput(LX + 2, 27, w=26, value="changeme", masked=True))

    # ---- Select / sliders
    app.add(Panel(RX, 2, RW, 7, "Select & Slider", "accent"))
    app.add(Label(RX + 2, 3, "DROPDOWN (Enter)"))
    app.add(Select(RX + 2, 4, ["Indexer", "Search Head", "Cluster Manager",
                               "Deployment Server", "Heavy Forwarder"], w=28))
    app.add(Label(RX + 2, 6, "SLIDER"))
    app.add(Slider(RX + 2, 7, value=70, w=34))

    # ---- Progress
    app.add(Panel(RX, 10, RW, 5, "Progress", "info"))
    app.add(ProgressBar(RX + 2, 11, value=57, w=40))
    app.add(ProgressBar(RX + 2, 12, value=92, w=40, role="success"))
    app.add(ProgressBar(RX + 2, 13, value=28, w=40, role="warning"))

    # ---- List box
    app.add(Panel(RX, 16, RW, 8, "List Box", "warning"))
    app.add(ListBox(RX + 2, 17, ["cm-01", "lm-01", "idx-01", "idx-02", "idx-03",
                                 "sh-01", "sh-02", "hf-01"], sel=2, w=40, h=6))

    # ---- Table
    app.add(Panel(RX, 25, RW, 9, "Data Grid", "accent"))
    app.add(Label(RX + 2, 26, "↑↓ rows · S: sort · click header"))
    app.add(Table(RX + 2, 27,
                  cols=[{"title": "NODE", "w": 9},
                        {"title": "ROLE", "w": 6, "role": "accent"},
                        {"title": "CPU", "w": 5, "align": "right"},
                        {"title": "STATUS", "w": 9, "role": status_role}],
                  rows=[["cm-01", "CM", "12%", "running"], ["idx-01", "IDX", "64%", "running"],
                        ["idx-02", "IDX", "88%", "degraded"], ["idx-03", "IDX", "0%", "down"],
                        ["sh-01", "SH", "41%", "running"], ["sh-02", "SH", "37%", "running"]],
                  w=42, h=6))

    return app


def main():
    ts = shutil.get_terminal_size((100, 38))
    if ts.columns < 98 or ts.lines < 34:
        print("Please resize your terminal to at least 100x34 and re-run "
              "(current: %dx%d)." % (ts.columns, ts.lines))
        return
    build().run()


if __name__ == "__main__":
    main()
