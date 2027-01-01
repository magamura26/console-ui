#!/usr/bin/env python3
"""
webexport.py - render real console_ui demo frames to SVG screenshots.

    python tools/webexport.py [OUTDIR]        (default: webexport/)

Runs the shipped demos headlessly, reads the frame out of the library's own
screen buffer and writes one self-contained SVG per frame to OUTDIR/screens/,
plus OUTDIR/screens/manifest.json. If tools/webexport_page.html exists it is
written to OUTDIR/index.html with the manifest inlined.

Why SVG and not text in a <pre>: every glyph is placed at an exact cell
position, and box-drawing and block characters are drawn as vector shapes, so
frames stay aligned whatever monospace font the viewer has (or lacks).

Stdlib only, like the rest of the repo.
"""
import contextlib
import datetime
import html
import io
import json
import os
import re
import shutil
import sys
import tempfile
import time
import types
import unicodedata
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)
os.chdir(REPO)
try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001 - Windows
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import App, filepicker, i18n, keyboard, places  # noqa: E402
from console_ui import widgets_ext, widgets_input, widgets_data, widgets_layout  # noqa: E402,F401
from console_ui.menus import theme_menu  # noqa: E402
from console_ui.pages import PageManager  # noqa: E402
from console_ui.screen import BOLD, UNDERLINE, ITALIC, REVERSE, DIM  # noqa: E402
from console_ui.screen import SHADE_MARK, resolve_color  # noqa: E402
from console_ui.themes import THEMES, ordered as ordered_themes  # noqa: E402

CW, CH = 9, 18            # cell size in SVG units; glyph advance 0.6em -> 15px font
FONT_PX = 15
FONT = ("'JetBrains Mono','Cascadia Mono','Cascadia Code',Consolas,Menlo,"
        "'DejaVu Sans Mono','Liberation Mono',monospace")


# --------------------------------------------------------------------------- #
# capture                                                                      #
# --------------------------------------------------------------------------- #
def _color(app, v, default):
    p = app.palette
    if isinstance(v, str) and v.startswith(SHADE_MARK):
        return "#%02x%02x%02x" % resolve_color(p, v)
    if isinstance(v, str) and v in p and isinstance(p[v], str):
        return p[v]
    if isinstance(v, str) and v.startswith("#") and len(v) == 7:
        return v
    return default


def _blend(a, b, t):
    ca = [int(a[i:i + 2], 16) for i in (1, 3, 5)]
    cb = [int(b[i:i + 2], 16) for i in (1, 3, 5)]
    return "#%02x%02x%02x" % tuple(round(x + (y - x) * t) for x, y in zip(ca, cb))


@contextlib.contextmanager
def _quiet():
    old = sys.stdout
    sys.stdout = io.StringIO()
    try:
        yield
    finally:
        sys.stdout = old


def grab(app):
    """Paint one frame (stdout swallowed) and return resolved cell data."""
    with _quiet():
        app.repaint()
    scr = app.screen
    cells = []
    for y in range(scr.rows):
        row = []
        for x in range(scr.cols):
            i = scr._i(x, y)
            f = _color(app, scr.fg[i], "#cccccc")
            b = _color(app, scr.bg[i], "#000000")
            at = scr.at[i]
            if at & REVERSE:
                f, b = b, f
            if at & DIM:
                f = _blend(f, b, 0.5)
            row.append((scr.ch[i], f, b, at))
        cells.append(row)
    return {"cols": scr.cols, "rows": scr.rows, "cells": cells}


def grab_modal(app, fn, keys=(), ready=None, limit=10.0):
    """Run a modal ``fn``, grab the frame it shows, then dismiss it. With
    ``ready(frame)`` the first frame for which it is true is grabbed, for a
    dialog that fills in as the disk answers; ``RuntimeError`` when none came
    within ``limit`` seconds."""
    until = time.monotonic() + limit
    box, pending, orig = {}, list(keys), keyboard.pump_input

    def pump(*a, **k):
        if pending:
            return [pending.pop(0)]
        if "f" not in box:
            frame = grab(app)
            if ready is not None and not ready(frame):
                if time.monotonic() > until:
                    raise RuntimeError("webexport: the dialog was not filled in %g s" % limit)
                time.sleep(0.01)
                # not an empty batch: the app would take those for a closed input
                return ["FOCUS_IN"]
            box["f"] = frame
        return ["ESCAPE"]

    keyboard.pump_input = pump
    try:
        with _quiet():
            fn()
    finally:
        keyboard.pump_input = orig
    return box["f"]


