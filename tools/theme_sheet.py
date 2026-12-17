#!/usr/bin/env python3
"""
theme_sheet.py - every bundled theme, without and with its "parts", side by side.

    python tools/theme_sheet.py [OUTFILE]
        (default: docs/appearance-review/parts-sheet/index.html)

Draws one fixed screen headless in every theme of ``themes.ordered()``: the
menu bar with an open menu, a list in a side panel, tabs, a table with its
head and zebra rows, a dialog over the page and the key row. Each theme is
drawn twice, once as a plain dict of its roles (the theme without its parts)
and once as it ships, and both frames go into one self-contained HTML file:
inline SVG made by ``tools/webexport.py`` (``grab``, ``to_svg``), no script
and nothing loaded from elsewhere. Beside each pair: the contrast of the menu
bar, the key row and the table head against the page, before and after, and
the theme's "parts" object.

Stdlib only, like the rest of the repo.
"""
import html
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, REPO)

import webexport  # noqa: E402  (stubs termios on Windows, as the tests do)
from console_ui import App, i18n  # noqa: E402
from console_ui import themes  # noqa: E402
from console_ui.themes import THEMES, contrast, part  # noqa: E402
from console_ui.widgets import ListBox, Table  # noqa: E402
from console_ui.widgets_layout import Tabs  # noqa: E402

COLS, ROWS = 80, 24
DEFAULT_OUT = os.path.join(REPO, "docs", "appearance-review", "parts-sheet", "index.html")

#: (label, part, slot) of the numbers beside each pair.
MEASURED = (("menu bar", "menubar", "bg"), ("key row", "hotkeybar", "bg"),
            ("status bar", "statusbar", "bg"), ("table head", "tableHead", "bg"))


def _menus():
    file_items = [
        {"label": "&Open", "hint": "Ctrl+O", "action": None},
        {"label": "&Save", "hint": "Ctrl+S", "action": None},
        {"sep": True},
        {"label": "&Print", "hint": "Ctrl+P", "disabled": True, "action": None},
        {"label": "E&xit", "action": None},
    ]
    return [("&File", file_items), ("&Edit", [{"label": "&Copy", "action": None}]),
            ("&View", [{"label": "&Zoom", "action": None}])]


def _page(app):
    nodes = ["idx01", "idx02", "idx03", "sh01", "sh02", "sh03", "cm01", "lb01", "lb02"]
    side = ListBox(0, 1, nodes, sel=3, w=20, h=22)
    cols = [{"title": "Node", "w": 10}, {"title": "Role", "w": 14},
            {"title": "CPU", "w": 5, "align": "right"}, {"title": "State", "w": 10}]
    rows = [["idx01", "indexer", 41, "running"], ["idx02", "indexer", 38, "running"],
            ["idx03", "indexer", 12, "stopped"], ["sh01", "search head", 22, "running"],
            ["sh02", "search head", 19, "running"], ["sh03", "search head", 7, "running"],
            ["cm01", "manager", 3, "running"], ["lb01", "load balancer", 2, "running"],
            ["lb02", "load balancer", 1, "standby"], ["ds01", "deployment", 4, "running"],
            ["mc01", "monitoring", 6, "running"], ["hf01", "forwarder", 15, "running"],
            ["hf02", "forwarder", 14, "running"], ["sc01", "syslog", 9, "running"],
            ["sc02", "syslog", 8, "running"], ["gs01", "control", 1, "running"]]
    table = Table(21, 2, cols, rows, w=58, h=20, footer="16 nodes")
    table.sort_col, table.sel = 2, 2
    tabs = Tabs(20, 1, 60, 22, pages=[("Nodes", [table]), ("Ports", []), ("Log", [])])
    app.add(side)
    app.add(tabs)
    app.focus_idx = app.focus_list.index(table) if table in app.focus_list else 0


def frame(theme_key):
    """The resolved cells (``webexport.grab``) of the fixed screen under
    ``theme_key``: the page, a message box over it and the File menu open."""
    app = App(cols=COLS, rows=ROWS, theme=theme_key, system_menu=False)
    app.intro = None
    app.chrome = "hotkeys"
    app.hotkeys = [("F1", "Help"), ("F2", "Save"), ("F5", "Refresh"), ("F10", "Menu"),
                   ("Esc", "Quit")]
    app.menubar = _menus()
    _page(app)
    with webexport._quiet():
        app.repaint()                   # lays the menu labels out
    draws, got = [], []

    def modal(handle, draw, **_kw):
        draws.append(draw)
        if len(draws) < 2:
            return None
        prev = app.overlay

        def both(scr):
            for d in draws:
                d(scr)
        app.overlay = both
        try:
            got.append(webexport.grab(app))
        finally:
            app.overlay = prev
        return None

    app.modal = modal
    try:
        with webexport._quiet():
            app.message_box("warning", "Restart", ["Restart 3 indexers now?",
                                                   "Searches will pause."], ("OK", "Cancel"))
            app.open_menubar(0)
    finally:
        del app.modal
    return got[0]


