"""pathfield: the path helpers and PathField.

The lookups run on real threads against a small stand-in for the app: its
clock is moved by hand and its posted answers are run one at a time, so a slow
disk is a scanner that waits on an event. CONUI_CONFIG points into a temporary
folder.
"""
import errno
import json
import os
import queue
import shutil
import sys
import tempfile
import threading
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import designer, i18n, pathfield, spec  # noqa: E402
from console_ui.app import App  # noqa: E402
from console_ui.pathfield import PathField, PathInfo, clean, matches, probe, resolve  # noqa: E402
from console_ui.screen import Screen  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from console_ui.widgets import REGISTRY  # noqa: E402

from files_fakes import Links  # noqa: E402

SEP = os.sep
NT = os.name == "nt"


class Timer:
    def __init__(self, when, fn, args):
        self.when, self.fn, self.args = when, fn, args
        self.cancelled = False

    def cancel(self):
        self.cancelled = True


class FakeApp:
    """The parts of ``App`` a PathField uses."""
    _CONTINUE = object()

    def __init__(self, focus=None):
        self.now, self.timers, self.overlay = 0.0, [], None
        self.posted = queue.Queue()
        self.started = 0
        self.focus = focus
        self.screen = Screen(80, 24)
        self.palette = None
        self.script = None              # what the user does in a modal
        self.picks = []                 # calls of file_dialog
        self.named = []                 # the other arguments of these calls
        self.pick = None                # what file_dialog returns

    def focused(self):
        return self.focus

    def invalidate(self):
        pass

    def call_later(self, secs, fn, *args):
        self.timers.append(Timer(self.now + secs, fn, args))
        return self.timers[-1]

    def run_worker(self, fn, *args, on_done=None, on_error=None):
        self.started += 1

        def body():
            try:
                got = fn(None, *args)
            except Exception as e:  # noqa: BLE001
                self.posted.put((on_error, e))
            else:
                self.posted.put((on_done, got))
        threading.Thread(target=body, daemon=True).start()

    def file_dialog(self, title, start=".", mode="open", filters=None, **more):
        self.picks.append((title, start, mode, filters))
        self.named.append(more)
        return self.pick

    def modal(self, handle, draw, finished=None):
        return self.script(handle, finished)

    # -- the test's side
    def advance(self, secs):
        self.now += secs
        due = [t for t in self.timers if t.when <= self.now + 1e-9]
        self.timers = [t for t in self.timers if t not in due]
        for t in due:
            if not t.cancelled:
                t.fn(*t.args)

    def answer(self, n=1):
        for _ in range(n):
            fn, got = self.posted.get(timeout=5)
            fn(got, self)


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.patch(mock.patch.dict(os.environ, {
            "CONUI_CONFIG": os.path.join(self.dir, "conf", "config.json")}))
        lang = i18n.lang
        i18n.load("en")
        self.addCleanup(i18n.load, lang)

    def patch(self, patcher):
        value = patcher.start()
        self.addCleanup(patcher.stop)
        return value

    def make(self, *names):
        """Files, and folders for the names that end in a slash."""
        for name in names:
            path = os.path.join(self.dir, *name.split("/"))
            if name.endswith("/"):
                os.makedirs(path, exist_ok=True)
            else:
                with open(path, "w") as f:
                    f.write("x")

    def field(self, value="", mode="open", **kw):
        kw.setdefault("base", self.dir)
        f = PathField(2, 1, kw.pop("w", 40), value, mode, **kw)
        app = FakeApp(f)
        return f, app

    def type(self, f, app, text):
        for ch in text:
            f.on_key(ch, app)

    def settled(self, f, app):
        """Let the pause pass and the one answer arrive."""
        app.advance(0.15)
        app.answer()

    def labels(self, f):
        return [it["label"] for it in f._menu.main.items]

    def hang(self, dead):
        """``probe`` waits for the event returned while ``dead`` is in the
        path; the second value lists the paths asked for."""
        gate = threading.Event()
        self.addCleanup(gate.set)
        real, asked = probe, []

        def slow(path):
            asked.append(path)
            if dead in path:
                gate.wait(5)
                return PathInfo("denied", reason="gone")
            return real(path)

        self.patch(mock.patch.object(pathfield, "probe", slow))
        return gate, asked

    def row(self, f, app, dy=0, focused=True):
        f.draw(app.screen, None, app, focused)
        i = (f.y + dy) * app.screen.cols + f.x
        return app.screen.ch[i:i + f.w]