# --------------------------------------------------------------------------- #
# box drawing / blocks as vector shapes                                        #
# --------------------------------------------------------------------------- #
_STYLE = {"LIGHT": 1, "SINGLE": 1, "HEAVY": 2, "DOUBLE": 3}
_DIRS = {"UP": ("u",), "DOWN": ("d",), "LEFT": ("l",), "RIGHT": ("r",),
         "VERTICAL": ("u", "d"), "HORIZONTAL": ("l", "r")}
_ARMS_CACHE = {}


def box_arms(ch):
    """{'u'|'d'|'l'|'r': 1 light | 2 heavy | 3 double}, arc flag - or None."""
    if ch in _ARMS_CACHE:
        return _ARMS_CACHE[ch]
    res = None
    o = ord(ch)
    if 0x2500 <= o <= 0x257F:
        try:
            name = unicodedata.name(ch)
        except ValueError:
            name = ""
        if name.startswith("BOX DRAWINGS "):
            words = name[len("BOX DRAWINGS "):].split()
            arc = "ARC" in words
            groups, cur = [], []
            for w in words:
                if w == "AND":
                    groups.append(cur)
                    cur = []
                elif w in _STYLE or w in _DIRS:
                    cur.append(w)
            groups.append(cur)
            styles = [next((_STYLE[w] for w in g if w in _STYLE), None) for g in groups]
            fallback = next((s for s in styles if s), 1)
            arms = {}
            for g, s in zip(groups, styles):
                for w in g:
                    if w in _DIRS:
                        for d in _DIRS[w]:
                            arms[d] = s or fallback
            res = (arms, arc)
    _ARMS_CACHE[ch] = res
    return res


def box_shapes(ch, x0, y0, fg):
    """SVG fragments (list[str]) for a box-drawing cell at pixel (x0, y0)."""
    info = box_arms(ch)
    if not info or not info[0]:
        return None
    arms, arc = info
    cx, cy = x0 + CW / 2.0, y0 + CH / 2.0
    out = []

    def line(xa, ya, xb, yb, w):
        out.append('<path d="M%.2f %.2fL%.2f %.2f" stroke="%s" stroke-width="%.2f"/>'
                   % (xa, ya, xb, yb, fg, w))

    if arc and len(arms) == 2:
        r = 5.0
        v = 1 if "d" in arms else -1
        h = 1 if "r" in arms else -1
        ey = y0 + CH if v == 1 else y0
        ex = x0 + CW if h == 1 else x0
        out.append('<path d="M%.2f %.2fL%.2f %.2fQ%.2f %.2f %.2f %.2fL%.2f %.2f" '
                   'stroke="%s" stroke-width="1.4" fill="none"/>'
                   % (cx, ey, cx, cy + v * r, cx, cy, cx + h * r, cy, ex, cy, fg))
        return out
    OFF = 2.2
    perp = {"l": ("u", "d"), "r": ("u", "d"), "u": ("l", "r"), "d": ("l", "r")}
    opp = {"l": "r", "r": "l", "u": "d", "d": "u"}
    sign = {"l": -1, "r": 1, "u": -1, "d": 1}
    for d, s in arms.items():
        horiz = d in "lr"
        edge_x = x0 if d == "l" else x0 + CW
        edge_y = y0 if d == "u" else y0 + CH
        if s == 3:
            for side in (-1, 1):
                # does a perpendicular arm sit on this side of the line?
                pside = perp[d][0] if side == -1 else perp[d][1]
                inner = pside in arms
                other = perp[d][1] if side == -1 else perp[d][0]
                outer = other in arms
                if inner:
                    end = 2.0 * sign[d]
                elif outer:
                    end = -2.0 * sign[d]
                else:
                    end = 0.0
                if horiz:
                    y = cy + side * OFF
                    line(edge_x, y, cx + end, y, 1.3)
                else:
                    x = cx + side * OFF
                    line(x, edge_y, x, cy + end, 1.3)
        else:
            w = 1.4 if s == 1 else 3.0
            # meet perpendicular double lines cleanly
            ext = 0.0
            if any(arms.get(p) == 3 for p in perp[d]):
                ext = -OFF * sign[d]
            if horiz:
                line(edge_x, cy, cx + ext, cy, w)
            else:
                line(cx, edge_y, cx, cy + ext, w)
    if not out:
        return None
    # round the joints of the strokes
    return out


