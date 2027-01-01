"""A string with a lone surrogate: a byte of a file name that is no text
(``surrogateescape`` on Linux), or half of a UTF-16 pair in a Windows name.

The compiled core cannot take such a string. The text functions of
``console_ui.screen`` give the same answers with it and without it, a cell of
a ``Screen`` never holds a surrogate (it could not be encoded for the
terminal), and no widget raises for one. ``answers()`` runs in a process of
its own for each core.
"""
import json
import os
import subprocess
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

try:
    import console_ui_core as _real
except ImportError:
    _real = None

#: The low and the high half, alone, among narrow, wide and joined glyphs.
TEXTS = ["x\udcffy", "\ud800", "a\ud800\u4e2d", "\u4e2d\udfff\u0301b", "\udc80\udc81\udc82",
         "e\u0301\ud83dz", "\t\ud800\x1b", "plain", "\u4e2d\u6587"]
BAD = "x\udcffy\ud800"


def _primitives(S):
    out = []
    for s in TEXTS:
        out.append([S.display_width(s), [list(t) for t in S.segments(s)], S.cells(s), S.clean(s)])
        calls = [lambda scr: scr.text(1, 0, s, "text", "bg"),
                 lambda scr: scr.text(1, 0, s, "text", "bg", clip=2, ellipsis=True),
                 lambda scr: scr.text_center(0, 0, 9, s, "text", "bg"),
                 lambda scr: scr.cells(0, 0, s, "text", "bg"),
                 lambda scr: scr.cells(0, 0, list(s), "text", "bg"),
                 lambda scr: scr.put(0, 0, s[0], "text", "bg"),
                 lambda scr: scr.fill(0, 0, 3, 1, s[0], "text", "bg"),
                 lambda scr: scr.vline(2, 0, 2, s[0], "text", "bg")]
        for blind in (False, True):
            for call in calls:
                scr = S.Screen(12, 2)
                scr._blind = blind
                call(scr)
                out.append(["".join(scr.ch), scr.render({"text": "#ffffff", "bg": "#000000"})])
    scr = S.Screen(12, 2)
    out.append([scr.fit(s, n, ellipsis=e) for s in TEXTS for n in (1, 2, 3) for e in (0, 1)])
    return out


def _widgets():
    """What each widget draws with the text, and each dialog."""
    from console_ui import App, dialogs, menus
    from console_ui import widgets as W
    from console_ui import widgets_data as D
    from console_ui import widgets_ext as E
    from console_ui import widgets_input as I
    from console_ui import widgets_layout as L
    from console_ui.testing import Harness
    makes = {
        "Label": lambda: W.Label(1, 2, BAD),
        "Button": lambda: W.Button(1, 2, BAD),
        "Checkbox": lambda: W.Checkbox(1, 2, BAD),
        "RadioGroup": lambda: W.RadioGroup(1, 2, [BAD, "b"]),
        "Badge": lambda: W.Badge(1, 2, BAD),
        "TextInput": lambda: W.TextInput(1, 2, 12, BAD, label=BAD),
        "Select": lambda: W.Select(1, 2, [BAD, "b"]),
        "ListBox": lambda: W.ListBox(1, 2, [BAD, "b"]),
        "Table": lambda: W.Table(1, 2, [{"title": BAD, "w": 8}, {"title": "n", "w": 6}], [[BAD, "1"], ["b", BAD]]),
        "Panel": lambda: W.Panel(1, 2, 12, 4, BAD),
        "Tree": lambda: D.Tree(1, 2, roots=[BAD, "b"], children=lambda n: [], label=str),
        "KeyValue": lambda: D.KeyValue(1, 2, pairs=[(BAD, BAD)]),
        "TextView": lambda: E.TextView(1, 2, 12, 4, lines=[BAD * 6, "b"], title=BAD),
        "TextArea": lambda: I.TextArea(1, 2, 12, 4, BAD * 6 + "\n" + BAD),
        "CheckList": lambda: I.CheckList(1, 2, [BAD, "b"]),
        "ComboBox": lambda: I.ComboBox(1, 2, 12, [BAD], BAD),
        "Tabs": lambda: L.Tabs(1, 2, 20, 5, [(BAD, []), ("b", [])]),
    }
    shows = {
        "input_box": lambda app: dialogs.input_box(app, BAD, BAD, BAD),
        "confirm": lambda app: dialogs.confirm(app, BAD, BAD),
        "choose": lambda app: dialogs.choose(app, BAD, [BAD, "b"]),
        "form_dialog": lambda app: dialogs.form_dialog(app, BAD, [
            {"id": "a", "kind": "text", "label": BAD, "value": BAD},
            {"id": "b", "kind": "combo", "label": "b", "value": BAD, "history": [BAD]}]),
        "popup_menu": lambda app: menus.popup_menu(app, 1, 1, [{"label": BAD, "hint": BAD}]),
        "toast": lambda app: app.toast(BAD),
        "flash": lambda app: app.flash(BAD),
    }
    out = {}
    keys = [["RIGHT"], ["END"], ["BACKSPACE"], ["DOWN"], ["HOME"], ["SHIFT_RIGHT"], []]

    def run(name, app, batches):
        frames = Harness(app, (40, 14)).run(batches, max_ticks=2)
        said = []
        for frame in frames:
            frame.ansi.encode("utf-8")          # what the terminal is sent
            frame.text().encode("utf-8")
            said.append(frame.text())
        out[name] = said

    for name, make in makes.items():
        app = App(cols=40, rows=14)
        app.add(make())
        run(name, app, keys)
    for name, show in shows.items():
        app = App(cols=40, rows=14)
        app.post(show, app)
        run(name, app, keys + [["ESCAPE"]])
    return out