class HelperTests(Base):
    def test_clean(self):
        self.assertEqual(clean('"C:\\a b\\c.txt"'), "C:\\a b\\c.txt")
        self.assertEqual(clean("  x "), "x")
        self.assertEqual(clean('"x'), '"x')
        self.assertEqual(clean('x"'), 'x"')
        self.assertEqual(clean('"'), '"')
        self.assertEqual(clean(' "a" '), "a")

    def test_resolve(self):
        self.assertEqual(resolve("", self.dir), "")
        self.assertEqual(resolve("  "), "")
        self.assertEqual(resolve("a/../b", self.dir), os.path.join(self.dir, "b"))
        self.assertEqual(resolve(self.dir, "elsewhere"), self.dir)
        self.assertEqual(resolve("x"), os.path.abspath("x"))
        with mock.patch.dict(os.environ, {"HOME": self.dir, "USERPROFILE": self.dir}):
            self.assertEqual(resolve("~"), self.dir)
            self.assertEqual(resolve("~/x", "base"), os.path.join(self.dir, "x"))
            self.assertEqual(resolve("x", "~"), os.path.join(self.dir, "x"))

    def test_resolve_takes_any_text(self):
        for text in ("a\0b", "~a\0b", "\udc80", "x" * 5000, "\\\\", "//", ":", "~"):
            self.assertIsInstance(resolve(text, self.dir), str)

    @unittest.skipUnless(NT, "drives and lock files of Windows")
    def test_resolve_on_windows(self):
        self.assertEqual(resolve("C:"), "C:\\")
        self.assertEqual(resolve("C:", self.dir), "C:\\")
        self.assertEqual(resolve("~$a.docx", self.dir), os.path.join(self.dir, "~$a.docx"))

    def test_probe(self):
        self.make("a.txt", "sub/")
        got = probe(os.path.join(self.dir, "a.txt"))
        self.assertEqual((got.kind, got.size), ("file", 1))
        self.assertIsInstance(got.mtime, float)
        self.assertEqual(probe(self.dir).kind, "dir")
        self.assertEqual(probe(os.path.join(self.dir, "no")).kind, "missing")
        self.assertEqual(probe(os.path.join(self.dir, "no", "x")).kind, "no_parent")
        self.assertEqual(probe(os.path.join(self.dir, "a.txt", "x")).kind, "no_parent")
        bad = probe(os.path.join(self.dir, "a\0b"))
        self.assertEqual(bad.kind, "bad")
        self.assertTrue(bad.reason)
        self.assertEqual(probe("").kind, "bad")

    def test_probe_denied(self):
        with mock.patch("os.stat", side_effect=PermissionError(errno.EACCES, "Access is denied")):
            self.assertEqual(probe(self.dir), PathInfo("denied", None, None, "Access is denied"))

    def test_probe_a_drive_that_is_not_ready(self):
        # Windows reports it as errno 13, a dead share as errno 22
        for number in (errno.EACCES, errno.EINVAL):
            error = OSError(number, "The device is not ready")
            error.winerror = 21
            with mock.patch("os.stat", side_effect=error):
                got = probe(self.dir)
            self.assertEqual((got.kind, got.reason), ("denied", "The device is not ready"))

    def test_probe_and_matches_never_raise(self):
        for text in ("a\0b", "\udc80", "x" * 5000, "x/" * 5000, "a\0b/c", "\udc80/x",
                     "a<b", ":", "\\\\", "~a\0b"):
            for mode in ("open", "dir", "save"):
                self.assertIsInstance(matches(text, self.dir, mode), list)
            self.assertIsInstance(probe(resolve(text, self.dir)), PathInfo)
            self.assertIsInstance(probe(text), PathInfo)
        self.assertEqual(probe(os.path.join(self.dir, "x" * 5000)).kind, "bad")

    @unittest.skipUnless(NT, "a name Windows refuses")
    def test_probe_a_name_windows_refuses(self):
        self.assertEqual(probe(os.path.join(self.dir, "a<b")).kind, "bad")

    def test_probe_a_root_that_is_not_there(self):
        with mock.patch("os.stat", side_effect=FileNotFoundError(errno.ENOENT, "gone")):
            self.assertEqual(probe(os.path.abspath(SEP)).kind, "no_parent")

    def test_matches_keep_the_form_typed(self):
        self.make("website/", "webshop/", "other/")
        both = ["webshop" + SEP, "website" + SEP]
        self.assertEqual(matches("we", self.dir), both)
        full = os.path.join(self.dir, "we")
        self.assertEqual(matches(full), [os.path.join(self.dir, b) for b in both])
        with mock.patch.dict(os.environ, {"HOME": self.dir, "USERPROFILE": self.dir}):
            self.assertEqual(matches("~/we"), ["~/webshop/", "~/website/"])
            self.assertIn("~" + SEP + "website" + SEP, matches("~"))
        self.assertEqual(matches("./we", self.dir), ["./webshop/", "./website/"])
        self.assertEqual(matches('"we', self.dir), both)
        self.assertEqual(matches("nosuch/we", self.dir), [])

    def test_matches_modes_and_filters(self):
        self.make("web.d/", "web.py", "web.txt")
        folder = "web.d" + SEP
        self.assertEqual(matches("we", self.dir), [folder, "web.py", "web.txt"])
        self.assertEqual(matches("we", self.dir, "dir"), [folder])
        self.assertEqual(matches("we", self.dir, "save"), [folder, "web.py", "web.txt"])
        filters = [("Python", "*.py;*.pyw")]
        self.assertEqual(matches("we", self.dir, "open", filters), [folder, "web.py"])
        filters.append(("Text", "*.txt"))
        self.assertEqual(matches("we", self.dir, "open", filters),
                         [folder, "web.py", "web.txt"])

    def test_matches_leave_hidden_names_out_until_one_is_typed(self):
        self.make("a", ".env")
        self.assertEqual(matches("", self.dir), ["a"])
        self.assertEqual(matches(".", self.dir), [".env"])

    def test_matches_keep_a_space_typed_at_the_end(self):
        self.make("my files/", "mydocs/")
        self.assertEqual(matches("my ", self.dir), ["my files" + SEP])

    @unittest.skipUnless(NT, "names differ by case only on POSIX")
    def test_matches_ignore_case_on_windows(self):
        self.make("Website/")
        self.assertEqual(matches("we", self.dir), ["Website\\"])


class LinkTests(Base):
    def test_the_names_a_text_has_itself(self):
        def names(*parts):
            return {os.path.normcase(os.path.join(self.dir, *parts[:n + 1]))
                    for n in range(len(parts))}

        whole = pathfield._names(self.dir)
        for text, want in (("a", names("a")), ("a" + SEP + "b", names("a", "b")),
                           (os.path.join("..", os.path.basename(self.dir), "a"), names("a")),
                           (".", set()), ("..", set()), ("", set()),
                           ('"%s"' % self.dir, whole),
                           (os.path.splitdrive(self.dir)[1], whole),
                           (os.path.splitdrive(self.dir)[0] + "a", names("a")),
                           ("~", pathfield._names(os.path.expanduser("~")))):
            with self.subTest(text):
                self.assertEqual(pathfield._typed_names(text, self.dir), want)

    def test_a_link_that_is_not_followed_is_no_match(self):
        self.make("web/", "west.txt")
        at = os.path.join(self.dir, "weir")
        found = Links({at: "dir"}).start(self)
        self.assertEqual(matches("we", self.dir, links=False), ["web" + SEP, "west.txt"])
        self.assertEqual(matches("we", self.dir, links=lambda path: path != at),
                         ["web" + SEP, "west.txt"])
        self.assertEqual(found.asked, [])
        asked = len(found.asked)        # the folder itself, when it is not the caller's
        self.assertEqual(matches("web" + SEP, self.dir, links=False, named=()), [])
        self.assertEqual(len(found.asked), asked)
        self.assertEqual(matches("we", self.dir, links=lambda path: path == at),
                         ["web" + SEP, "weir" + SEP, "west.txt"])
        self.assertEqual(found.asked, [at])