def block_shapes(ch, x0, y0, fg, bg):
    """SVG fragments for a block-element cell, or None."""
    o = ord(ch)
    if not 0x2580 <= o <= 0x259F:
        return None

    def rect(x, y, w, h, fill=fg, op=None):
        s = '<rect x="%.2f" y="%.2f" width="%.2f" height="%.2f" fill="%s"' % (x, y, w, h, fill)
        if op is not None:
            s += ' fill-opacity="%s"' % op
        return s + "/>"

    if o == 0x2580:
        return [rect(x0, y0, CW, CH / 2.0)]
    if 0x2581 <= o <= 0x2588:
        h = CH * (o - 0x2580) / 8.0
        return [rect(x0, y0 + CH - h, CW, h)]
    if 0x2589 <= o <= 0x258F:
        w = CW * (0x2590 - o) / 8.0
        return [rect(x0, y0, w, CH)]
    if o == 0x2590:
        return [rect(x0 + CW / 2.0, y0, CW / 2.0, CH)]
    if o in (0x2591, 0x2592, 0x2593):
        return [rect(x0, y0, CW, CH, op={0x2591: "0.25", 0x2592: "0.5", 0x2593: "0.75"}[o])]
    if o == 0x2594:
        return [rect(x0, y0, CW, CH / 8.0)]
    if o == 0x2595:
        return [rect(x0 + CW * 7 / 8.0, y0, CW / 8.0, CH)]
    quads = {0x2596: "3", 0x2597: "4", 0x2598: "1", 0x2599: "134", 0x259A: "14",
             0x259B: "123", 0x259C: "124", 0x259D: "2", 0x259E: "23", 0x259F: "234"}
    if o in quads:
        pos = {"1": (0, 0), "2": (1, 0), "3": (0, 1), "4": (1, 1)}
        return [rect(x0 + pos[q][0] * CW / 2.0, y0 + pos[q][1] * CH / 2.0, CW / 2.0, CH / 2.0)
                for q in quads[o]]
    return None


def braille_shapes(ch, x0, y0, fg):
    o = ord(ch)
    if not 0x2800 <= o <= 0x28FF:
        return None
    bits = o - 0x2800
    pos = {1: (0, 0), 2: (0, 1), 4: (0, 2), 64: (0, 3), 8: (1, 0), 16: (1, 1), 32: (1, 2), 128: (1, 3)}
    out = []
    for b, (c, r) in pos.items():
        if bits & b:
            out.append('<circle cx="%.2f" cy="%.2f" r="1.2" fill="%s"/>'
                       % (x0 + CW * (0.3 + 0.4 * c), y0 + CH * (0.125 + 0.25 * r), fg))
    return out