def answers():
    from console_ui import screen as S
    return {"core": S._core is not None, "primitives": _primitives(S), "widgets": _widgets()}


def _child(core):
    env = dict(os.environ, CONUI_CORE=core, PYTHONPATH=REPO, PYTHONDONTWRITEBYTECODE="1")
    p = subprocess.run([sys.executable, os.path.abspath(__file__), "--answers"], env=env,
                       cwd=REPO, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
    if p.returncode:
        raise AssertionError("CONUI_CORE=%s:\n%s" % (core, p.stderr.decode("utf-8", "replace")))
    return json.loads(p.stdout.decode("ascii"))


class Title(unittest.TestCase):
    def test_a_title_can_be_encoded(self):
        from console_ui.transport import Transport

        class Out(Transport):
            sent = ""

            def write(self, s):
                self.sent += s

            def flush(self):
                pass
        for said, want in ((BAD, "x\ufffdy\ufffd"), ("a\udcff\x1bb", "a\ufffdb"), ("plain", "plain")):
            out = Out()
            out.set_title(said)
            self.assertEqual(out.sent, "\x1b]2;%s\x1b\\" % want)
            out.sent.encode("utf-8")


class LoneSurrogates(unittest.TestCase):
    def check(self, got):
        text = json.dumps([got["widgets"], [r for r in got["primitives"] if len(r) == 2]])
        for half in ("\\ud8", "\\udc", "\\udf"):
            self.assertNotIn(half, text)        # no cell, and nothing sent, holds one
        self.assertIn("x\ufffdy\ufffd", got["widgets"]["Label"][-1])
        self.assertIn("x\ufffdy\ufffd", got["widgets"]["form_dialog"][0])

    def test_the_python_code(self):
        got = _child("py")
        self.assertFalse(got["core"])
        self.check(got)

    @unittest.skipIf(_real is None, "console_ui_core is not installed")
    def test_the_compiled_core_gives_the_same(self):
        got = _child("rust")
        self.assertTrue(got["core"])
        self.check(got)
        want = _child("py")
        self.assertEqual(got["primitives"], want["primitives"])
        for name, frames in want["widgets"].items():
            self.assertEqual(got["widgets"][name], frames, name)


if __name__ == "__main__":
    if sys.argv[1:] == ["--answers"]:
        print(json.dumps(answers()))
    else:
        unittest.main()