class GhostTests(Base):
    def setUp(self):
        super().setUp()
        self.make("website/", "webshop/")

    def test_ghost_after_the_pause(self):
        f, app = self.field()
        self.type(f, app, "we")
        app.advance(0.14)
        self.assertEqual((f.ghost, app.started), ("", 0))
        app.advance(0.01)
        app.answer()
        self.assertEqual(f.ghost, "bshop" + SEP)
        self.assertEqual("".join(self.row(f, app)).split()[0], "▏webshop" + SEP)
        f.on_key("RIGHT", app)
        self.assertEqual((f.value, f.caret, f.ghost), ("webshop" + SEP, 8, ""))
        f.on_key("CTRL_Z", app)
        self.assertEqual(f.value, "we")

    def test_each_key_starts_the_pause_again(self):
        f, app = self.field()
        f.on_key("w", app)
        app.advance(0.1)
        f.on_key("e", app)
        app.advance(0.1)
        self.assertEqual(app.started, 0)
        app.advance(0.05)
        self.assertEqual(app.started, 1)

    def test_end_and_tab_take_it(self):
        for take in (lambda f, app: f.on_key("END", app),
                     lambda f, app: self.assertIsNone(f.capture(app, "TAB"))):
            f, app = self.field()
            said = []
            f.on_change = lambda value, app: said.append(value)
            self.type(f, app, "we")
            self.settled(f, app)
            take(f, app)
            self.assertEqual(f.value, "webshop" + SEP)
            self.assertEqual(said, ["w", "we", "webshop" + SEP])

    def test_tab_moves_on_without_a_ghost_or_the_focus(self):
        f, app = self.field()
        self.assertEqual(f.capture(app, "TAB"), "TAB")
        self.assertFalse(f.take_ghost())
        self.type(f, app, "we")
        self.settled(f, app)
        self.assertEqual(f.capture(app, "x"), "x")
        app.focus = None
        self.assertEqual(f.capture(app, "TAB"), "TAB")
        self.assertEqual(f.value, "we")

    def test_a_caret_inside_the_text_hides_it(self):
        f, app = self.field()
        self.type(f, app, "we")
        self.settled(f, app)
        f.on_key("LEFT", app)
        self.assertEqual(f.ghost, "")
        f.on_key("RIGHT", app)
        self.assertEqual((f.value, f.ghost), ("we", "bshop" + SEP))
        f.on_key("SHIFT_HOME", app)
        self.assertEqual(f.ghost, "")

    def test_no_ghost_when_the_text_exists(self):
        self.make("web")
        for check in (True, False):
            f, app = self.field(check=check)
            self.type(f, app, "web")
            self.settled(f, app)
            self.assertEqual(f.ghost, "")
        f, app = self.field()
        self.type(f, app, "webshop" + SEP)
        self.settled(f, app)
        self.assertEqual(f.ghost, "")

    def test_no_ghost_for_a_text_the_program_set(self):
        f, app = self.field("we")
        self.row(f, app)
        self.settled(f, app)
        self.assertEqual((f.ghost, f.ok), ("", False))

    def test_a_late_answer_is_dropped(self):
        gate = threading.Event()
        self.addCleanup(gate.set)
        real = probe

        def slow(path):
            if path.endswith("we"):
                gate.wait(5)
                return PathInfo("file")
            return real(path)

        self.patch(mock.patch.object(pathfield, "probe", slow))
        f, app = self.field()
        self.type(f, app, "we")
        app.advance(0.15)
        self.type(f, app, "bsi")
        app.advance(0.15)               # the same place: it waits
        self.assertEqual((app.started, f.ok), (1, None))
        gate.set()
        app.answer()
        self.assertEqual((app.started, f.ghost, f.ok), (2, "", None))
        app.answer()
        self.assertEqual((f.ghost, f.ok), ("te" + SEP, False))

    def test_the_home_sign_and_a_bare_drive_have_none(self):
        with mock.patch.dict(os.environ, {"HOME": self.dir, "USERPROFILE": self.dir}):
            for text in ("~", "C:") if NT else ("~",):
                f, app = self.field(check=False)
                self.type(f, app, text)
                self.settled(f, app)
                self.assertEqual(f.ghost, "", text)

    def test_names_that_are_not_valid_text(self):
        # as Windows and POSIX can have them; what is drawn must encode
        raw = "a\udc80b"
        with mock.patch.object(pathfield, "matches", lambda *a: [raw, "ac"]):
            f, app = self.field(check=False)
            self.type(f, app, "a")
            self.settled(f, app)
            self.assertEqual(f.ghost, "\udc80b")
            "".join(self.row(f, app)).encode("utf-8")
            app.script = lambda handle, finished: (
                "".join(self.labels(f)).encode("utf-8"), handle("ENTER"))[1]
            self.patch(mock.patch.object(pathfield, "GRACE", 5))
            f.on_key("DOWN", app)
        self.assertEqual(f.value, raw)
        self.assertEqual(f.path, os.path.join(self.dir, raw))
        "".join(self.row(f, app)).encode("utf-8")
        f, app = self.field(os.path.join("no", raw, "x"))
        f.h = 2
        self.row(f, app)
        self.settled(f, app)
        self.assertIn("No folder", f.error)
        f.error.encode("utf-8")
        "".join(self.row(f, app) + self.row(f, app, 1)).encode("utf-8")


class SlotTests(Base):
    """Lookups that hang. A share on Windows, a mount point elsewhere."""
    DEAD = "\\\\dead\\share\\" if NT else "/mnt/dead/"

    def test_places(self):
        place = pathfield._place
        if NT:
            for text, want in (("C:\\a\\b", "c:"), ("c:/x", "c:"), ("\\\\Nas\\S\\x", "\\\\nas\\s"),
                               ("//nas/s/y/z", "\\\\nas\\s"), ("\\\\?\\UNC\\nas\\s\\x", "\\\\nas\\s"),
                               ("\\\\?\\C:\\x", "c:"), ("\\\\nas", "\\\\"), ("\\\\nas\\s", "\\\\")):
                self.assertEqual(place(text), want, text)
            self.assertEqual(place("x", "D:\\y"), "d:")
        else:
            for text, want in (("/mnt/nas/a/b", "/mnt/nas"), ("/home/me", "/home/me"),
                               ("/", "/"), ("/etc", "/etc"), ("//mnt/nas/x", "/mnt/nas")):
                self.assertEqual(place(text), want, text)
            self.assertEqual(place("x/y/z", "/a"), "/a/x")
            with mock.patch("os.path.expanduser", side_effect=AssertionError("asked")):
                self.assertEqual(place("~nas/x"), "~nas")
                self.assertEqual(place("x", "~nas/y"), "~nas")

    def test_a_dead_place_does_not_hold_up_another(self):
        self.make("website/", "webshop/")
        gate, asked = self.hang("dead")
        f, app = self.field()
        self.type(f, app, self.DEAD)
        app.advance(0.15)
        f.verify(app, lambda info: self.fail("replaced"))
        self.assertEqual(app.started, 2)
        f.on_key("SHIFT_HOME", app)
        self.type(f, app, "we")
        self.settled(f, app)
        self.assertEqual((f.ghost, f.ok), ("bshop" + SEP, False))
        got = []
        f.verify(app, got.append)
        app.answer()
        self.assertEqual([info.kind for info in got], ["missing"])
        gate.set()
        app.answer(2)                   # late, and for another text
        self.assertEqual((f.ghost, f.ok), ("bshop" + SEP, False))

    def test_a_dead_place_holds_two_threads(self):
        gate, asked = self.hang("dead")
        found = self.patch(mock.patch.object(pathfield, "matches", return_value=[]))
        f, app = self.field()
        self.type(f, app, self.DEAD)
        got = []
        for ch in "abcdefghij":
            f.on_key(ch, app)
            app.advance(0.15)
            f.verify(app, got.append)
        self.assertEqual(app.started, 2)
        gate.set()
        app.answer(4)                   # the two, then the newest of each kind
        self.assertEqual(app.started, 4)
        self.assertEqual(got, [PathInfo("denied", reason="gone")])
        self.assertTrue(asked[-1].endswith("abcdefghij"))
        self.assertIs(f.ok, False)
        # the replaced one did not go on to the matches
        self.assertEqual(found.call_count, 1)

    def test_one_slot_is_kept_for_verify(self):
        gate, asked = self.hang("dead")
        f, app = self.field()
        for n in range(5):
            f.on_key("SHIFT_HOME", app)
            f.on_paste(("\\\\dead%d\\s\\x" if NT else "/mnt/dead%d/x") % n, app)
            app.advance(0.15)
        self.assertEqual(app.started, 3)
        f.verify(app, lambda info: None)
        self.assertEqual(app.started, 4)

    def test_down_again_uses_the_open_lookup(self):
        gate = threading.Event()
        self.addCleanup(gate.set)
        calls = []

        def slow(*args):
            calls.append(args)
            gate.wait(5)
            return ["other"]

        self.patch(mock.patch.object(pathfield, "matches", slow))
        self.patch(mock.patch.object(pathfield, "GRACE", 0))
        f, app = self.field("ot")
        for _ in range(3):
            f.on_key("DOWN", app)
        self.assertEqual(app.started, 1)
        gate.set()
        app.answer()
        self.assertEqual((f.value, len(calls)), ("other", 1))

    def test_down_waits_for_the_lookup_of_the_text(self):
        # the automatic one is open: Down comes after it, without a pump
        self.make("other/")
        self.patch(mock.patch.object(pathfield, "GRACE", 5))
        f, app = self.field()
        self.type(f, app, "ot")
        app.advance(0.15)
        f.on_key("DOWN", app)
        self.assertEqual(f.value, "other" + SEP)

    @unittest.skipIf(NT, "the user database of POSIX")
    def test_a_users_home_is_looked_up_on_the_worker(self):
        asked = []

        def expand(text):
            asked.append(threading.current_thread())
            return text
        with mock.patch("os.path.expanduser", expand):
            f, app = self.field()
            self.type(f, app, "~nobody/x")
            self.settled(f, app)
        self.assertTrue(asked)
        self.assertNotIn(threading.current_thread(), asked)