# --------------------------------------------------------------------------- #
# SVG writer                                                                   #
# --------------------------------------------------------------------------- #
def to_svg(frame, title):
    cols, rows, cells = frame["cols"], frame["rows"], frame["cells"]
    W, H = cols * CW, rows * CH
    bgr, lines, txt = [], [], []
    for y, row in enumerate(cells):
        # backgrounds: merge runs of the same colour
        x = 0
        while x < cols:
            b = row[x][2]
            e = x
            while e + 1 < cols and row[e + 1][2] == b:
                e += 1
            bgr.append('<rect x="%d" y="%d" width="%d" height="%d" fill="%s"/>'
                       % (x * CW, y * CH, (e - x + 1) * CW, CH, b))
            x = e + 1
        # foreground
        run, run_style = [], None

        def flush():
            if not run:
                return
            f, bold, ital = run_style
            xs = " ".join("%.2f" % xx for xx, _ in run)
            chars = "".join(html.escape(c) for _, c in run)
            attrs = 'fill="%s"' % f
            if bold:
                attrs += ' font-weight="700"'
            if ital:
                attrs += ' font-style="italic"'
            txt.append('<text x="%s" y="%.2f" %s>%s</text>' % (xs, y * CH + CH * 0.76, attrs, chars))

        for x, (ch, f, b, at) in enumerate(row):
            x0, y0 = x * CW, y * CH
            if at & UNDERLINE:
                lines.append('<rect x="%d" y="%.2f" width="%d" height="1.2" fill="%s"/>'
                             % (x0, y0 + CH * 0.86, CW, f))
            if ch == " " or ch == "":
                continue
            shapes = box_shapes(ch, x0, y0, f) or block_shapes(ch, x0, y0, f, b) \
                or braille_shapes(ch, x0, y0, f)
            if shapes:
                lines.extend(shapes)
                continue
            style = (f, bool(at & BOLD), bool(at & ITALIC))
            if style != run_style:
                flush()
                run, run_style = [], style
            run.append((x0 + CW / 2.0, ch))
        flush()
        run, run_style = [], None
    svg = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 %d %d" width="%d" height="%d" '
           'role="img" aria-label="%s">\n'
           '<g shape-rendering="crispEdges">\n%s\n</g>\n'
           '<g fill="none" stroke-linecap="butt" stroke-linejoin="miter">\n%s\n</g>\n'
           '<g font-family="%s" font-size="%d" text-anchor="middle">\n%s\n</g>\n</svg>\n'
           % (W, H, W, H, html.escape(title, quote=True), "\n".join(bgr),
              "\n".join(lines), FONT, FONT_PX, "\n".join(txt)))
    return svg


# --------------------------------------------------------------------------- #
# a made-up machine for the file dialogs                                       #
# --------------------------------------------------------------------------- #
# The file picker shows the places, drives, pins, recent folders and paths of
# the machine it runs on. None of that belongs in a published picture.

#: What the pictures call the folder the file dialog shows.
SHOWN_ROOT = "C:\\Projects\\website" if os.name == "nt" else "/home/demo/website"
#: The folders and files of that folder: a name with a separator is a folder.
_TREE = ("assets/", "docs/", "src/", "tests/", "app.py", "build.py", "server.py", "setup.py")


def _made_up_places():
    home = os.path.dirname(os.path.dirname(SHOWN_ROOT))
    home = os.path.join(home, "Users", "demo") if os.name == "nt" else os.path.dirname(SHOWN_ROOT)
    known = [places.Place("home", home, "demo")]
    known += [places.Place(kind, os.path.join(home, name), name) for kind, name in
              (("desktop", "Desktop"), ("documents", "Documents"), ("downloads", "Downloads"))]
    if os.name == "nt":
        drives = [places.Place("drive", "C:\\", "C:", 212 * 2 ** 30),
                  places.Place("drive", "D:\\", "D:", 1340 * 2 ** 30),
                  places.Place("drive", "Z:\\", "Z:", None, True)]
    else:
        drives = [places.Place("drive", "/", "/", 212 * 2 ** 30),
                  places.Place("drive", "/media/backup", "backup")]
    up = os.path.dirname(SHOWN_ROOT)
    return (known, drives, [os.path.join(up, "handbook")],
            [os.path.join(up, "reports"), os.path.join(up, "scripts")])


def _make_tree(root):
    stamp = datetime.datetime(2026, 9, 29, 14, 30).timestamp()
    os.mkdir(root)
    for i, name in enumerate(_TREE):
        path = os.path.join(root, name.rstrip("/"))
        if name.endswith("/"):
            os.mkdir(path)
        else:
            with open(path, "wb") as fh:
                fh.write(b"#" * (900 * i))
        os.utime(path, (stamp - 7200 * i, stamp - 7200 * i))


