"""
Headless tests for dialogs.form_dialog: the values of every field kind, the
validation error, keyboard and mouse.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import dialogs, i18n, pathfield  # noqa: E402
from console_ui.app import App  # noqa: E402
from console_ui.testing import Frame, Harness  # noqa: E402

SIZE = (100, 30)


def _fields():
    return [
        {"kind": "label", "label": "Copy 3 files to:"},
        {"id": "to", "kind": "path", "label": "To", "value": "",
         "complete": lambda text: [p for p in ("/tmp/alpha/", "/tmp/beta/")
                                   if p.startswith(text)]},
        {"id": "name", "kind": "text", "label": "Name", "value": "a"},
        {"id": "pw", "kind": "password", "label": "Password", "value": ""},
        {"id": "keep", "kind": "check", "label": "Keep dates", "value": False},
        {"id": "mode", "kind": "radio", "label": "Existing", "value": "ask",
         "choices": [("ask", "Ask"), ("over", "Overwrite"), ("skip", "Skip")]},
        {"id": "mask", "kind": "combo", "label": "Mask", "value": "*",
         "history": ["*.py", "R&D*"]},
    ]


def _run(batches, size=SIZE, **kw):
    """Open the form on F5, feed ``batches``; ``(result, frames, app)``."""
    app = App(cols=size[0], rows=size[1])
    got = []

    def capture(app_, key):
        if key != "F5":
            return key
        res = dialogs.form_dialog(app_, "Copy", _fields(), **kw)
        # the harness quits a dialog the script left open: that is no answer
        got.append(res if app_._running else "still open")
        return None

    app.key_capture = capture
    frames = Harness(app, size=size).run([["F5"]] + batches)
    return (got[0] if got else "still open"), frames, app


def _find(frames, text):
    """The position of ``text`` in the latest frame that shows it."""
    for f in reversed(frames):
        at = f.find(text)
        if at:
            return at
    raise AssertionError("not on screen: %r" % text)


def _probe(text, size=SIZE):
    _res, frames, _app = _run([[]], size=size)
    return _find(frames, text)


def _click(x, y):
    return [("MOUSE_DOWN", x, y, 0), ("MOUSE_UP", x, y, 0)]


class TestKeyboard(unittest.TestCase):
    def test_round_trip_of_every_kind(self):
        keys = [["/", "x"], ["TAB"], ["b"], ["TAB"], ["s", "e", "c"], ["TAB"], [" "],
                ["TAB"], ["RIGHT"], ["TAB"], ["ENTER"]]
        res, frames, _app = _run(keys)
        self.assertEqual(res, {"to": "/x", "name": "ab", "pw": "sec", "keep": True,
                               "mode": "over", "mask": "*", "button": "ok"})
        seen = "\n".join(f.text() for f in frames)
        self.assertIn("Copy 3 files to:", seen)
        self.assertNotIn("sec", seen)
        self.assertIn("•••", seen)

    def test_escape_and_cancel_button_return_none(self):
        self.assertIsNone(_run([["ESCAPE"]])[0])
        # Shift+Tab from the first field lands on the last button: Cancel
        self.assertIsNone(_run([["BACKTAB"], ["ENTER"]])[0])

    def test_validation_error_keeps_the_form_open(self):
        seen = []

        def validate(v):
            seen.append(v["name"])
            return "name too short" if len(v["name"]) < 2 else None

        res, frames, _app = _run([["ENTER"], ["TAB"], ["b"], ["ENTER"]], validate=validate)
        self.assertEqual(seen, ["a", "ab"])
        self.assertEqual(res["name"], "ab")
        self.assertTrue(any(f.find("name too short") for f in frames))

    def test_a_wrong_answer_of_on_change_says_what_is_wrong(self):
        fields = [{"id": "a", "kind": "text"}, {"kind": "label", "label": "no id"},
                  {"id": "r", "kind": "radio", "choices": [("x", "X"), ("y", "Y")]}]
        for answer, said in (({"nope": 7}, ("'nope'", "7")), ({None: "t"}, ("None", "'t'")),
                             ({"r": "z"}, ("'r'", "'z'"))):
            with self.subTest(answer=answer):
                form = dialogs._FormDialog.__new__(dialogs._FormDialog)
                form.fields = [form._field(f) for f in fields]
                form.values = lambda: {"a": "new"}
                form.was, form.on_change = {"a": "old"}, lambda _v, _id: answer
                with self.assertRaises(ValueError) as got:
                    form._told()
                for part in said:
                    self.assertIn(part, str(got.exception))

    def test_on_change_sets_other_fields(self):
        """Fields that depend on each other, and a label that follows them."""
        fields = [{"id": "p", "kind": "path", "label": "File", "value": "a.x",
                   "complete": lambda text: []},
                  {"id": "kind", "kind": "radio", "label": "Kind", "value": "x",
                   "choices": ["x", "y"]},
                  {"id": "on", "kind": "check", "label": "On", "value": False},
                  {"id": "n", "kind": "text", "label": "N", "value": ""},
                  {"id": "final", "kind": "label", "label": "is a.x"}]
        seen = []

        def change(values, name):
            seen.append((name, values["p"], values["kind"]))
            if name == "kind":
                values["p"] = "a." + values["kind"]
            elif name == "p":
                values["kind"] = "y" if values["p"].endswith("y") else "x"
            return {"p": values["p"], "kind": values["kind"], "on": True, "n": "7",
                    "final": "is " + values["p"]}

        def run(*batches):
            del seen[:]
            app = App(cols=100, rows=30)
            got = []

            def capture(app_, key):
                if key != "F5":
                    return key
                got.append(dialogs.form_dialog(app_, "T", fields, on_change=change))

            app.key_capture = capture
            frames = Harness(app, size=(100, 30)).run([["F5"]] + [list(b) for b in batches])
            return got[0], frames

        # moving about changes nothing, so nobody is told
        got, frames = run(["TAB"], ["BACKTAB"], ["ENTER"])
        self.assertEqual((got["p"], seen), ("a.x", []))
        self.assertTrue(frames[1].find("is a.x"))
        got, frames = run(["TAB"], ["RIGHT"], ["ENTER"])
        self.assertEqual(got, {"p": "a.y", "kind": "y", "on": True, "n": "7", "button": "ok"})
        self.assertEqual(seen, [("kind", "a.x", "y")])
        self.assertTrue(any(f.find("is a.y") for f in frames))
        # a paste, and two keys in one batch
        got, _frames = run([("PASTE", "y")], ["BACKSPACE", "z"], ["ENTER"])
        self.assertEqual((got["p"], got["kind"]), ("a.xz", "x"))
        self.assertEqual([p for _n, p, _k in seen], ["a.xy", "a.x", "a.xz"])

    def test_two_labels_with_one_id_are_a_value_error(self):
        app = App(cols=80, rows=24)
        with self.assertRaises(ValueError):
            dialogs.form_dialog(app, "T", [{"id": "a", "kind": "label", "label": "1"},
                                           {"id": "a", "kind": "label", "label": "2"}])

    def test_custom_buttons_name_the_one_pressed(self):
        buttons = [("over", "Overwrite"), ("skip", "Skip"), ("cancel", "Cancel")]
        res = _run([["BACKTAB"], ["BACKTAB"], ["ENTER"]], buttons=buttons)[0]
        self.assertEqual(res["button"], "skip")
        self.assertEqual(_run([["ENTER"]], buttons=buttons)[0]["button"], "over")

    def test_path_completion_common_prefix_then_list(self):
        res, frames, _app = _run([["DOWN"], ["DOWN"], ["DOWN"], ["ENTER"], ["ENTER"]])
        self.assertEqual(res["to"], "/tmp/beta/")       # "/tmp/", the list, 2nd row
        self.assertTrue(any(f.find("/tmp/alpha/") for f in frames))

    def test_combo_history_is_taken_as_text(self):
        keys = [["TAB"]] * 5 + [["DOWN"], ["DOWN"], ["ENTER"], ["ENTER"]]
        self.assertEqual(_run(keys)[0]["mask"], "R&D*")

    def test_paste_goes_into_the_focused_field(self):
        self.assertEqual(_run([[("PASTE", "/srv")], ["ENTER"]])[0]["to"], "/srv")


class TestMouse(unittest.TestCase):
    def test_click_check_radio_and_ok(self):
        kx, ky = _probe("Keep dates")
        ox, oy = _probe("Skip")
        res = _run([_click(kx, ky), _click(ox, oy), _click(*_probe(" OK "))])[0]
        self.assertEqual((res["keep"], res["mode"]), (True, "skip"))

    def test_click_list_arrow_opens_history(self):
        _x, my = _probe("Mask")
        _res, frames, _app = _run([[]])
        ax = next(f.row(my).index("▾") for f in frames if "▾" in f.row(my))
        res, frames, _app = _run([_click(ax, my), ["ENTER"], ["ENTER"]])
        self.assertEqual(res["mask"], "*.py")

    def test_click_cancel(self):
        self.assertIsNone(_run([_click(*_probe("Cancel"))])[0])


class TestShape(unittest.TestCase):
    def test_short_screen_scrolls_to_the_focused_field(self):
        res, frames, _app = _run([["TAB"]] * 5 + [["x"]], size=(60, 9))
        self.assertEqual(res, "still open")
        self.assertTrue(any(f.find("Mask") for f in frames))

    def test_narrow_screen_stacks_the_radio_group(self):
        _res, frames, _app = _run([[]], size=(34, 30))
        rows = [_find(frames, t)[1] for t in ("Ask", "Overwrite", "Skip")]
        self.assertEqual(rows, sorted(set(rows)))

    def test_bad_specs_raise(self):
        app = App(cols=80, rows=24)
        for fields in ([{"id": "a", "kind": "nope"}],
                       [{"id": "button", "kind": "text"}],
                       [{"id": "a", "kind": "text"}, {"id": "a", "kind": "text"}]):
            with self.assertRaises(ValueError):
                dialogs.form_dialog(app, "t", fields)


def _form(fields, batches, size=SIZE):
    """Open a form of ``fields`` on F5; ``(result, frames)``."""
    app = App(cols=size[0], rows=size[1])
    got = []

    def capture(app_, key):
        if key != "F5":
            return key
        res = dialogs.form_dialog(app_, "Form", fields)
        got.append(res if app_._running else "still open")
        return None

    app.key_capture = capture
    frames = Harness(app, size=size).run([["F5"]] + batches)
    return (got[0] if got else "still open"), frames


class TestRobustness(unittest.TestCase):
    def test_a_completion_that_raises_or_returns_none(self):
        def boom(text):
            raise OSError("gone")

        for complete in (boom, lambda text: None):
            res = _form([{"id": "p", "kind": "path", "value": "a", "complete": complete}],
                        [["DOWN"], ["ENTER"]])[0]
            self.assertEqual(res, {"p": "a", "button": "ok"})

    def test_a_field_without_an_id_is_a_value_error(self):
        app = App(cols=80, rows=24)
        with self.assertRaises(ValueError):
            dialogs.form_dialog(app, "t", [{"kind": "text", "label": "x"}])

    def test_typing_after_the_wheel_shows_the_field(self):
        fields = [{"id": "f%d" % i, "kind": "text", "label": "Field%d" % i} for i in range(12)]
        wheel = [("MOUSE_WHEEL_DOWN", 30, 4, None)]
        _res, frames = _form(fields, [wheel] * 8, size=(70, 12))
        shown = [f for f in frames if f.find("Field11")]
        self.assertTrue(shown)
        self.assertIsNone(shown[-1].find("Field0 "))
        _res, frames = _form(fields, [wheel] * 8 + [["z"]], size=(70, 12))
        last = [f for f in frames if f.find("Field")][-1]
        self.assertIsNotNone(last.find("Field0 "))
        self.assertIsNotNone(last.find("z"))

    def test_a_long_history_is_capped_and_scrolls(self):
        history = ["item%02d" % i for i in range(40)]
        fields = [{"id": "m", "kind": "combo", "label": "Mask", "history": history}]
        _res, frames = _form(fields, [["DOWN"]])
        rows = max(sum("item" in f.row(y) for y in range(f.rows)) for f in frames)
        self.assertEqual(rows, 8)
        res = _form(fields, [["DOWN"], ["END"], ["ENTER"], ["ENTER"]])[0]
        self.assertEqual(res["m"], "item39")

    def test_the_list_opens_upward_when_there_is_no_room_below(self):
        fields = [{"id": "t%d" % i, "kind": "text", "label": "T%d" % i} for i in range(8)]
        fields.append({"id": "m", "kind": "combo", "label": "Mask",
                       "history": ["item%02d" % i for i in range(40)]})
        _res, frames = _form(fields, [["TAB"]] * 8 + [["DOWN"]], size=(80, 18))
        frame = next(f for f in reversed(frames) if f.find("item00"))
        field = next(f.find("Mask") for f in frames if f.find("Mask"))[1]
        rows = [y for y in range(frame.rows) if "item" in frame.row(y)]
        self.assertEqual(len(rows), 8)
        self.assertLess(max(rows), field)

    def test_click_a_text_field_and_type(self):
        fields = [{"id": "a", "kind": "text", "label": "First"},
                  {"id": "b", "kind": "text", "label": "Second", "value": "xy"}]
        _res, frames = _form(fields, [[]])
        x, y = next(f.find("Second") for f in frames if f.find("Second"))
        fx = next(f.row(y).index("▏") for f in frames if f.find("Second"))
        # the second cell of the field: the caret goes between x and y
        res = _form(fields, [_click(fx + 2, y), ["-"], ["ENTER"]])[0]
        self.assertEqual(res, {"a": "", "b": "x-y", "button": "ok"})


class Until:
    """A step of a script: no key, and the script does not go on before
    ``done()`` is true."""

    def __init__(self, done, limit=20):
        self.done, self.limit, self.end = done, limit, None

    def ready(self):
        if self.done():
            return True
        if self.end is None:
            self.end = time.monotonic() + self.limit
        elif time.monotonic() > self.end:
            raise AssertionError("the script waited %d s for nothing" % self.limit)
        threading.Event().wait(0.005)
        return False


class Steps(Harness):
    """A ``Harness`` whose script may hold ``[Until(...)]`` steps."""

    def _pump(self, fd=None, first_timeout=None):
        if self._batches and self._batches[0] and isinstance(self._batches[0][0], Until):
            if self._batches[0][0].ready():
                del self._batches[0]
            return []
        return super()._pump(fd, first_timeout)


class TestPathField(unittest.TestCase):
    """The fields of kind "path" are ``PathField`` widgets."""

    def setUp(self):
        self.dir = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        lang = i18n.lang
        i18n.load("en")
        self.addCleanup(i18n.load, lang)
        os.mkdir(os.path.join(self.dir, "sub"))
        with open(os.path.join(self.dir, "alpha.txt"), "w") as f:
            f.write("x")
        # no pause before a lookup, and Down waits for its answer
        for patcher in (mock.patch.dict(os.environ, {
                            "CONUI_CONFIG": os.path.join(self.dir, "conf", "config.json")}),
                        mock.patch.object(pathfield, "_PAUSE", 0),
                        mock.patch.object(pathfield, "GRACE", 5)):
            patcher.start()
            self.addCleanup(patcher.stop)
        #: every PathField made by the test
        self.made = made = []
        real = pathfield.PathField.__init__

        def init(field, *args, **kw):
            made.append(field)
            real(field, *args, **kw)

        patcher = mock.patch.object(pathfield.PathField, "__init__", init)
        patcher.start()
        self.addCleanup(patcher.stop)

    def idle(self):
        """No field has a lookup to start or an answer to come."""
        return all(f._timer is None and not (f._newest or f._waiting or f._open)
                   for f in self.made)

    def settle(self):
        """Steps: every lookup is answered, and the answers are painted."""
        return [[Until(self.idle)], []]

    def path(self, **kw):
        spec = {"id": "p", "kind": "path", "label": "From", "base": self.dir}
        spec.update(kw)
        return spec

    def form(self, fields, batches, pick=None, **kw):
        """``(result, frames)``; ``pick`` replaces the file dialog."""
        app = App(cols=SIZE[0], rows=SIZE[1])
        self.app = app
        if pick is not None:
            app.file_dialog = pick
        got = []

        def capture(app_, key):
            if key != "F5":
                return key
            res = dialogs.form_dialog(app_, "Form", fields, **kw)
            got.append(res if app_._running else "still open")
            return None

        app.key_capture = capture
        frames = Steps(app, size=SIZE).run([["F5"]] + batches)
        return (got[0] if got else "still open"), frames

    def screen(self):
        return Frame.from_screen(self.app.screen)

    @staticmethod
    def last(frames):
        """The latest frame with the form in it."""
        return next(f for f in reversed(frames) if f.find(" OK "))

    def test_path_field_completes_local_paths_without_complete(self):
        res, _frames = self.form([self.path(value="al")], [["DOWN"], ["ENTER"]])
        self.assertEqual(res, {"p": "alpha.txt", "button": "ok"})

    def test_tab_takes_the_ghost_text_then_moves_on(self):
        fields = [self.path(), {"id": "n", "kind": "text", "label": "Name"}]
        keys = [["a", "l"]] + self.settle() + [["TAB"], ["TAB"], ["z"], ["ENTER"]]
        res, _frames = self.form(fields, keys)
        self.assertEqual(res, {"p": "alpha.txt", "n": "z", "button": "ok"})

    def test_browse_button_opens_the_picker_and_comes_back(self):
        fields = [{"id": "n", "kind": "text", "label": "Name", "value": "a"},
                  self.path(value="alpha.txt", title="Pick one")]
        _res, frames = self.form(fields, [[]])
        x, y = _find(frames, "\u2026")

        def listed():
            seen = self.screen()
            return bool(seen.find("Pick one") and seen.find("sub"))

        res, frames = self.form(fields, [_click(x, y), [Until(listed)], ["ESCAPE"],
                                         ["z"], ["ENTER"]])
        self.assertEqual(res, {"n": "a", "p": "alpha.txtz", "button": "ok"})
        shown = [i for i, f in enumerate(frames) if f.find("Pick one")]
        self.assertTrue(shown)
        self.assertTrue(any(f.find("From") for f in frames[shown[-1] + 1:]))

    def test_f4_writes_the_picked_path(self):
        picks, picked = [], os.path.join(self.dir, "sub")

        def pick(title, start=".", mode="open", filters=None):
            picks.append((title, start, mode, filters))
            return picked

        fields = [self.path(mode="dir", filters=["*.py"])]
        res, _frames = self.form(fields, [["F4"], ["ENTER"]], pick=pick)
        self.assertEqual(res, {"p": picked, "button": "ok"})
        self.assertEqual(picks, [("From", self.dir, "dir", [("*.py", "*.py")])])

    def test_browse_beside_a_completion(self):
        picked = os.path.join(self.dir, "sub")
        none = {"complete": lambda text: []}
        for keys, want, dots in ((none, "x", False), (dict(none, browse=True), picked, True),
                                 (dict(none, browse=lambda app, text: text + "y"), "xy", True)):
            res, frames = self.form([self.path(value="x", **keys)], [["F4"], ["ENTER"]],
                                    pick=lambda *a, **kw: picked)
            self.assertEqual(res, {"p": want, "button": "ok"})
            self.assertEqual(any(f.find("\u2026") for f in frames), dots)

    def test_browse_and_enter_bring_the_same_file_back(self):
        path = os.path.join(self.dir, "alpha.txt")
        for mode, value, want in (("open", "alpha.txt", path), ("save", "alpha.txt", path),
                                  ("save", "new.txt", os.path.join(self.dir, "new.txt"))):
            def ready():
                seen = self.screen()
                return bool(seen.find("Pick one") and seen.find("alpha.txt")
                            and (value != "alpha.txt" or mode == "open"
                                 or seen.find("exists here")))

            with self.subTest(mode=mode, value=value):
                fields = [self.path(mode=mode, value=value, title="Pick one")]
                res, _frames = self.form(fields, [["F4"], [Until(ready)], ["ENTER"],
                                                  [Until(self.idle)], ["ENTER"]])
                self.assertEqual(res, {"p": want, "button": "ok"})

    def test_no_mark_without_a_mode(self):
        _res, frames = self.form([self.path(value="nope")], self.settle())
        self.assertIsNone(self.last(frames).find("\u2717"))
        _res, frames = self.form([self.path(value="nope", mode="open")], self.settle())
        self.assertIsNotNone(self.last(frames).find("\u2717"))

    def test_none_is_a_missing_key(self):
        for keys, marked in (({"mode": None}, False), ({"check": None}, False),
                             ({"mode": None, "check": None}, False),
                             ({"mode": "open", "check": None}, True)):
            _res, frames = self.form([self.path(value="nope", **keys)], self.settle())
            self.assertEqual(self.last(frames).find("\u2717") is not None, marked, keys)

    def test_a_disabled_field_asks_nothing_and_has_a_muted_button(self):
        fields = [self.path(value="nope", mode="open", disabled=True),
                  {"id": "m", "kind": "combo", "label": "Mask", "disabled": True}]
        with mock.patch.object(pathfield, "probe") as probed:
            _res, frames = self.form(fields, self.settle())
        self.assertEqual(probed.call_count, 0)
        frame = self.last(frames)
        self.assertIsNone(frame.find("\u2717"))
        self.assertEqual(frame.cell(*frame.find("\u2026"))[1],
                         frame.cell(*frame.find("\u25be"))[1])

    @unittest.skipUnless(os.name == "nt", "a network path is one on Windows")
    def test_a_network_default_is_not_looked_up(self):
        """Looking would make the system log in to a server somebody else
        named."""
        unc = "\\\\nowhere.invalid\\share\\x"
        fields = [self.path(value=unc, mode="open"),
                  {"id": "off", "kind": "path", "value": unc, "mode": "open",
                   "disabled": True}]
        keys = [["TAB"], ["BACKTAB"], ["END"], ["LEFT"], ["RIGHT"], ["TAB"], ["BACKTAB"]]
        with mock.patch.object(pathfield, "probe") as probed, \
                mock.patch.object(pathfield, "matches", return_value=[]) as matched:
            script = self.settle()
            for key in keys:
                script += [key] + self.settle()
            res, _frames = self.form(fields, script + [["ENTER"]])
        self.assertEqual(res, {"p": unc, "off": unc, "button": "ok"})
        self.assertEqual((probed.call_count, matched.call_count), (0, 0))

    def answered(self, value, answer, keys, name="n", **kw):
        """The paths the disk was asked for in a form whose ``on_change``
        answers with ``answer`` for the path field, and what that holds."""
        asked = []

        def probe(path):
            asked.append(path)
            return pathfield.PathInfo("missing")

        fields = [self.path(value=value, mode="open"),
                  {"id": "n", "kind": "text", "label": "Name"}]
        script = []
        for key in keys:
            script += [[key]] + self.settle()
        with mock.patch.object(pathfield, "probe", probe), \
                mock.patch.object(pathfield, "matches", return_value=[]):
            res, _frames = self.form(
                fields, script + [["ENTER"]],
                on_change=lambda v, id: {"p": answer} if id == name else None)
        return asked, res["p"]

    @unittest.skipUnless(os.name == "nt", "a network path is one on Windows")
    def test_a_network_path_that_on_change_sets_is_not_looked_up(self):
        unc = "\\\\nowhere.invalid\\share\\x"
        keys = ["TAB", "z", "BACKTAB", "LEFT", "TAB"]
        self.assertEqual(self.answered(unc, unc, keys), ([], unc))
        self.assertEqual(self.answered("", unc, keys), ([], unc))
        self.assertEqual(self.answered("", unc, ["z"], name="p"), ([], unc))

    @unittest.skipUnless(os.name == "nt", "a network path is one on Windows")
    def test_a_typed_network_path_stays_the_users_on_its_share(self):
        typed = "\\\\nowhere.invalid\\share\\x.zip"
        share = "\\\\nowhere.invalid\\share\\x.7z"
        other = "\\\\nowhere.invalid\\other\\x.7z"
        keys = [("PASTE", typed), "TAB", "z"]
        self.assertEqual(self.answered("", share, keys), ([typed, share], share))
        self.assertEqual(self.answered("", other, keys), ([typed], other))

    def test_a_local_path_that_on_change_sets_is_looked_up(self):
        at = os.path.join(self.dir, "alpha.txt")
        self.assertEqual(self.answered("", at, ["TAB", "z"]), ([at], at))

    def test_a_form_without_a_path_field_does_not_import_pathfield(self):
        code = ("import sys\n"
                "from console_ui import dialogs\n"
                "from console_ui.app import App\n"
                "dialogs._FormDialog(App(cols=80, rows=24), 't',\n"
                "                    [{'id': 'a', 'kind': 'text'}], None, None)\n"
                "print('console_ui.pathfield' in sys.modules)\n")
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        out = subprocess.run([sys.executable, "-c", code], cwd=root, timeout=60,
                             capture_output=True, text=True)
        self.assertEqual(out.stdout.strip(), "False", out.stderr)

    def test_the_error_of_the_focused_field_is_on_the_error_row(self):
        fields = [self.path(value="nope", mode="open"),
                  {"id": "n", "kind": "text", "label": "Name"}]
        message = i18n.t("path.missing", name="nope")
        _res, frames = self.form(fields, self.settle())
        self.assertIsNotNone(self.last(frames).find(message))
        _res, frames = self.form(fields, self.settle() + [["TAB"]])
        self.assertIsNone(self.last(frames).find(message))
        # the message of validate goes first
        _res, frames = self.form(fields, self.settle() + [["ENTER"]],
                                 validate=lambda v: "not like that")
        self.assertIsNotNone(self.last(frames).find("not like that"))
        self.assertIsNone(self.last(frames).find(message))

    def test_a_red_mark_does_not_block_ok(self):
        res, _frames = self.form([self.path(value="nope", mode="open")],
                                 self.settle() + [["ENTER"]])
        self.assertEqual(res, {"p": "nope", "button": "ok"})

    def late(self, *between):
        """Down in a field whose completion is slow, then ``between``, then
        the answer; what the field holds in the end."""
        gate = threading.Event()
        self.addCleanup(gate.set)

        def complete(text):
            gate.wait(20)
            return ["late"]

        def open_gate():
            gate.set()
            return True

        fields = [{"id": "p", "kind": "path", "complete": complete},
                  {"id": "n", "kind": "text"}]
        with mock.patch.object(pathfield, "GRACE", 0.01):
            res, _frames = self.form(fields, [["DOWN"], *between, [Until(open_gate)]]
                                     + self.settle() + [["ENTER"]])
        return res["p"]

    def test_a_late_completion_after_another_key_does_nothing(self):
        self.assertEqual(self.late(["TAB"], ["BACKTAB"]), "")

    def test_a_late_completion_after_the_wheel_does_nothing(self):
        for kind in ("MOUSE_WHEEL_UP", "MOUSE_WHEEL_DOWN"):
            self.assertEqual(self.late([(kind, 30, 4, None)]), "", kind)

    def test_a_closed_form_asks_nothing_more(self):
        with mock.patch.object(pathfield, "_PAUSE", 60), \
                mock.patch.object(pathfield, "probe") as probed:
            self.form([self.path(mode="open")], [["a"], ["ESCAPE"]])
        self.assertEqual(probed.call_count, 0)
        self.assertTrue(self.idle())        # the timer of the last key is gone

    def test_the_arrow_of_a_complete_field_still_opens_the_list(self):
        fields = [{"id": "p", "kind": "path", "label": "To",
                   "complete": lambda text: ["one", "two"]}]
        _res, frames = self.form(fields, [[]])
        x, y = _find(frames, "\u25be")
        res, _frames = self.form(fields, [_click(x, y), ["DOWN"], ["ENTER"], ["ENTER"]])
        self.assertEqual(res["p"], "two")


def _paged(batches, pages, size=SIZE, fields=(), **kw):
    """Open a form with ``pages`` on F5; ``(result, frames, app)``. The last
    frame is the form as the script left it, when it was still open."""
    app = App(cols=size[0], rows=size[1])
    got = []

    def capture(app_, key):
        if key != "F5":
            return key
        res = dialogs.form_dialog(app_, "Session", fields, pages=pages, **kw)
        got.append(res if app_._running else "still open")
        return None

    app.key_capture = capture
    frames = Harness(app, size=size).run([["F5"]] + batches)
    return (got[0] if got else "still open"), frames, app


def _shown(frames, button=" OK "):
    """The latest frame with the form in it."""
    return next(f for f in reversed(frames) if f.find(button))


def _pages(**main):
    return [
        dict({"id": "main", "title": "Main", "fields": [
            {"id": "kind", "kind": "select", "label": "&Protocol", "value": "sftp",
             "choices": [("sftp", "SFTP over SSH"), ("scp", "SCP"), ("ftp", "Plain FTP")]},
            {"kind": "row", "fields": [
                {"id": "host", "kind": "text", "label": "&Host name", "value": "h"},
                {"id": "port", "kind": "text", "label": "Port &number", "value": "22",
                 "width": 5}]},
        ]}, **main),
        {"id": "off", "title": "Closed", "enabled": False, "fields": [
            {"id": "tls", "kind": "check", "label": "TLS", "value": True}]},
        {"id": "more", "title": "More", "fields": [
            {"kind": "group", "label": "Times"},
            {"id": "wait", "kind": "text", "label": "&Host wait", "value": "15"},
            {"id": "zip", "kind": "check", "label": "&Compress"}]},
    ]


ALL = {"kind": "sftp", "host": "h", "port": "22", "tls": True, "wait": "15", "zip": False}


class TestPages(unittest.TestCase):
    def test_the_keys_change_the_page_and_skip_a_disabled_one(self):
        res, frames, _app = _paged([["CTRL_PGDN"], ["z"], ["ENTER"]], _pages())
        self.assertEqual(res, dict(ALL, wait="15z", button="ok"))
        self.assertIsNotNone(_shown(frames).find("Host wait"))
        self.assertIsNone(_shown(frames).find("Host name"))
        self.assertFalse(any(f.find("[x]") for f in frames))    # the page "Closed"
        # round the end, in both directions
        for keys in (["CTRL_PGDN"] * 2, ["CTRL_PGUP"] * 2):
            _res, frames, _app = _paged([[k] for k in keys], _pages())
            self.assertIsNotNone(_shown(frames).find("Host name"))
        _res, frames, _app = _paged([["CTRL_PGUP"]], _pages())
        self.assertIsNotNone(_shown(frames).find("Host wait"))

    def test_a_click_on_a_tab(self):
        _res, frames, _app = _paged([[]], _pages())
        tabs = {t: _shown(frames).find(t) for t in ("Main", "Closed", "More")}
        self.assertEqual(len({y for _x, y in tabs.values()}), 1)
        _res, frames, _app = _paged([_click(*tabs["More"])], _pages())
        self.assertIsNotNone(_shown(frames).find("Host wait"))
        _res, frames, _app = _paged([_click(*tabs["Closed"])], _pages())
        self.assertIsNotNone(_shown(frames).find("Host name"))

    def test_the_tabs_tell_the_open_and_the_disabled_one(self):
        _res, frames, _app = _paged([[]], _pages())
        frame = _shown(frames)
        looks = {t: frame.cell(*frame.find(t))[1:] for t in ("Main", "Closed", "More")}
        self.assertEqual(len(set(looks.values())), 3)
        self.assertEqual(looks["Closed"][0], "textMuted")

    def test_every_page_has_the_same_box(self):
        def corners(frame):
            return [(x, y) for y in range(frame.rows) for x, ch in enumerate(frame.row(y))
                    if ch in "┌┐└┘"]

        boxes = [corners(_shown(_paged(keys, _pages())[1])) for keys in ([[]], [["CTRL_PGDN"]])]
        self.assertEqual(len(boxes[0]), 4)
        self.assertEqual(boxes[0], boxes[1])

    def test_validate_goes_to_a_field_on_another_page(self):
        def validate(v):
            return None if v["port"].isdigit() else ("no number", "port")

        res, frames, _app = _paged(
            [["TAB"], ["TAB"], ["x"], ["CTRL_PGDN"], ["ENTER"], ["BACKSPACE"], ["ENTER"]],
            _pages(), validate=validate)
        self.assertTrue(any(f.find("no number") and f.find("Host name") for f in frames))
        self.assertEqual(res, dict(ALL, button="ok"))

    def test_the_button_that_closed_the_form(self):
        buttons = [("ok", "OK"), ("connect", "Connect"), ("cancel", "Cancel")]
        x, y = _shown(_paged([[]], _pages(), buttons=buttons)[1]).find("Connect")
        res = _paged([["CTRL_PGDN"], _click(x, y)], _pages(), buttons=buttons)[0]
        self.assertEqual(res, dict(ALL, button="connect"))

    def test_a_hot_letter_works_on_the_shown_page_only(self):
        # "h" marks a field on both pages, "c" one that is not shown at first
        res = _paged([["ALT_n"], ["END"], ["1"], ["ALT_c"], ["ALT_H"], ["END"], ["2"],
                      ["CTRL_PGDN"], ["ALT_c"], ["ALT_h"], ["END"], ["3"], ["ENTER"]],
                     _pages())[0]
        self.assertEqual(res, dict(ALL, port="221", host="h2", zip=True, wait="153",
                                   button="ok"))

    def test_an_ampersand_in_a_form_without_pages_is_text(self):
        res, frames = _form([{"id": "a", "kind": "text", "label": "R&D"}],
                            [["ALT_d"], ["ENTER"]])
        self.assertEqual(res, {"a": "", "button": "ok"})
        self.assertTrue(any(f.find("R&D") for f in frames))

    def test_a_strip_too_long_for_the_box_takes_more_rows(self):
        titles = ["Page number %d" % i for i in range(1, 8)]
        pages = [{"title": t, "fields": [{"id": t, "kind": "text", "label": t[-1:] + "!"}]}
                 for t in titles]
        _res, frames, _app = _paged([[]], pages, size=(60, 24))
        at = [_shown(frames).find(t) for t in titles]
        self.assertGreater(len({y for _x, y in at}), 1)
        _res, frames, _app = _paged([_click(*at[-1])], pages, size=(60, 24))
        self.assertIsNotNone(_shown(frames).find("7!"))

    def test_bad_specs(self):
        app = App(cols=80, rows=24)
        text = {"id": "a", "kind": "text"}
        for fields, pages in (
                ((), []), ([text], [{"title": "P", "fields": []}]),
                ((), [{"title": "P", "fields": [text], "enabled": False}]),
                ((), [{"title": "P", "fields": [text]}, {"title": "Q", "fields": [text]}]),
                ((), [{"id": "a", "title": "P", "fields": [text]}]),
                ([{"kind": "row", "fields": [text]}], None),
                ([{"kind": "row", "fields": [text, {"kind": "label", "label": "x"}]}], None),
                ([{"id": "s", "kind": "select"}], None)):
            with self.subTest(fields=fields, pages=pages), self.assertRaises(ValueError):
                dialogs.form_dialog(app, "t", fields, pages=pages)


class TestSelect(unittest.TestCase):
    def test_every_key_that_opens_the_list(self):
        for key in ("ENTER", " ", "F4", "ALT_DOWN"):
            res, frames, _app = _paged([[key], ["DOWN"], ["DOWN"], ["ENTER"], ["TAB"], ["ENTER"]],
                                       _pages())
            self.assertEqual(res, dict(ALL, kind="ftp", button="ok"), key)
            self.assertTrue(any(f.find("SFTP over SSH") and f.find("SCP") and f.find("Host")
                                for f in frames))

    def test_the_text_is_shown_and_the_list_starts_at_the_choice(self):
        pages = _pages()
        pages[0]["fields"][0]["value"] = "scp"
        res, frames, _app = _paged([["F4"], ["DOWN"], ["ENTER"]], pages)
        self.assertEqual(res, "still open")
        frame = _shown(frames)
        self.assertIn("Plain FTP", frame.row(frame.find("Protocol")[1]))
        self.assertIn("▾", frame.row(frame.find("Protocol")[1]))
        self.assertIsNone(frame.find("SCP"))

    def test_a_click_opens_and_picks_and_escape_leaves_it(self):
        frame = _shown(_paged([[]], _pages())[1])
        x, y = frame.find("SFTP over")
        listed = _paged([_click(x, y)], _pages())[1]
        px, py = next(f for f in reversed(listed) if f.find("Plain FTP")).find("Plain FTP")
        res = _paged([_click(x, y), _click(px, py), ["TAB"], ["ENTER"]], _pages())[0]
        self.assertEqual(res["kind"], "ftp")
        res = _paged([_click(x, y), ["DOWN"], ["ESCAPE"], ["TAB"], ["ENTER"]], _pages())[0]
        self.assertEqual(res["kind"], "sftp")

    def test_a_form_without_pages_takes_it_too(self):
        fields = [{"id": "s", "kind": "select", "label": "S", "choices": ["one", "two"]}]
        self.assertEqual(_form(fields, [["F4"], ["DOWN"], ["ENTER"], ["TAB"], ["ENTER"]])[0],
                         {"s": "two", "button": "ok"})


class TestRow(unittest.TestCase):
    def test_two_fields_share_a_line(self):
        _res, frames, _app = _paged([[]], _pages(), size=(80, 24))
        frame = _shown(frames)
        (hx, hy), (px, py) = frame.find("Host name"), frame.find("Port number")
        self.assertEqual(hy, py)
        self.assertLess(hx, px)
        # a click goes into the field it is on, and Tab from one to the next
        edge = frame.row(py).index("▏", px)
        res = _paged([_click(edge + 3, py), ["1"], ["BACKTAB"], ["END"], ["x"], ["TAB"], ["2"],
                      ["ENTER"]], _pages(), size=(80, 24))[0]
        self.assertEqual((res["host"], res["port"]), ("hx", "2212"))

    def test_a_narrow_screen_puts_them_below_each_other(self):
        _res, frames, _app = _paged([[]], _pages(), size=(40, 24))
        frame = _shown(frames)
        self.assertEqual(frame.find("Host name")[1] + 1, frame.find("Port number")[1])

    def test_a_group_is_a_rule_across_the_form(self):
        frame = _shown(_paged([["CTRL_PGDN"]], _pages())[1])
        row = frame.row(frame.find("Times")[1]).strip(" ·")
        self.assertEqual((row[0], row[-1]), ("├", "┤"))
        self.assertEqual(set(row[1:-1].replace(" Times ", "")), {"─"})


class TestEnabled(unittest.TestCase):
    @staticmethod
    def rule(values, name):
        ftp = values["kind"] == "ftp"
        return {("enabled", "off"): ftp, ("enabled", "more"): not ftp, ("enabled", "host"): not ftp}

    def test_on_change_switches_fields_and_pages(self):
        ftp = [["F4"], ["END"], ["ENTER"]]
        # the page "Closed" opens, "More" is skipped; so is the field "host"
        res, frames, _app = _paged(ftp + [["TAB"], ["END"], ["1"], ["CTRL_PGDN"], [" "],
                                          ["CTRL_PGDN"], ["TAB"], ["ENTER"]],
                                   _pages(), on_change=self.rule)
        self.assertEqual(res, dict(ALL, kind="ftp", port="221", tls=False, button="ok"))
        self.assertFalse(any(f.find("Host wait") for f in frames))
        # and back
        res = _paged(ftp + [["F4"], ["HOME"], ["ENTER"], ["TAB"], ["END"], ["x"], ["ENTER"]],
                     _pages(), on_change=self.rule)[0]
        self.assertEqual(res, dict(ALL, host="hx", button="ok"))

    def test_the_text_of_a_field_that_is_off_is_dim(self):
        def ink(batches):
            frame = _shown(_paged(batches, _pages(), on_change=self.rule)[1])
            x, y = frame.find("Host name")
            return frame.cell(x, y)[1], frame.cell(frame.row(y).index("▏") + 1, y)[:2]

        self.assertEqual(ink([[]]), ("label", ("h", "inputFg")))
        self.assertEqual(ink([["F4"], ["END"], ["ENTER"]]), ("textMuted", ("h", "textMuted")))

    def test_the_focus_leaves_what_is_switched_off(self):
        fields = [{"id": "a", "kind": "check"}, {"id": "b", "kind": "check"},
                  {"id": "c", "kind": "check"}]
        for name, want in (("a", {"a": True, "b": True, "c": False}),
                           ("b", {"a": True, "b": False, "c": False})):
            app = App(cols=80, rows=24)
            form = dialogs._FormDialog(app, "t", fields, None, None,
                                       lambda v, i, name=name: {("enabled", name): False})
            form._event(" ")
            if name == "a":
                form._event(" ")
            self.assertEqual(form.values(), want)
            self.assertNotIn(name, [form.fields[i]["id"] for k, i in form.stops if k == "field"])

    def test_the_shown_page_is_switched_off(self):
        pages = [{"id": "p", "title": "P", "fields": [{"id": "a", "kind": "check"}]},
                 {"id": "q", "title": "Q", "fields": [{"id": "b", "kind": "check"}]}]
        res = _paged([[" "], [" "], ["ENTER"]], pages,
                     on_change=lambda v, i: {("enabled", "p"): False})[0]
        self.assertEqual(res, {"a": True, "b": True, "button": "ok"})

    def test_an_unknown_name_is_a_value_error(self):
        form = dialogs._FormDialog(App(cols=80, rows=24), "t", [{"id": "a", "kind": "check"}],
                                   None, None, lambda v, i: {("enabled", "nope"): True})
        with self.assertRaisesRegex(ValueError, "nope"):
            form._event(" ")


class TestLongLabels(unittest.TestCase):
    """A session form on 80 by 24 cells in the two languages with the longest
    words: every text is whole and inside the frame."""

    TEXTS = {
        "de": {"tabs": ["Sitzung", "Verzeichnisse", "Verbindung", "SSH", "Verschlüsselung"],
               "select": "Übertragungsprotokoll", "choice": "SFTP (SSH-Dateiübertragung)",
               "host": "Rechnername", "port": "Portnummer", "group": "Anmeldung",
               "pw": "Kennwort", "save": "Kennwort speichern",
               "key": "Datei des privaten Schlüssels", "dir": "Entferntes Startverzeichnis",
               "buttons": ["Speichern", "Verbinden", "Abbrechen"]},
        "hu": {"tabs": ["Munkamenet", "Könyvtárak", "Kapcsolat", "SSH", "Titkosítás"],
               "select": "Átviteli protokoll", "choice": "SFTP (SSH fájlátvitel)",
               "host": "Kiszolgáló neve", "port": "Kapu száma", "group": "Bejelentkezés",
               "pw": "Jelszó", "save": "Jelszó megjegyzése",
               "key": "A titkos kulcs fájlja", "dir": "Távoli kezdőkönyvtár",
               "buttons": ["Mentés", "Kapcsolódás", "Mégse"]},
    }

    def setUp(self):
        self.addCleanup(i18n.load, i18n.lang)

    def test_nothing_is_cut(self):
        for lang, t in self.TEXTS.items():
            i18n.load(lang)
            pages = [
                {"title": t["tabs"][0], "fields": [
                    {"id": "kind", "kind": "select", "label": t["select"],
                     "choices": [("sftp", t["choice"])]},
                    {"kind": "row", "fields": [
                        {"id": "host", "kind": "text", "label": t["host"], "value": "192.0.2.10"},
                        {"id": "port", "kind": "text", "label": t["port"], "value": "65535",
                         "width": 5}]},
                    {"kind": "group", "label": t["group"]},
                    {"kind": "row", "fields": [
                        {"id": "pw", "kind": "password", "label": t["pw"]},
                        {"id": "save", "kind": "check", "label": t["save"]}]},
                    {"id": "key", "kind": "text", "label": t["key"]}]},
                {"title": t["tabs"][1], "fields": [
                    {"id": "dir", "kind": "text", "label": t["dir"]}]},
            ] + [{"title": tab, "fields": []} for tab in t["tabs"][2:]]
            for page, wanted in enumerate((
                    [t[k] for k in ("select", "choice", "host", "port", "group", "pw", "save",
                                    "key")] + ["192.0.2.10", "65535"], [t["dir"]])):
                with self.subTest(lang=lang, page=page):
                    _res, frames, _app = _paged([["CTRL_PGDN"]] * page + [[]], pages,
                                                size=(80, 24), buttons=t["buttons"])
                    frame = _shown(frames, t["buttons"][0])
                    text = frame.text()
                    for part in wanted + t["tabs"] + t["buttons"] + [
                            i18n.t("dialog.pages.hint")]:
                        self.assertIn(part, text)
                    self.assertNotIn("…", text)
                    top = next(y for y in range(24) if "┌" in frame.row(y))
                    end = next(y for y in range(24) if "└" in frame.row(y))
                    left, right = frame.row(top).index("┌"), frame.row(top).index("┐")
                    for y in range(top + 1, end):
                        row = frame.row(y)
                        self.assertIn(row[left] + row[right], ("││", "├┤"), row)
                        self.assertEqual((row[:left] + row[right + 1:]).strip(" ·"), "")


if __name__ == "__main__":
    unittest.main()