class NetworkTests(Base):
    """A path that nobody typed does not make Windows log in somewhere."""
    PATHS = ("\\\\server\\share\\x", "//server/share/x", "\\/server/share/x",
             "/\\server\\share", "\\\\?\\UNC\\server\\share\\x", "\\\\.\\pipe\\x",
             '"\\\\server\\share\\x"')

    def setUp(self):
        super().setUp()
        self.asked = []

        def fake(path):
            self.asked.append(path)
            return PathInfo("missing")
        self.patch(mock.patch.object(pathfield, "probe", fake))
        self.patch(mock.patch.object(
            pathfield, "matches", lambda text, *a: self.asked.append(text) or []))

    def quiet(self, f, app):
        self.row(f, app)
        app.advance(0.15)
        self.row(f, app)
        app.advance(0.15)
        self.assertEqual((app.started, self.asked, f.ok, f.error), (0, [], None, ""), f.value)

    @unittest.skipUnless(NT, "network paths of Windows")
    def test_a_value_from_a_page_or_the_program(self):
        for value in self.PATHS:
            page = {"widgets": [{"kind": "pathfield", "x": 0, "y": 0, "value": value}]}
            self.quiet(spec.load_page(json.loads(json.dumps(page)))[0], FakeApp())
            f, app = self.field()
            self.row(f, app)
            f.value = value
            self.quiet(f, app)
        self.quiet(*self.field("x", base="\\\\server\\share"))
        self.quiet(*self.field("\\x", base="//server/share"))

    @unittest.skipUnless(NT, "network paths of Windows")
    def test_an_edit_or_verify_allows_it(self):
        f, app = self.field(self.PATHS[0])
        self.quiet(f, app)
        f.on_key("y", app)
        self.settled(f, app)
        self.assertEqual(self.asked[0], self.PATHS[0] + "y")
        self.assertIs(f.ok, False)
        f, app = self.field(self.PATHS[0], "save")
        self.row(f, app)
        app.advance(0.15)
        self.assertEqual((app.started, f.ok), (0, None))
        f.verify(app, lambda info: None)
        app.answer()
        self.assertIs(f.ok, True)

    @unittest.skipUnless(NT, "network paths of Windows")
    def test_a_base_the_program_changes(self):
        f, app = self.field()
        self.type(f, app, "x")
        self.settled(f, app)
        del self.asked[:]
        app.started = 0
        f.base = "\\\\server\\share"
        self.quiet(f, app)

    def test_a_text_the_program_fills_in(self):
        """It is the user's own only on the share the user had named."""
        mine = "\\\\server\\share\\x.zip"
        for typed, filled, asked in (
                ("", mine, False),
                (mine, "\\\\server\\share\\x.7z", True),
                (mine, "//SERVER/share/x.7z", True),
                (mine, "\\\\server\\other\\x.7z", False),
                (mine, "\\\\other\\share\\x.7z", False),
                # a share that is not named to its end names none
                ("\\\\server\\sha", "\\\\server\\share", False),
                # nor does a device, whose names say nothing of a place
                ("\\\\.\\pipe\\x", "\\\\.\\pipe\\y", False),
                ("c:\\a\\x.zip", mine, False),
                ("c:\\a\\x.zip", "c:\\a\\x.7z", True)):
            with self.subTest(typed=typed, filled=filled):
                del self.asked[:]
                f, app = self.field()
                said = []
                f.on_change = lambda value, app: said.append(value)
                if typed:
                    f.on_paste(typed, app)
                f._fill(filled, app)
                self.assertEqual((f.value, f.caret), (filled, len(filled)))
                self.assertEqual(said, [t for t in (typed, filled) if t])
                app.advance(0.15)               # not drawn yet: it looks by itself
                self.assertEqual(app.started, int(asked or not NT))
                if app.started:
                    app.answer()
                self.assertEqual(self.asked, [resolve(filled, self.dir)] if app.started else [])
                f._fill(filled, app)            # the same text says nothing new
                self.assertEqual((len(said), len(f._undo)), (1 + bool(typed),) * 2)
                self.assertEqual(app.timers, [])
                f.on_key("CTRL_Z", app)
                self.assertEqual(f.value, typed)

    @unittest.skipUnless(NT, "network paths of Windows")
    def test_an_undo_brings_back_whose_text_it_was(self):
        mine, theirs = self.PATHS[0], self.PATHS[5]
        f, app = self.field()
        f.on_paste(mine, app)
        f._fill(theirs, app)
        for key, value, allowed in (("CTRL_Z", mine, True), ("CTRL_Y", theirs, False),
                                    ("CTRL_Z", mine, True), ("CTRL_Y", theirs, False)):
            f.on_key(key, app)
            with self.subTest(key=key):
                self.assertEqual((f.value, f._allowed()), (value, allowed))
        app.advance(0.15)
        self.assertEqual((app.started, self.asked), (0, []))
        # the same without a key, and an edit after it is the user's
        f.undo()
        self.assertTrue(f._allowed())
        f.redo()
        self.assertFalse(f._allowed())
        f.on_paste("x", app)
        self.assertEqual((f.value, f._allowed()), (theirs + "x", True))
        # both steps back: the text in between was never the user's
        for value, allowed in ((theirs, False), (mine, True)):
            f.on_key("CTRL_Z", app)
            self.assertEqual((f.value, f._allowed()), (value, allowed))

    @unittest.skipUnless(NT, "network paths of Windows")
    def test_an_undo_after_the_place_changed(self):
        """What was typed for one folder was not typed for another one."""
        f, app = self.field()
        f.on_paste("x", app)
        f.on_paste("y", app)
        f.base = "\\\\server\\share"
        f.on_key("CTRL_Z", app)
        self.assertEqual((f.value, f._allowed()), ("x", False))

    @unittest.skipUnless(NT, "network paths of Windows")
    def test_a_program_text_changed_by_the_program(self):
        f, app = self.field("\\\\server\\share\\x.zip")
        f._fill("\\\\server\\share\\x.7z", app)
        self.quiet(f, app)

    @unittest.skipUnless(NT, "network paths of Windows")
    def test_a_change_the_program_answers_with_another_text(self):
        """What ``on_change`` puts in the place of the typed text was not
        typed, by whatever way that came in."""
        for edit in (lambda f, app: f.on_key("a", app), lambda f, app: f.on_paste("a", app),
                     lambda f, app: f._put("a", app)):
            for setter in (lambda f, app: f._fill(self.PATHS[0], app),
                           lambda f, app: setattr(f, "value", self.PATHS[0])):
                f, app = self.field()

                def answer(value, app, f=f, setter=setter):
                    f.on_change = None
                    setter(f, app)
                f.on_change = answer
                edit(f, app)
                self.assertEqual(f.value, self.PATHS[0])
                self.quiet(f, app)

    @unittest.skipIf(NT, "nothing changes on POSIX")
    def test_posix_asks(self):
        f, app = self.field("//server/share/x")
        self.row(f, app)
        self.settled(f, app)
        self.assertEqual(len(self.asked), 1)

    def test_the_designer_never_asks(self):
        nested = {"kind": "tabs", "w": 40, "h": 8, "pages": [{"title": "A", "widgets": [
            {"kind": "pathfield", "x": 1, "y": 3, "value": "x"}]}]}
        design = designer.Design()
        design.doc["widgets"] = [{"kind": "pathfield", "x": 1, "y": 1, "value": "x"}, nested]
        preview = designer.Preview(design, 0, 0, 60, 20)
        app = FakeApp()
        for _ in range(2):
            preview.draw(app.screen, None, app, False)
            app.advance(0.15)
        self.assertEqual(preview.error, "")
        self.assertIn("▏x", "".join(app.screen.ch))
        self.assertEqual((app.started, app.timers), (0, []))
        # a field of a running page is not concerned
        f = PathField(0, 0, value="x")
        self.row(f, app)
        self.settled(f, app)
        self.assertEqual(app.started, 1)