@contextlib.contextmanager
def private_machine():
    """While this is entered the file dialogs know a made-up machine only:
    its home folders, drives, pins and recent folders, and ``SHOWN_ROOT`` as
    the path of the folder yielded, a small tree in a temporary place. The
    user's config and ``places.json`` are neither read nor written."""
    known, drives, pins, recent = _made_up_places()
    with tempfile.TemporaryDirectory(prefix="conui-export-") as folder:
        root = os.path.join(os.path.realpath(folder), "website")
        _make_tree(root)

        def shown(path):
            return SHOWN_ROOT + path[len(root):] if path.startswith(root) else path

        split, show = filepicker.split_path, filepicker._Picker.show_path
        with mock.patch.dict(os.environ,
                             {"CONUI_CONFIG": os.path.join(folder, "config.json")}), \
                mock.patch.object(places, "known_folders", lambda: list(known)), \
                mock.patch.object(places, "drives", lambda: list(drives)), \
                mock.patch.object(places, "pins", lambda: list(pins)), \
                mock.patch.object(places, "recent", lambda app_name=None: list(recent)), \
                mock.patch.object(filepicker, "split_path",
                                  lambda path: split(shown(path))), \
                mock.patch.object(filepicker._Picker, "show_path",
                                  lambda self, path, folder=False:
                                  show(self, shown(path), folder)):
            yield root


def file_shot(app, title, start, limit=10.0):
    """The Open dialog over ``app``, in the folder ``private_machine`` gave."""
    def filled(frame):
        text = "\n".join("".join(cell[0] for cell in row) for row in frame["cells"])
        # every row of the listing (the filter leaves all of them), and the
        # two groups of places that are asked for on a worker
        return (all(name in text for name in _TREE)
                and i18n.t("places.downloads") in text and i18n.t("places.drives") in text)

    return grab_modal(app, lambda: app.file_dialog(title, start=start, mode="open",
                                                   filters=[("Python", "*.py")]),
                      ready=filled, limit=limit)


# --------------------------------------------------------------------------- #
# the frames                                                                   #
# --------------------------------------------------------------------------- #
def build_frames():
    with private_machine() as folder:
        return _frames(folder)