def _hex(pal, value):
    return pal.get(value, value)


def numbers(pal):
    w = pal["winBg"]
    out = []
    for label, name, slot in MEASURED:
        before = _hex(pal, themes.PARTS[name][slot])
        after = _hex(pal, part(pal, name, slot))
        out.append((label, contrast(before, w), contrast(after, w), after))
    return out


_CSS = """
body{margin:16px;background:#202024;color:#e8e8e8;font:14px/1.4 system-ui,sans-serif}
h1{font-size:20px;margin:0 0 4px}
p.lead{margin:0 0 18px;color:#b8b8b8;max-width:70em}
section{margin:0 0 28px;padding:12px;border:1px solid #3a3a40;border-radius:6px}
h2{font-size:16px;margin:0 0 8px}
.pair{display:flex;gap:12px;flex-wrap:wrap}
figure{margin:0}
figcaption{font-size:12px;color:#b8b8b8;margin:0 0 4px}
svg{display:block;max-width:100%;height:auto}
table{border-collapse:collapse;margin:8px 0 4px;font-size:13px}
td,th{padding:2px 10px 2px 0;text-align:left}
td.n{text-align:right;font-variant-numeric:tabular-nums}
pre{margin:6px 0 0;font-size:12px;color:#c8c8c8;white-space:pre-wrap}
"""


def page(rows):
    out = ["<!DOCTYPE html>", '<html lang="en"><head><meta charset="utf-8">',
           "<title>Theme parts: before and after</title>",
           "<style>%s</style></head><body>" % _CSS,
           "<h1>Theme parts: every bundled theme, before and after</h1>",
           '<p class="lead">Left: the theme without its "parts" (the roles only, as '
           "before). Right: the theme as it ships. The numbers are the WCAG contrast of "
           "each piece against the page (winBg). Rules: a bar at least 1.5, the table head "
           "at least 1.25 against both row colours, text on a part at least 4.5, muted text "
           "at least 3.0.</p>"]
    for key, name, light, plain_svg, parts_svg, nums, parts in rows:
        out.append("<section><h2>%s <small>(%s, %s)</small></h2>"
                   % (html.escape(name), html.escape(key), "light" if light else "dark"))
        out.append('<div class="pair"><figure><figcaption>without parts</figcaption>%s'
                   '</figure><figure><figcaption>with parts</figcaption>%s</figure></div>'
                   % (plain_svg, parts_svg))
        out.append("<table><tr><th>piece</th><th>before</th><th>after</th><th>colour</th></tr>")
        for label, before, after, colour in nums:
            out.append('<tr><td>%s</td><td class="n">%.2f</td><td class="n">%.2f</td>'
                       '<td><span style="display:inline-block;width:1em;height:1em;'
                       'vertical-align:middle;border:1px solid #888;background:%s"></span> '
                       "%s</td></tr>" % (label, before, after, colour, colour))
        out.append("</table><pre>%s</pre></section>"
                   % html.escape(json.dumps({"parts": parts}, indent=1)))
    out.append("</body></html>\n")
    return "\n".join(out)


def main(argv):
    out = os.path.abspath(argv[0]) if argv else DEFAULT_OUT
    i18n.reset()
    rows = []
    for key in themes.ordered():
        pal = THEMES[key]
        plain_key = "_sheet_plain"
        THEMES[plain_key] = dict(pal)          # the roles only: no parts
        try:
            plain = frame(plain_key)
        finally:
            del THEMES[plain_key]
        shipped = frame(key)
        name = pal["name"]
        rows.append((key, name, themes.is_light(pal),
                     webexport.to_svg(plain, name + " without parts"),
                     webexport.to_svg(shipped, name + " with parts"),
                     numbers(pal), getattr(pal, "parts", None) or {}))
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(page(rows))
    print("wrote %d themes to %s" % (len(rows), out))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