class MatchTests(Base):
    def setUp(self):
        super().setUp()
        self.patch(mock.patch.object(pathfield, "GRACE", 5))

    def test_down_only_match_then_common_part_then_list(self):
        self.make("website/", "webshop/", "other/")
        f, app = self.field("ot")
        f.on_key("DOWN", app)
        self.assertEqual(f.value, "other" + SEP)
        f, app = self.field("we")
        f.on_key("DOWN", app)
        self.assertEqual(f.value, "webs")
        shown = []

        def script(handle, finished):
            shown.append(self.labels(f))
            self.assertIs(handle("i"), app._CONTINUE)
            shown.append(self.labels(f))
            self.assertFalse(finished())
            return handle("ENTER")

        app.script = script
        f.on_key("DOWN", app)
        self.assertEqual(shown, [["webshop" + SEP, "website" + SEP], ["website" + SEP]])
        self.assertEqual(f.value, "website" + SEP)

    def test_esc_keeps_the_text(self):
        self.make("website/", "webshop/")
        f, app = self.field("webs")
        app.script = lambda handle, finished: (handle("i"), handle("ESCAPE"))[1]
        f.on_key("DOWN", app)
        self.assertEqual(f.value, "websi")
        self.assertIsNone(f._menu)

    def test_the_list_follows_the_disk(self):
        self.make("website/", "website/one", "website/two", "webshop/")
        f, app = self.field("webs")

        def script(handle, finished):
            for ch in "ite" + SEP:
                handle(ch)
            self.assertEqual(self.labels(f), ["website" + SEP])
            app.posted.get(timeout=5)   # the late copy of the first answer
            self.settled(f, app)
            self.assertEqual(self.labels(f),
                             ["website" + SEP + "one", "website" + SEP + "two"])
            handle("t")                 # the new rows narrow at once, too
            self.assertEqual(self.labels(f), ["website" + SEP + "two"])
            handle("BACKSPACE")
            handle("BACKSPACE")
            handle("x")
            self.assertEqual(self.labels(f), [])
            for key in ("END", "HOME", "DOWN", "ENTER"):
                self.assertIs(handle(key), app._CONTINUE)
            self.assertFalse(finished())
            self.settled(f, app)
            self.assertTrue(finished())
            return None

        app.script = script
        f.on_key("DOWN", app)
        self.assertEqual(f.value, "websitex")

    def test_space_and_paste_go_to_the_field(self):
        self.make("my a", "my b")
        f, app = self.field("my")

        def script(handle, finished):
            handle("BACKSPACE")
            handle("y")
            handle(" ")
            handle(("PASTE", "b"))
            return handle("ENTER")

        f.on_key("DOWN", app)           # the common part: "my "
        f.on_key("BACKSPACE", app)
        self.assertEqual(f.value, "my")
        with mock.patch.object(pathfield, "matches", lambda *a: ["my a", "my b", "myc"]):
            app.script = script
            f.on_key("DOWN", app)
        self.assertEqual(f.value, "my b")

    def test_a_slow_answer_opens_nothing_after_another_key(self):
        self.make("other/")
        gate = threading.Event()
        self.addCleanup(gate.set)
        real = matches

        def slow(*args):
            gate.wait(5)
            return real(*args)

        self.patch(mock.patch.object(pathfield, "matches", slow))
        self.patch(mock.patch.object(pathfield, "GRACE", 0))
        f, app = self.field("ot")
        f.on_key("DOWN", app)
        f.on_key("LEFT", app)
        gate.set()
        app.answer()
        self.assertEqual(f.value, "ot")
        gate.clear()
        f.on_key("DOWN", app)
        self.assertEqual(f.value, "ot")
        gate.set()
        app.answer()
        self.assertEqual(f.value, "other" + SEP)

    def test_a_callback_that_raises_or_returns_none(self):
        def boom(text):
            raise OSError("gone")

        for complete in (boom, lambda text: None):
            f, app = self.field("a", complete=complete)
            f.on_key("DOWN", app)
            self.type(f, app, "b")
            app.answer()
            self.settled(f, app)
            self.assertEqual((f.value, f.ghost), ("ab", ""))

    def test_in_a_real_app(self):
        self.make("website/", "webshop/")
        f = PathField(2, 1, 40, base=self.dir)
        app = App(cols=60, rows=16)
        app.add(f)
        frames = Harness(app, size=(60, 16)).run(
            [["w", "e"], ["DOWN"], ["DOWN"], ["i"], ["ENTER"]])
        self.assertEqual(f.value, "website" + SEP)
        lists = [fr for fr in frames if fr.find("webshop" + SEP)]
        self.assertTrue(lists)
        x, y = lists[0].find("webshop" + SEP)
        self.assertGreater(y, f.y)

    def test_undo_selection_and_paste_are_those_of_a_text_field(self):
        f, app = self.field("abc", check=False)
        said = []
        f.on_change = lambda value, app: said.append(value)
        f.on_key("SHIFT_LEFT", app)
        self.assertEqual(f.copy_text(), "c")
        f.on_paste("x\ny", app)
        self.assertEqual((f.value, said), ("abx y", ["abx y"]))
        f.on_key("CTRL_Z", app)
        self.assertEqual((f.value, said), ("abc", ["abx y", "abc"]))
        f.on_click(app, 2, 0)
        self.assertEqual(f.caret, 1)
        f.on_drag(app, 3, 0)
        self.assertEqual(f.copy_text(), "b")