def _frames(folder):
    sys.path.insert(0, os.path.join(REPO, "tests"))
    import fixture_app as demo     # the single-screen kitchen sink (was demo.py)
    sys.path.insert(0, REPO)
    from demo.features import forms as demo_forms

    shots = []   # (file, group, label, caption, frame)

    def add(file, group, label, caption, frame):
        shots.append((file, group, label, caption, frame))

    def kitchen(theme="syard"):
        a = demo.build()
        if theme != "syard":
            a.set_theme(theme)
        return a

    i18n.reset()
    # -- screens
    add("kitchen", "Screens", "Kitchen sink",
        "Buttons, checkboxes, radios, sliders, tables and progress bars in one screen.",
        grab(kitchen()))

    app = App(theme="syard", title="console_ui forms demo", cols=100, rows=34)
    app.menubar = [("&Theme", theme_menu())]
    PageManager(app).goto(demo_forms.FormPage())
    fields = [w for w in app.widgets if w.kind == "field"]
    fields[0].set_error("must not be blank")
    if fields[0] in app.focus_list:
        app.focus_idx = app.focus_list.index(fields[0])
    add("forms", "Screens", "Forms",
        "Validated fields with inline errors, a live help pane and an activity log.", grab(app))
    btn = next(w for w in app.widgets if w.kind == "button")
    btn.tooltip = "Runs every field through validation\nand logs the snapshot."
    add("tooltip", "Overlays", "Tooltip",
        "Rest the pointer, or press F1. One global delay keeps tooltips calm.",
        grab_modal(app, lambda: app.show_tooltip(btn)))

    # -- themes (the same screen, every theme)
    for key in ordered_themes():
        add("theme-" + key, "Themes", THEMES[key]["name"].replace(" Dark", ""),
            "The kitchen-sink screen in the %s theme." % THEMES[key]["name"], grab(kitchen(key)))

    # -- overlays (English)
    app = kitchen()
    with _quiet():
        app.repaint()
    add("sysmenu", "Overlays", "System menu",
        "The built-in ≡ menu: help, theme, language, about and quit.",
        grab_modal(app, lambda: app._run_menubar(0)))
    app = kitchen()
    app.focused().help = ["Deploy pushes the selected cluster template.", "",
                          "Enter or Space activates it.", "Alt+D works from anywhere on the page."]
    add("help", "Overlays", "Context help",
        "F1 or ? opens help for the focused control, then the page, then the app.",
        grab_modal(app, lambda: app.show_help()))
    app = kitchen()
    cmds = [("Deploy cluster", None, "^D"), ("Validate configuration", None, "^V"),
            ("Rotate credentials", None, ""), ("Open file…", None, "^O"),
            ("Switch theme", None, "F6"), ("Show help", None, "F1"), ("Quit", None, "^Q")]
    add("palette", "Overlays", "Command palette",
        "Fuzzy filter over any command list, with key hints beside each.",
        grab_modal(app, lambda: app.command_palette(cmds)))
    app = kitchen()
    add("about", "Overlays", "About",
        "The version comes from the package itself.", grab_modal(app, app.about))
    app = kitchen()
    add("calendar", "Overlays", "Calendar",
        "A month grid with keyboard and mouse.",
        grab_modal(app, lambda: app.popup_calendar(30, 6, datetime.date(2026, 9, 29))))
    app = kitchen()
    add("file", "Overlays", "File dialog",
        "Places and drives, a file list with size and date, a path field and a type filter.",
        file_shot(app, "Open", folder))

    # -- languages
    for code, name, confirm_t, confirm_x, open_t in (
            ("hu", "Magyar", "Törlés", "Biztosan törlöd a 8 VM-et?", "Megnyitás"),
            ("de", "Deutsch", "Löschen", "Alle 8 VMs wirklich löschen?", "Öffnen")):
        app = kitchen()
        app.set_lang(code)
        with _quiet():
            app.repaint()
        add("%s-confirm" % code, "Languages", "%s: dialog" % name,
            "Dialog buttons and status hints follow the language.",
            grab_modal(app, lambda: app.confirm(confirm_t, confirm_x)))
        app = kitchen()
        app.set_lang(code)
        with _quiet():
            app.repaint()
        add("%s-menu" % code, "Languages", "%s: menu" % name,
            "The system menu, translated, with its own accelerators.",
            grab_modal(app, lambda: app._run_menubar(0)))
        app = kitchen()
        app.set_lang(code)
        add("%s-calendar" % code, "Languages", "%s: calendar" % name,
            "Month and weekday names come from the string table.",
            grab_modal(app, lambda: app.popup_calendar(30, 6, datetime.date(2026, 9, 29))))
        app = kitchen()
        app.set_lang(code)
        add("%s-file" % code, "Languages", "%s: file dialog" % name,
            "Places, column titles, labels and buttons are translated.",
            file_shot(app, open_t, folder))
    i18n.set("en")
    return shots


def main(argv):
    out = os.path.abspath(argv[0]) if argv else os.path.join(REPO, "webexport")
    shots_dir = os.path.join(out, "screens")
    os.makedirs(shots_dir, exist_ok=True)
    for f in os.listdir(shots_dir):
        if f.endswith(".svg"):
            os.remove(os.path.join(shots_dir, f))
    manifest = []
    for file, group, label, caption, frame in build_frames():
        svg = to_svg(frame, label)
        with open(os.path.join(shots_dir, file + ".svg"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write(svg)
        manifest.append({"file": "screens/%s.svg" % file, "group": group, "label": label,
                         "caption": caption, "cols": frame["cols"], "rows": frame["rows"]})
    with open(os.path.join(shots_dir, "manifest.json"), "w", encoding="utf-8", newline="\n") as fh:
        json.dump(manifest, fh, ensure_ascii=False, indent=1)
    page = os.path.join(HERE, "webexport_page.html")
    if os.path.exists(page):
        with open(page, encoding="utf-8") as fh:
            t = fh.read()
        data = json.dumps(manifest, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
        with open(os.path.join(out, "index.html"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write(t.replace("__MANIFEST__", data))
    print("wrote %d screenshots to %s" % (len(manifest), out))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