class CheckTests(Base):
    def check(self, value, mode):
        f, app = self.field(value, mode)
        self.row(f, app)
        self.settled(f, app)
        return f, app

    def test_marks(self):
        self.make("a.txt", "sub/")
        gone = os.path.join(self.dir, "no")
        for value, mode, ok, error in (
                ("a.txt", "open", True, ""),
                ("sub", "open", False, "This is a folder"),
                ("no.txt", "open", False, "Not found: no.txt"),
                (os.path.join("no", "x"), "open", False, "No folder " + gone),
                ("sub", "dir", True, ""),
                ("a.txt", "dir", False, "This is a file"),
                ("a.txt", "save", True, ""),
                ("new.txt", "save", True, ""),
                ("sub", "save", False, "This is a folder"),
                (os.path.join("no", "x"), "save", False, "No folder " + gone)):
            with self.subTest(value=value, mode=mode):
                f, app = self.check(value, mode)
                self.assertEqual((f.ok, f.error), (ok, error))
                self.assertEqual(self.row(f, app)[-4:], ["✓" if ok else "✗", "▕", " ", "…"])
        f, app = self.check("a\0b", "open")
        self.assertIs(f.ok, False)
        self.assertTrue(f.error.startswith("Not a valid path: "))
        denied = PathInfo("denied", reason="Access is denied")
        with mock.patch.object(pathfield, "probe", lambda path: denied):
            f, app = self.check("sub", "dir")
        self.assertEqual(f.error, "Cannot read sub: Access is denied")

    def test_an_empty_field_has_neither(self):
        for value in ("", "  "):
            f, app = self.field(value)
            row = self.row(f, app)
            app.advance(0.15)
            self.assertEqual((app.started, f.ok, f.error, f.path), (0, None, "", ""))
            self.assertNotIn("✗", row)

    def test_no_mark_while_the_answer_is_open(self):
        self.make("a", "ab")
        f, app = self.check("a", "open")
        self.assertIs(f.ok, True)
        f.on_key("b", app)
        self.assertEqual((f.ok, f.error), (None, ""))
        f.on_key("BACKSPACE", app)
        self.assertIsNone(f.ok)
        self.settled(f, app)
        self.assertIs(f.ok, True)
        f.mode = "dir"
        self.assertIsNone(f.ok)
        self.row(f, app)
        self.settled(f, app)
        self.assertEqual(f.error, "This is a file")

    def test_a_separator_at_the_end_names_a_folder(self):
        self.make("a.txt", "sub/")
        for text, mode, ok, error in (
                ("newf", "save", False, "No folder {}"), ("newf", "open", False, "No folder {}"),
                ("a.txt", "save", False, "No folder {}"), ("a.txt", "open", False, "No folder {}"),
                ("sub", "save", False, "This is a folder"), ("sub", "dir", True, ""),
                ("newf", "dir", False, "Not found: newf")):
            with self.subTest(text=text, mode=mode):
                f, app = self.check(text + SEP, mode)
                self.assertEqual((f.ok, f.error),
                                 (ok, error.format(os.path.join(self.dir, text))))
                self.assertEqual(f.path, os.path.join(self.dir, text))

    def test_another_app_asks_again(self):
        self.make("a")
        f, app = self.field("a")
        self.row(f, app)                # this app ends within the pause
        other = FakeApp(f)
        self.row(f, other)
        self.settled(f, other)
        self.assertIs(f.ok, True)
        app.advance(0.15)
        self.assertEqual(app.started, 0)

    def test_a_lookup_that_hangs_in_an_app_that_ended(self):
        gate, asked = self.hang("dead")
        f, app = self.field(os.path.join(self.dir, "dead", "x"))
        self.row(f, app)
        app.advance(0.15)
        self.assertEqual(app.started, 1)
        other = FakeApp(f)              # nobody runs the answers of the first
        f.value = "a"
        self.row(f, other)
        self.settled(f, other)
        self.assertIs(f.ok, False)

    def test_the_current_directory_counts_where_it_matters(self):
        self.make("sub/", "sub/a")
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        os.chdir(os.path.join(self.dir, "sub"))
        f, app = self.field("a", base=None)
        self.row(f, app)
        self.settled(f, app)
        self.assertIs(f.ok, True)
        os.chdir(self.dir)
        self.assertIsNone(f.ok)
        self.row(f, app)
        self.settled(f, app)
        self.assertIs(f.ok, False)
        os.chdir(cwd)                   # Windows cannot remove a current directory
        for value, kw in (("a", {}), (self.dir, {"base": None}), ("", {"base": None}),
                          ("a", {"base": None, "check": False})):
            f, app = self.field(value, **kw)
            with mock.patch("os.getcwd", side_effect=AssertionError("asked")):
                self.row(f, app)
                self.row(f, app)

    def test_the_hint_names_f4_only_when_it_works(self):
        f, app = self.field()
        self.assertIn("F4", App._status_hint(f)[0])
        f.browse = False
        for lang in ("en", "de", "hu", "es", "fr"):
            i18n.load(lang)
            text = App._status_hint(f)[0]
            self.assertTrue("↓" in text and "F4" not in text, text)

    def test_check_false_never_probes(self):
        self.make("website/")
        with mock.patch.object(pathfield, "probe") as asked:
            f, app = self.field("x", check=False)
            self.row(f, app)
            app.advance(0.15)
            self.assertEqual(app.started, 0)
            f.on_key("BACKSPACE", app)
            self.type(f, app, "we")
            self.settled(f, app)
            asked.assert_not_called()
        self.assertEqual((f.ghost, f.ok, f.error), ("bsite" + SEP, None, ""))

    def test_the_message_is_on_the_row_below(self):
        f, app = self.check("no.txt", "open")
        f.h = 2
        self.assertIn("Not found: no.txt", "".join(self.row(f, app, 1)))

    def test_complete_callback_turns_check_and_browse_off(self):
        f, app = self.field(complete=lambda text: ["host:/a", "host:/b"])
        self.assertEqual((f.check, f.browse), (False, False))
        self.type(f, app, "host:/")
        self.settled(f, app)
        self.assertNotIn("…", self.row(f, app))
        self.type(f, app, "b")
        self.assertEqual(f.ghost, "")
        f, app = self.field(complete=lambda text: [], check=True, browse=True)
        self.assertEqual((f.check, f.browse), (True, True))
        f, app = self.field()
        self.assertEqual((f.check, f.browse), (True, True))

    def test_browse_as_a_function(self):
        asked, answers, changed = [], ["new text", None, ""], []

        def browse(app, text):
            asked.append((app, text))
            return answers.pop(0)
        f, app = self.field('"a" -x', complete=lambda text: [], browse=browse,
                            on_change=lambda value, app: changed.append(value))
        app.file_dialog = None                  # it is not called
        self.assertIn("\u2026", self.row(f, app))
        for want in ("new text", "new text", ""):
            f.browse_now(app)
            self.assertEqual((f.value, f.caret), (want, len(want)))
        self.assertEqual(asked, [(app, '"a" -x'), (app, "new text"), (app, "new text")])
        self.assertEqual(changed, ["new text", ""])

    def test_the_callback_completes_the_ghost(self):
        f, app = self.field(complete=lambda text: ["host:/alpha", "host:/beta"])
        self.type(f, app, "host:/b")
        self.settled(f, app)
        self.assertEqual(f.ghost, "eta")

    def test_no_worker_without_a_key_or_a_frame(self):
        with mock.patch("threading.Thread.start") as start:
            f = PathField(0, 0, value="x", base=self.dir)
            self.assertEqual((f.ok, f.error, f.ghost), (None, "", ""))
            self.assertEqual(f.path, os.path.join(self.dir, "x"))
            f.to_spec()
            f.draw(Screen(40, 3), None, None, False)
            f.on_key("a", None)
            f.on_key("DOWN", None)
            f.on_key("F4", None)
            start.assert_not_called()
        self.assertEqual(f.value, "xa")
        app = FakeApp(f)                # drawn in an app at last
        self.row(f, app)
        self.settled(f, app)
        self.assertIs(f.ok, False)


class VerifyTests(Base):
    def slow(self):
        gate = threading.Event()
        self.addCleanup(gate.set)
        real = probe

        def slow(path):
            gate.wait(5)
            return real(path)

        self.patch(mock.patch.object(pathfield, "probe", slow))
        return gate

    def test_verify_answers_once_on_the_apps_thread(self):
        self.make("a")
        f, app = self.field("a", check=False)
        got = []
        f.verify(app, lambda info: got.append((info.kind, threading.current_thread())))
        self.assertEqual(got, [])
        app.answer()
        self.assertEqual(got, [("file", threading.current_thread())])
        f.value = ""
        f.verify(app, lambda info: got.append(info.kind))
        app.answer()
        self.assertEqual(got[1:], ["bad"])
        self.assertTrue(app.posted.empty())

    def test_verify_updates_the_mark(self):
        f, app = self.field("a")
        self.row(f, app)
        self.settled(f, app)
        self.assertIs(f.ok, False)
        self.make("a")
        seen = []
        f.verify(app, lambda info: seen.append((info.kind, f.ok, f.error)))
        app.answer()
        self.assertEqual(seen, [("file", True, "")])
        f, app = self.field("a", check=False)
        f.verify(app, lambda info: None)
        app.answer()
        self.assertIsNone(f.ok)

    def test_verify_keeps_the_ghost(self):
        self.make("website/")
        f, app = self.field()
        self.type(f, app, "we")
        self.settled(f, app)
        f.verify(app, lambda info: None)
        app.answer()
        self.assertEqual((f.ghost, f.ok), ("bsite" + SEP, False))

    def test_an_older_answer_does_not_undo_a_newer_mark(self):
        gate, asked = threading.Event(), threading.Event()
        self.addCleanup(gate.set)

        def slow(path):
            if not asked.is_set():
                asked.set()
                gate.wait(5)
                return PathInfo("missing")
            return PathInfo("file")

        self.patch(mock.patch.object(pathfield, "probe", slow))
        f, app = self.field()
        f.on_key("a", app)
        app.advance(0.15)
        self.assertTrue(asked.wait(5))
        f.verify(app, lambda info: None)
        app.answer()
        self.assertIs(f.ok, True)
        gate.set()
        app.answer()
        self.assertIs(f.ok, True)

    def test_an_older_verify_does_not_undo_a_newer_mark(self):
        gate, asked = threading.Event(), threading.Event()
        self.addCleanup(gate.set)

        def slow(path):
            if not asked.is_set():      # verify's probe
                asked.set()
                gate.wait(5)
                return PathInfo("missing")
            return PathInfo("file")

        self.patch(mock.patch.object(pathfield, "probe", slow))
        f, app = self.field()
        f.on_key("a", app)
        got = []
        f.verify(app, got.append)
        self.assertTrue(asked.wait(5))
        app.advance(0.15)               # the field's own look, asked later
        app.answer()
        self.assertIs(f.ok, True)
        gate.set()
        app.answer()
        self.assertEqual([info.kind for info in got], ["missing"])
        self.assertIs(f.ok, True)
        self.assertEqual(f.error, "")

    def test_only_the_newest_verify_is_answered(self):
        self.make("a", "b/")
        gate = self.slow()              # one place: the second waits
        f, app = self.field("a")
        got = []
        f.verify(app, lambda info: got.append(("a", info.kind)))
        f.value = "b"
        f.verify(app, lambda info: got.append(("b", info.kind)))
        gate.set()
        app.answer(2)
        self.assertEqual(got, [("b", "dir")])

    def test_the_newest_is_answered_also_when_the_text_changed(self):
        self.make("a")
        gate = self.slow()
        f, app = self.field("a")
        got = []
        f.verify(app, lambda info: got.append(info.kind))
        f.value = "nothing"
        gate.set()
        app.answer()
        self.assertEqual(got, ["file"])

    def test_a_probe_that_breaks_still_answers(self):
        self.patch(mock.patch.object(pathfield, "probe", side_effect=RuntimeError("odd")))
        f, app = self.field("a")
        got = []
        f.verify(app, got.append)
        app.answer()
        self.assertEqual(got, [PathInfo("bad", None, None, "odd")])


class BrowseTests(Base):
    def test_browse_writes_an_absolute_path(self):
        self.make("sub/", "sub/a.txt")
        want = os.path.join(self.dir, "sub", "a.txt")
        filters = [("Text", "*.txt")]
        f, app = self.field(os.path.join("sub", "x"), "save", filters=filters, label="Log")
        said = []
        f.on_change = lambda value, app: said.append(value)
        f.on_key("F4", app)
        self.assertEqual(app.picks, [("Log", os.path.join(self.dir, "sub"), "save", filters)])
        self.assertEqual((f.value, said), (os.path.join("sub", "x"), []))
        app.pick = want
        f.on_click(app, f.w - 1, 0)
        self.assertEqual((f.value, f.path, said), (want, want, [want]))
        self.assertEqual(len(app.picks), 2)
        f.on_key("CTRL_Z", app)
        self.assertEqual(f.value, os.path.join("sub", "x"))

    def test_the_disk_is_asked_again_after_every_pick(self):
        new = os.path.join(self.dir, "new")
        f, app = self.field(new, "dir")
        said = []
        f.on_change = lambda value, app: said.append(value)
        self.row(f, app)
        self.settled(f, app)
        self.assertIs(f.ok, False)
        self.make("new/")
        app.pick = new
        f.on_key("F4", app)
        self.row(f, app)
        self.settled(f, app)
        self.assertEqual((f.value, f.ok, f.error, said), (new, True, "", []))

    def test_where_it_starts(self):
        sub = os.path.join(self.dir, "sub")
        for value, mode, start in (("", "open", self.dir), ("sub", "dir", sub),
                                   ("sub" + SEP, "open", sub), ("sub", "open", self.dir)):
            f, app = self.field(value, mode, title="T")
            f.browse_now(app)
            self.assertEqual(app.picks, [("T", start, mode, None)])

    def test_the_name_goes_to_the_dialog_too(self):
        self.make("sub/")
        for value, mode, more in (("sub/new.txt", "save", {"name": "new.txt"}),
                                  ("a.log", "open", {"name": "a.log"}),
                                  ('"a b.log"', "open", {"name": "a b.log"}),
                                  ("sub", "dir", {}), ("", "save", {}), ("sub/", "save", {}),
                                  (os.path.abspath(SEP), "open", {})):
            with self.subTest(value=value, mode=mode):
                f, app = self.field(value, mode)
                f.browse_now(app)
                self.assertEqual(app.named, [more])
        f, app = self.field("sub")      # known to be a folder: that is where it starts
        self.row(f, app)
        self.settled(f, app)
        f.browse_now(app)
        self.assertEqual((app.picks[0][1], app.named), (os.path.join(self.dir, "sub"), [{}]))

    def test_browse_false_has_no_button(self):
        f, app = self.field("a", browse=False)
        self.assertNotIn("…", self.row(f, app))
        self.assertFalse(f.on_key("F4", app))
        f.on_click(app, f.w - 1, 0)
        self.assertEqual(app.picks, [])

    def test_a_drag_over_the_button_only_selects(self):
        f, app = self.field("abc")
        f.on_click(app, 1, 0)
        f.on_drag(app, f.w - 1, 0)
        self.assertEqual((f.copy_text(), app.picks), ("abc", []))


class ReleaseTests(Base):
    """``release`` and ``cancel_matches``: what a dialog calls."""

    def slow(self):
        """A completion that waits for the event returned."""
        gate = threading.Event()
        self.addCleanup(gate.set)
        self.patch(mock.patch.object(pathfield, "GRACE", 0.01))

        def complete(text):
            gate.wait(5)
            return ["late"]

        return gate, complete

    def test_release_stops_the_timer(self):
        f, app = self.field()
        self.type(f, app, "we")
        f.release()
        app.advance(1)
        self.assertEqual(app.started, 0)

    def test_nothing_acts_after_release(self):
        gate, complete = self.slow()
        f, app = self.field(complete=complete, check=True)
        self.type(f, app, "l")
        app.advance(0.15)               # a lookup on a worker
        f.open_matches(app)             # one waits for it
        got = []
        f.verify(app, got.append)       # and one more on a worker
        f.release()
        gate.set()
        app.answer(app.started)
        self.assertEqual((f.value, f.ok, got, app.started), ("l", None, [], 2))

    def test_a_released_field_asks_again_when_drawn(self):
        self.make("website/")
        f, app = self.field("website", "dir")
        self.row(f, app)
        f.release()
        self.row(f, app)
        self.settled(f, app)
        self.assertIs(f.ok, True)

    def test_cancel_matches_drops_only_the_waiting_down(self):
        gate, complete = self.slow()
        f, app = self.field(complete=complete, check=True)
        self.type(f, app, "l")
        f.open_matches(app)
        f.cancel_matches(app)
        got = []
        f.verify(app, got.append)
        gate.set()
        app.answer(2)
        self.assertEqual(f.value, "l")
        self.assertEqual([info.kind for info in got], ["missing"])


class WaitTests(Base):
    """``verify(app, done, wait=True)``."""

    def test_a_quick_answer_comes_before_verify_returns(self):
        self.patch(mock.patch.object(pathfield, "GRACE", 5))
        self.make("website/")
        f, app = self.field("website", "dir")
        got = []
        f.verify(app, got.append, wait=True)
        self.assertEqual([info.kind for info in got], ["dir"])
        app.answer()                    # the worker's own report: no second call
        self.assertEqual(len(got), 1)

    def test_a_slow_answer_comes_later(self):
        self.patch(mock.patch.object(pathfield, "GRACE", 0.01))
        gate, _asked = self.hang("dead")
        f, app = self.field("dead", "dir")
        got = []
        f.verify(app, got.append, wait=True)
        self.assertEqual(got, [])
        gate.set()
        app.answer()
        self.assertEqual([info.kind for info in got], ["denied"])


class DisabledTests(Base):
    """A field that is disabled before a lookup has started."""

    def test_disabled_before_the_pause_ends(self):
        self.make("website/")
        f, app = self.field(mode="dir")
        self.type(f, app, "website")
        f.disabled = True
        app.advance(0.15)
        self.assertEqual(app.started, 0)
        f.disabled = False
        self.row(f, app)
        self.settled(f, app)
        self.assertIs(f.ok, True)

    def test_disabled_while_a_lookup_waits_for_a_slot(self):
        gate, asked = self.hang("dead")
        f, app = self.field()
        self.type(f, app, "dead1")
        app.advance(0.15)
        self.type(f, app, "2")          # the same place: waits for the first
        app.advance(0.15)
        self.assertEqual(app.started, 1)
        f.disabled = True
        gate.set()
        app.answer()
        self.assertEqual(app.started, 1)
        f.disabled = False
        self.row(f, app)
        self.settled(f, app)
        self.assertEqual((app.started, f.ok), (2, False))

    def test_down_in_a_disabled_field_asks_nothing(self):
        f, app = self.field("we")
        f.disabled = True
        f.open_matches(app)
        self.assertEqual(app.started, 0)

    def test_verify_of_a_disabled_field_is_still_answered(self):
        f, app = self.field("nope")
        f.disabled = True
        got = []
        f.verify(app, got.append)
        app.answer()
        self.assertEqual([info.kind for info in got], ["missing"])


class DrawTests(Base):
    def test_wide_names_keep_the_right_edge(self):
        for name in ("資料夾", "資料夾" * 9):
            self.make(name + "/")
            f, app = self.field(name, "dir", w=24)
            self.row(f, app)
            self.settled(f, app)
            for focused in (True, False):
                row = self.row(f, app, focused=focused)
                self.assertEqual(row[-4:], ["✓", "▕", " ", "…"])
        self.make("長い名前のフォルダー/")
        f, app = self.field("", "dir", w=16)
        self.type(f, app, "長")
        self.settled(f, app)
        self.assertEqual(f.ghost, "い名前のフォルダー" + SEP)
        self.assertEqual(self.row(f, app)[-4:], ["✗", "▕", " ", "…"])

    def test_nothing_is_painted_outside(self):
        for w in range(2, 20):
            for label in (None, "L"):
                if label and w < 4:
                    continue
                f, app = self.field("abcdef", w=w, label=label)
                f._answer = None
                app.screen.fill(0, 0, 80, 24, "#")
                self.row(f, app)
                cells = app.screen.ch[80:160]
                self.assertEqual(cells[:2] + cells[2 + w:], ["#"] * (80 - w), (w, label))

    def test_a_field_outside_the_screen_draws(self):
        self.make("website/")
        f, app = self.field()
        self.type(f, app, "we")
        self.settled(f, app)
        for f.x, f.y in ((-20, 5), (60, 5), (2, 30), (2, -1)):
            f.draw(app.screen, None, app, True)

    def test_label_is_on_the_row(self):
        f, app = self.field("a", label="Folder", w=30)
        self.assertTrue("".join(self.row(f, app)).startswith("Folder ▏a"))


class SpecTests(Base):
    def test_spec_round_trip(self):
        self.assertEqual(PathField.kind, "pathfield")
        self.assertIs(REGISTRY["pathfield"], PathField)
        f = PathField(1, 2, 40, "~/x", "dir", base="/srv", label="Folder",
                      filters=[["Text", "*.txt"]])
        f.h = 2
        doc = json.loads(json.dumps(spec.dump_page([f])))
        d = doc["widgets"][0]
        self.assertEqual((d["value"], d["mode"], d["base"], d["h"]), ("~/x", "dir", "/srv", 2))
        back = spec.load_page(doc)[0]
        self.assertIsInstance(back, PathField)
        self.assertEqual(back.to_spec(), f.to_spec())

    def test_an_unknown_mode_is_an_error(self):
        with self.assertRaises(ValueError):
            PathField(0, 0, mode="read")


if __name__ == "__main__":
    unittest.main()
