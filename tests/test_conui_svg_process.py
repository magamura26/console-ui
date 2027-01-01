"""The helper process that draws SVG files (``console_ui._svg``): when it starts
and how it ends, what it is given, and that nothing it does or says ends the app.

Most of it runs without the compiled module: a module of the test in its place
does what ``<svg>word</svg>`` tells it, inside the real helper. What the helper
itself could say wrong is said by a script of the test in its place."""
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from console_ui import _svg, _svg_helper as wire, imagefmt  # noqa: E402
from console_ui import widgets_image as W  # noqa: E402
from console_ui.imagefmt import Drawing, ImageError, decode  # noqa: E402

WINDOWS = os.name == "nt"

MODULE = '''
import os, sys, time
SVG_ABI = 1
def draw(data, size, part, seconds):
    word = data.partition(b">")[2].partition(b"<")[0].decode()
    if word == "crash":
        import faulthandler
        faulthandler._sigsegv()
    if word == "overflow":
        import faulthandler
        if os.name == "nt":     # what the system raises at the end of a stack
            faulthandler._raise_exception(faulthandler._EXCEPTION_STACK_OVERFLOW)
        faulthandler._stack_overflow()
    if word == "abort":
        os.abort()              # a failed allocation and a panic in a panic
    if word == "exit":
        os._exit(0)
    if word == "hang":
        time.sleep(600)
    if word in ("child", "stray"):      # it holds the pipes, and hangs too
        child = os.fork()
        if not child:
            if word == "stray":
                os.setsid()
            time.sleep(600)
        with open(os.path.join(os.path.dirname(__file__), "child"), "w") as f:
            f.write("%%d." %% child)
        time.sleep(600)
    if word == "raise":
        raise BaseException("x")
    if word == "memory":
        kept = bytearray(%d)
    if word == "late":
        return "SVG takes too long to draw"
    if word == "said":
        return "SVG is damaged: \\x1b[2J <b> at 3:14"
    if word == "made up":
        return "something \\x1b[2J else"
    w, h = size or (8, 4)
    if word == "none":
        return None
    if word == "short":
        return w, h, bytes(w * h * 4 - 1), 8.0, 4.0, False, False
    if word == "long":
        return w, h, bytes(w * h * 4 + 1), 8.0, 4.0, False, False
    if word == "large":
        return w + 1, h, bytes((w + 1) * h * 4), 8.0, 4.0, False, False
    if word == "endless":
        return w, h, bytes(w * h * 4), float("inf"), 4.0, False, False
    if word == "nothing":
        return 0, 0, b"", 8.0, 4.0, False, False
    return w, h, bytes([len(word)]) * (w * h * 4), 8.0, 4.0, True, False
''' % wire.MEMORY

#: A helper that is well up to its first request.
HELPER = '''
import os, struct, sys, time
def reply(number, code, w=0, h=0, flags=0, own=(8.0, 4.0), magic=b"SVG="):
    return struct.pack("<4s5I2d", magic, number, code, w, h, flags, *own)
def put(data):
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()
def ask():
    head = sys.stdin.buffer.read(64)
    if len(head) < 64:
        os._exit(0)
    sys.stdin.buffer.read(struct.unpack_from("<I", head, 20)[0])
def wait():
    sys.stdin.buffer.read()
    os._exit(0)
'''
READY = "put(reply(0, 1000, 1, os.getpid()))\n"
HELLO = READY + "ask()\n"


def svg(word):
    return ("<svg>%s</svg>" % word).encode()


class Case(unittest.TestCase):
    """Counts the processes that are started, and none is left behind."""

    def setUp(self):
        _svg.close()
        self.started = []
        real = subprocess.Popen

        def start(*args, **more):
            self.started.append(real(*args, **more))
            self.started[-1].how = args, more
            return self.started[-1]

        self.patch(_svg.subprocess, "Popen", start)
        self.addCleanup(self.none_is_left)
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.addCleanup(_svg.close)
        # a drawing here has the time it needs, also on a machine that is busy
        self.patch(imagefmt, "SVG_SECONDS", 30.0)

    def patch(self, *args, **more):
        patch = mock.patch.object(*args, **more)
        patch.start()
        self.addCleanup(patch.stop)

    def none_is_left(self):
        for process in self.started:
            process.wait(30)

    def write(self, name, text):
        path = os.path.join(self.folder.name, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path

    def module(self, text=MODULE):
        path = self.write(os.path.join("console_ui_svg", "__init__.py"), text)
        self.patch(_svg, "_find", lambda: (path, ""))
        return path

    def helper(self, text):
        self.patch(_svg, "_HELPER", self.write("helper.py", HELPER + text))

    def said(self, word, **more):
        with self.assertRaises(ImageError) as got:
            decode(svg(word), **more)
        return str(got.exception)

    def alive(self):
        return [p.pid for p in self.started if p.poll() is None]


class Deaths(Case):
    def test_each_costs_one_picture(self):
        self.module()
        for count, word in enumerate(("crash", "overflow", "abort", "exit"), 1):
            self.assertEqual(self.said(word), "SVG cannot be drawn")
            self.started[-1].wait(30)
            self.assertIsInstance(decode(svg("a")), Drawing)    # by another one
            self.assertEqual(len(self.started), count + 1)
        self.assertEqual(len(self.alive()), 1)

    def test_the_widget_says_it_and_goes_on(self):
        self.module()
        self.assertEqual(W.Image(0, 0, source=svg("abort")).error, "SVG cannot be drawn")
        self.assertIsNone(W.Image(0, 0, source=svg("a")).error or None)

    def test_a_panic_is_an_answer(self):
        self.module()
        for word in ("raise", "none"):
            self.assertEqual(self.said(word), "SVG cannot be drawn")
        self.assertEqual(len(self.started), 1)      # it was caught in there

    def test_more_memory_than_the_bound(self):
        if sys.platform == "darwin":
            self.skipTest("RLIMIT_AS is not enforced there")
        self.module()
        self.assertEqual(self.said("memory"), "SVG cannot be drawn")
        self.assertIsInstance(decode(svg("a")), Drawing)

    @unittest.skipUnless(WINDOWS, "the bound is set from outside")
    def test_a_failed_allocation_of_the_module_itself(self):
        path, why = _svg._find()
        if why:
            self.skipTest(why)
        self.patch(_svg, "MEMORY", 40 << 20)
        big = b'<svg xmlns="http://www.w3.org/2000/svg" width="4000" height="4000"/>'
        with self.assertRaisesRegex(ImageError, "^SVG cannot be drawn$"):
            decode(big)
        self.assertNotIn(self.started[0].wait(30), (0, 1))     # it did not end by itself
        self.patch(_svg, "MEMORY", wire.MEMORY)
        self.assertEqual(decode(big).w, 4000)

    def test_one_that_ended_between_two_pictures_is_followed_by_another(self):
        self.module()
        decode(svg("a"))
        self.started[0].kill()
        self.started[0].wait(30)
        self.assertEqual(decode(svg("ab")).data[:1], b"\2")
        self.assertEqual(len(self.started), 2)


class Time(Case):
    def test_a_drawing_past_its_deadline(self):
        self.module()
        decode(svg("a"))
        self.assertEqual(self.said("hang", deadline=time.monotonic() + 1.5),
                         "SVG takes too long to draw")
        self.started[0].wait(30)
        self.assertIsInstance(decode(svg("a")), Drawing)
        self.assertEqual(len(self.started), 2)

    def test_a_deadline_that_is_over_starts_nothing(self):
        self.module()
        for seconds in (0, -5):
            self.assertEqual(self.said("a", deadline=time.monotonic() + seconds),
                             "SVG takes too long to draw")
        self.assertEqual(self.started, [])

    def test_the_module_says_so_itself(self):
        # what it began may still go on in there
        self.module()
        self.assertEqual(self.said("late"), "SVG takes too long to draw")
        self.started[0].wait(30)

    def test_it_ends_when_nobody_asked_for_five_minutes(self):
        self.assertEqual(_svg.IDLE_SECONDS, 300)
        now = [1000.0]
        self.patch(_svg, "_clock", lambda: now[0])
        self.module()

        def later(seconds):
            now[0] += seconds
            with helper.changed:
                helper.changed.notify_all()

        decode(svg("a"))
        helper = _svg._helper
        later(299)
        decode(svg("a"))                # counts from here again
        later(299)
        helper.thread.join(0.2)
        self.assertEqual((len(self.alive()), helper.ended), (1, False))
        later(1)
        helper.thread.join(30)
        self.assertEqual((self.alive(), helper.ended, _svg.ready()), ([], True, False))
        decode(svg("a"))
        self.assertEqual(len(self.started), 2)

    def test_a_frame_does_not_wait_for_the_start(self):
        go = threading.Event()
        real = _svg._Helper._start
        self.patch(_svg._Helper, "_start", lambda helper: (go.wait(60), real(helper)))
        self.module()
        picture = Drawing(8, 4, bytes(128), svg("abc"), (8.0, 4.0))
        self.assertIs(picture.at(16, 8, deadline=time.monotonic() + 0.2), picture)
        self.assertTrue(picture.slow)
        self.assertEqual(self.started, [])
        self.assertIs(picture.at(16, 8, deadline=time.monotonic() + 0.2), picture)
        go.set()
        while not _svg.ready():
            time.sleep(0.01)
        larger = picture.at(16, 8, deadline=time.monotonic() + 30)
        self.assertEqual((larger.w, larger.data[:1], picture.slow), (16, b"\3", False))
        self.assertEqual(len(self.started), 1)

    def test_a_start_that_takes_longer_than_the_deadline(self):
        """It goes on, with nobody waiting, and is there for the next one."""
        go = threading.Event()
        self.addCleanup(go.set)
        real = _svg._Helper._start
        self.patch(_svg._Helper, "_start", lambda helper: (go.wait(60), real(helper)))
        self.module()
        for seconds in (1.0, 1.1):
            with self.assertRaises(ImageError) as got:
                decode(svg("a"), deadline=time.monotonic() + seconds + 0.1)
            self.assertEqual((str(got.exception), got.exception.starting), (_svg.STARTING, True))
        helper = _svg._helper
        self.assertEqual((helper.ended, helper.request), (False, None))
        with mock.patch.object(threading.Event, "wait", side_effect=KeyboardInterrupt):
            self.assertRaises(KeyboardInterrupt, decode, svg("b"))
        self.assertFalse(helper.ended)
        go.set()
        self.assertEqual(decode(svg("abc")).data[:1], b"\3")
        self.assertEqual((len(self.started), _svg._helper), (1, helper))
        self.assertFalse(ImageError("x").starting)

    def test_one_that_waits_for_its_turn(self):
        """Behind a slow start it is told so, behind a slow drawing that the
        time is over."""
        go = threading.Event()
        self.addCleanup(go.set)
        real = _svg._Helper._start
        self.patch(_svg._Helper, "_start", lambda helper: (go.wait(60), real(helper)))
        self.module()

        def second(first):
            thread = threading.Thread(target=lambda: self.said(first, deadline=time.monotonic() + 30))
            thread.start()
            while not _svg._turn.locked():
                time.sleep(0.01)
            with self.assertRaises(ImageError) as got:
                decode(svg("a"), deadline=time.monotonic() + 1.1)
            return thread, str(got.exception), got.exception.starting

        thread, said, starting = second("abort")
        self.assertEqual((said, starting), (_svg.STARTING, True))
        go.set()
        thread.join(60)
        decode(svg("a"))
        thread, said, starting = second("hang")
        self.assertEqual((said, starting), (_svg.LATE, False))
        _svg.close()
        thread.join(60)

    def test_an_answer_that_comes_as_the_time_ends(self):
        """The caller has said that it was too late, so the helper ends."""
        self.module()
        decode(svg("a"))
        helper = _svg._helper
        request = _svg._Request(svg("a"), None, None, 30.0)

        def wait(seconds):
            self.assertTrue(real(30))
            return False

        real, request.done.wait = request.done.wait, wait
        self.assertEqual(helper.ask(request, time.monotonic() + 1), _svg.LATE)
        self.assertEqual(request.answer[0], 8)
        self.assertTrue(helper.ended)

    def test_one_that_does_not_come_up(self):
        self.module()
        self.helper("time.sleep(600)")
        self.patch(_svg, "START_SECONDS", 0.5)
        self.assertEqual(self.said("a"), _svg.NO_PROCESS)


class Frames(Case):
    """A frame that is painted while the helper starts shows a copy that was
    scaled, and that one does not stay."""

    THEME = {"winBg": "#102030"}

    def setUp(self):
        super().setUp()
        self.go = threading.Event()
        self.addCleanup(self.go.set)
        real = _svg._Helper._start
        self.patch(_svg._Helper, "_start", lambda helper: (self.go.wait(60), real(helper)))
        self.module()
        self.posted = threading.Event()
        self.app = mock.Mock(spec=["post", "invalidate"])
        self.app.post.side_effect = lambda call: self.posted.set()
        # one that was drawn before, by a helper that has ended
        self.picture = Drawing(8, 4, bytes([255]) * 128, svg("abc"), (8.0, 4.0))

    def start(self, image):
        """Let the helper start, and wait for the frame it asks for."""
        self.app.post.assert_not_called()
        self.go.set()
        self.assertTrue(self.posted.wait(60))
        self.app.post.assert_called_once_with(self.app.invalidate)
        image.draw_seconds = 30.0

    def image(self, protocol):
        image = W.Image(0, 0, 40, 10, source=self.picture, protocol=protocol)
        image.cell_px, image.draw_seconds = (2, 4), 0.2
        return image

    def test_cells(self):
        image = self.image("cells")
        scr = mock.Mock(plain=False, cells=None)
        for _ in range(3):
            image.draw(scr, self.THEME, self.app, False)
            self.assertEqual(image._fitted(40, 10)[0].data[:1], b"\xff")
        self.start(image)
        image.draw(scr, self.THEME, self.app, False)
        self.assertEqual(image._fitted(40, 10)[0].data[:1], b"\3")
        self.assertEqual(self.app.post.call_count, 1)

    def test_pixels(self):
        for protocol in ("sixel", "kitty"):
            with self.subTest(protocol):
                self.go.clear()
                _svg.close()
                self.posted.clear()
                self.app.post.reset_mock()
                self.picture = Drawing(8, 4, bytes([255]) * 128, svg("abc"), (8.0, 4.0))
                image, got, made = self.image(protocol), [], []
                scr = mock.Mock(plain=False, graphics_enabled=True, cells=None)
                scr.graphic = lambda key, x, y, w, h, draw, **kw: got.append((key, draw(True)))
                name = "sixel" if protocol == "sixel" else "kitty_upload"
                real = getattr(W.termgfx, name)

                def make(*args, **more):
                    made.append(args[-1].data[:1])
                    return real(*args, **more)

                with mock.patch.object(W.termgfx, name, make):
                    image.draw(scr, self.THEME, self.app, False)
                    image.draw(scr, self.THEME, self.app, False)
                    self.assertEqual(got[0][0], got[1][0])      # it stays while nothing changes
                    self.start(image)
                    image.draw(scr, self.THEME, self.app, False)
                self.assertNotEqual(got[1][0], got[2][0])
                self.assertEqual((made[0], made[-1]), (b"\xff", b"\3"))


class Answers(Case):
    """Nothing the helper says is believed."""

    #: What it sends for a picture of 8 x 4 in a box of 8 x 8.
    BAD = {
        "garbage": 'put(b"\\0" * 4096)',
        "another number": "put(reply(2, 0, 8, 4) + bytes(128))",
        "too much": "put(reply(1, 0, 8, 4) + bytes(129))",
        "too little": "put(reply(1, 0, 8, 4) + bytes(127)); os._exit(0)",
        "half a head": "put(reply(1, 0, 8, 4)[:20]); os._exit(0)",
        "larger than the box": "put(reply(1, 0, 9, 4) + bytes(144))",
        "a size of nothing": "put(reply(1, 0, 0, 4))",
        "a size past all bounds": "put(reply(1, 0, 0xffffffff, 0xffffffff))",
        "no size of its own": 'put(reply(1, 0, 8, 4, 0, (float("nan"), 4.0)) + bytes(128))',
        "unknown marks": "put(reply(1, 0, 8, 4, 4) + bytes(128))",
        "a reason that is none": "put(reply(1, 999))",
        "the first frame again": "put(reply(1, 1000, 1, os.getpid()))",
    }

    def test_what_is_wrong_ends_it(self):
        self.module()
        for name, text in self.BAD.items():
            with self.subTest(name):
                self.helper(HELLO + text + "\nwait()\n")
                with self.assertRaises(ImageError) as got:
                    decode(svg("a"), size=(8, 8))
                self.assertEqual(str(got.exception), "SVG cannot be drawn")
                self.started[-1].wait(30)

    def test_no_answer_is_larger_than_a_picture_may_be(self):
        """Also not where the size is the one that was asked for."""
        side = 1 << 20
        for size, part in ((None, None), ((side, side), None), ((side, side), (0.0, 0.0, 1.0, 1.0))):
            request = _svg._Request(b"", size, part, 1.0)
            self.assertFalse(request.fits(side, side))
            self.assertFalse(request.fits(4001, 4000))
        self.assertTrue(_svg._Request(b"", (4000, 4000), (0.0, 0.0, 1.0, 1.0), 1.0).fits(4000, 4000))
        self.module()
        self.helper(HELLO + "put(reply(1, 0, 1 << 20, 1 << 20))\nwait()\n")
        self.assertIsNone(Drawing(8, 4, bytes(128), svg("a"), (8.0, 4.0)).part(
            side, side, 0, 0, side, side, deadline=time.monotonic() + 30))

    def test_nothing_at_all(self):
        self.module()
        for text in (HELLO, HELLO + "put(reply(1, 0, 8, 4) + bytes(127))\n"):
            self.helper(text + "wait()\n")
            self.assertEqual(self.said("a", deadline=time.monotonic() + 1.5),
                             "SVG takes too long to draw")
            self.started[-1].wait(30)

    def test_it_does_not_read(self):
        """More than a pipe holds is written for nobody."""
        self.module()
        self.helper(READY + "time.sleep(600)\n")
        self.assertEqual(self.said("a" * (6 << 20), deadline=time.monotonic() + 1.5),
                         "SVG takes too long to draw")

    def test_more_after_the_picture(self):
        """It is thrown away with the helper, and the next picture is right."""
        self.module()
        mark = os.path.join(self.folder.name, "mark")
        self.helper(HELLO + "put(reply(1, 0, 8, 4) + bytes(128))\ntime.sleep(0.2)\nput(b'x')\n"
                    "open(%r, 'w').close()\nwait()\n" % mark)
        decode(svg("a"), size=(8, 8))
        while not os.path.exists(mark):
            time.sleep(0.01)
        decode(svg("a"), size=(8, 8))
        self.assertEqual(len(self.started), 2)

    def test_a_first_frame_that_is_wrong(self):
        self.module()
        for text in ("put(b'x' * 40)", "put(reply(1, 1000, 1))", "put(reply(0, 0, 1))", "os._exit(3)",
                     "put(reply(0, 1000, 1)); time.sleep(600)",     # not the one that was started
                     "put(reply(0, 1000, 1, os.getpid()) + b'x' * 99); time.sleep(600)"):
            with self.subTest(text):
                self.helper(text + "\n")
                self.assertIn(self.said("a"), (_svg.NO_PROCESS, "SVG cannot be drawn"))
                self.started[-1].wait(30)

    def test_answers_of_a_module_that_breaks(self):
        self.module()
        for word in ("short", "long", "large", "endless", "nothing"):
            with self.assertRaises(ImageError, msg=word) as got:
                decode(svg(word), size=(8, 4))
            self.assertEqual(str(got.exception), "SVG cannot be drawn", word)

    def test_no_text_of_the_file_comes_back(self):
        self.module()
        self.assertEqual(self.said("said"), "SVG is damaged at 3:14")
        self.assertEqual(self.said("made up"), "SVG cannot be drawn")

    def test_refusals(self):
        for said, code in (("SVG has no size", (wire.REASONS.index("SVG has no size") + 1, 0, 0)),
                           ("SVG is damaged: at at 7:1", (wire.DAMAGED, 7, 1)),
                           ("SVG is damaged: at 7:\u0663", (wire.DAMAGED, 0, 0)),
                           ("SVG is damaged: at 7:1111111111", (wire.DAMAGED, 0, 0)),
                           ("SVG is damaged", (wire.DAMAGED, 0, 0)), ("", (wire.UNKNOWN, 0, 0))):
            self.assertEqual(wire.refusal(said), code)
        self.assertEqual(wire.REASONS[wire.LATE - 1], "SVG takes too long to draw")
        self.assertEqual(len(set(wire.REASONS)), len(wire.REASONS))

    def test_every_reason_of_the_crate_is_in_the_table(self):
        folder = os.path.join(ROOT, "rust", "conui-svg", "src")
        if not os.path.isdir(folder):
            self.skipTest("no source of the module here")
        text = ""
        for name in ("lib.rs", "check.rs", "cost.rs"):
            with open(os.path.join(folder, name), encoding="utf-8") as f:
                text += f.read()
        found = {s for s in re.findall(r'"(SVG [^"{]*)"', text) if not s.startswith("SVG cannot be drawn:")}
        found |= {"SVG is past a bound: " + s for s in re.findall(
            r'(?:past\(|_[A-Z]+, |const [A-Z]+: &str = )"([a-z][^"]* [^"]*)"', text)}
        self.assertGreater(len(found), 25)
        self.assertEqual({s for s in found if wire.refusal(s)[0] == wire.UNKNOWN},
                         {"SVG cannot be drawn"})
        for name, said in (("MAX_ELEMENTS", "elements"), ("MAX_NODES", "nodes")):
            most = re.search(name + r": \w+ = ([\d_]+);", text).group(1).replace("_", "")
            self.assertIn("SVG is past a bound: more than %s %s" % (most, said), wire.REASONS)
        self.assertIn("MAX_BYTES: usize = 8 << 20", text)
        self.assertEqual(_svg.MAX_BYTES, 8 << 20)
        self.assertIn("MAX_LAYERS: f64 = 768.0", text)


class Start(Case):
    def test_what_it_is_given(self):
        module = self.module()
        with mock.patch.dict(os.environ, SECRET="x", PYTHONPATH="x", PYTHONSTARTUP="x"):
            decode(svg("a"))
        (argv,), more = self.started[0].how
        self.assertEqual(argv, [_svg._python(), "-I", "-S", "-B", "-X", "utf8", _svg._HELPER, module])
        self.assertTrue(os.path.isabs(argv[0]))
        self.assertLessEqual(set(more["env"]), {"SYSTEMROOT"} if WINDOWS else
                             {"LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH"})
        self.assertEqual((more["shell"], more["stderr"], more["close_fds"]),
                         (False, subprocess.DEVNULL, True))
        self.assertNotEqual(os.path.realpath(more["cwd"]), os.path.realpath(os.getcwd()))

    def test_the_module_is_not_loaded_here(self):
        path = os.path.dirname(os.path.dirname(self.write(
            os.path.join("console_ui_svg", "__init__.py"), MODULE + "assert 'console_ui' not in sys.modules\n")))
        with mock.patch.dict(sys.modules), mock.patch.object(sys, "path", [path] + sys.path):
            sys.modules.pop("console_ui_svg", None)
            self.assertEqual(imagefmt.svg_missing(), "")
            self.assertEqual(self.started, [])          # and that starts nothing
            decode(svg("a"))
            self.assertNotIn("console_ui_svg", sys.modules)

    def test_modules_that_are_no_good(self):
        for text, said in (("SVG_ABI = 99", "SVG needs the module console-ui-svg with interface 1, "
                                            "the one here has 99"),
                           ("SVG_ABI = '1'", _svg.BROKEN), ("", _svg.BROKEN), ("1 / 0", _svg.BROKEN),
                           ("import no_such_module", _svg.BROKEN), ("import os; os.abort()", _svg.NO_PROCESS)):
            with self.subTest(text):
                self.module(text)
                self.assertEqual(self.said("a"), said)
                self.started[-1].wait(30)

    def test_what_is_an_interpreter(self):
        for name in ("python", "python.exe", "pythonw.exe", "python3", "python3.14t", "python3.9.exe",
                     "python_d.exe", "pypy3", "pypy3.10.exe", "Python"):
            self.assertTrue(_svg._PYTHON.fullmatch(name), name)
        for name in ("pythonservice.exe", "connav.exe", "ipython-app.exe", "python.exe.lnk", ""):
            self.assertFalse(_svg._PYTHON.fullmatch(name), name)

    def test_no_process_no_picture(self):
        module = self.module()
        self.patch(_svg, "_find", _svg_find)
        inside = os.path.join(self.folder.name, "editor.exe")
        with mock.patch.object(_svg, "find_spec", return_value=mock.Mock(origin=module)):
            for change in ({"executable": ""}, {"executable": None}, {"executable": "python"},
                           {"executable": inside}, {"frozen": True}):
                with mock.patch.multiple(sys, create=True, **{"_base_executable": change.get(
                        "executable", sys.executable), **change}):
                    self.assertEqual(self.said("a"), _svg.NO_PROCESS, change)
                    self.assertEqual(imagefmt.svg_missing(), _svg.NO_PROCESS)
            self.assertEqual(self.started, [])
            for error in (OSError(5, "x"), PermissionError(13, "x"), ValueError("x")):
                with mock.patch.object(_svg.subprocess, "Popen", side_effect=error):
                    self.assertEqual(self.said("a"), _svg.NO_PROCESS)
            if WINDOWS:                 # no bound for the memory, no drawing
                from console_ui import _conpty
                with mock.patch.object(_conpty, "_job", return_value=None):
                    self.assertEqual(self.said("a"), _svg.NO_PROCESS)

    @unittest.skipUnless(WINDOWS, "a job object there")
    def test_it_starts_no_other_process(self):
        self.module()
        self.helper(HELLO + "import subprocess\ntry:\n    subprocess.Popen([sys.executable, '-c', ''])\n"
                    "except OSError:\n    put(reply(1, 0, 8, 4) + bytes(128))\nwait()\n")
        self.assertIsInstance(decode(svg("a")), Drawing)

    @unittest.skipUnless(WINDOWS, "python is the interpreter elsewhere")
    def test_an_interpreter_that_only_starts_another_one(self):
        """The python.exe of a virtual environment, where nothing says so."""
        import shutil
        import venv
        folder = tempfile.mkdtemp()     # a virus scanner may hold what is new in there
        self.addCleanup(shutil.rmtree, folder, True)
        venv.create(folder)
        self.module()
        self.assertIsInstance(decode(svg("a")), Drawing)        # the one it is itself
        _svg.close()
        with mock.patch.object(_svg, "_python", lambda: os.path.join(folder, "Scripts", "python.exe")):
            self.assertEqual(self.said("a"), _svg.NO_PROCESS)
        self.started[-1].wait(30)

    def test_no_bound_no_drawing(self):
        """The helper sets its own on POSIX. macOS has none for the memory."""
        class Limits:
            RLIMIT_AS, RLIMIT_CORE, RLIM_INFINITY = 9, 4, -1

            def __init__(self, *fail):
                self.fail, self.set = fail, {}

            def getrlimit(self, what):
                return -1, 1 << 30 if what == 9 else -1

            def setrlimit(self, what, most):
                if what in self.fail:
                    raise ValueError
                self.set[what] = most

        def confine(limits, platform):
            with mock.patch.dict(sys.modules, resource=limits), mock.patch.object(wire.os, "name", "posix"), \
                    mock.patch.object(wire.sys, "platform", platform):
                wire._confine()
            return limits.set

        self.assertEqual(confine(Limits(), "linux"), {9: (1 << 30, 1 << 30), 4: (0, 0)})
        self.assertEqual(confine(Limits(4), "linux"), {9: (1 << 30, 1 << 30)})
        self.assertRaises(ValueError, confine, Limits(9), "linux")
        self.assertEqual(confine(Limits(9), "darwin"), {4: (0, 0)})

    def test_a_file_that_is_too_long_is_not_sent(self):
        self.module()
        self.assertEqual(self.said("a" * _svg.MAX_BYTES), "SVG is past a bound: more than 8 MiB")
        self.assertEqual(self.started, [])


#: ``_find`` as it is, for a test that has one of its own before.
_svg_find = _svg._find


class Together(Case):
    def test_many_ask_at_once(self):
        self.module()
        got, words = {}, ["a" * n for n in range(1, 25)]

        def ask(word):
            got[word] = decode(svg(word), size=(8, 4)).data

        threads = [threading.Thread(target=ask, args=(word,)) for word in words]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
        self.assertEqual(got, {word: bytes([len(word)]) * 128 for word in words})
        self.assertEqual(len(self.started), 1)

    def test_one_dies_beside_the_others(self):
        self.module()
        got, words = {}, ["a", "abort", "ab", "crash", "abc", "exit", "abcd"]

        def ask(word):
            try:
                got[word] = len(decode(svg(word)).data)
            except ImageError as error:
                got[word] = str(error)

        threads = [threading.Thread(target=ask, args=(word,)) for word in words]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
        self.assertEqual(got, {word: 128 if word[:2] in ("a", "ab") and word != "abort"
                               else "SVG cannot be drawn" for word in words})

    def test_a_caller_that_is_interrupted(self):
        self.module()
        decode(svg("a"))
        with mock.patch.object(threading.Event, "wait", side_effect=KeyboardInterrupt):
            self.assertRaises(KeyboardInterrupt, decode, svg("hang"))
        self.started[0].wait(30)
        self.assertIsInstance(decode(svg("a")), Drawing)


APP = '''
import os, sys, threading, time
sys.path.insert(0, %r)
from console_ui import _svg
from console_ui.imagefmt import decode
_svg._find = lambda: (%r, "")
decode(b"<svg>a</svg>")
print(_svg._helper.process.pid, flush=True)
def hang():
    try:
        decode(b"<svg>hang</svg>")
    except ValueError:
        pass
if sys.argv[1] in ("draws", "leaves drawing"):
    threading.Thread(target=hang, daemon=True).start()
    time.sleep(0.5)
print("ready", flush=True)
sys.stdin.readline()
if sys.argv[1] == "dies":
    os._exit(3)
'''


class EndOfTheApp(Case):
    """An app of its own is ended in every way, and its helper goes with it."""

    def gone(self, pid):
        """Wait for the end of a process that is no child of this one."""
        end = time.monotonic() + 30
        while time.monotonic() < end:
            if WINDOWS:
                return self.api.WaitForSingleObject(pid, 30000) == 0
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return True
            try:                        # ended, and nobody asked for it yet
                with open("/proc/%d/stat" % pid) as f:
                    if f.read().rpartition(")")[2].split()[0] == "Z":
                        return True
            except OSError:
                pass
            time.sleep(0.02)
        return False

    def hold(self, pid):
        """Something that stays this process whatever becomes of its number."""
        if not WINDOWS:
            return pid
        import ctypes
        self.api = ctypes.WinDLL("kernel32")
        self.api.OpenProcess.restype = ctypes.c_void_p
        self.api.WaitForSingleObject.argtypes = ctypes.c_void_p, ctypes.c_uint32
        handle = self.api.OpenProcess(0x100000, False, pid)
        self.assertTrue(handle)
        self.addCleanup(self.api.CloseHandle, ctypes.c_void_p(handle))
        return handle

    def test_the_helper_goes_with_it(self):
        module = self.module()
        path = self.write("app.py", APP % (ROOT, module))
        for how in ("leaves", "leaves drawing", "dies", "killed", "draws"):
            with self.subTest(how):
                app = subprocess.Popen([sys.executable, path, how], stdin=subprocess.PIPE,
                                       stdout=subprocess.PIPE)
                try:
                    held = self.hold(int(app.stdout.readline()))
                    self.assertEqual(app.stdout.readline().strip(), b"ready")
                    if how in ("killed", "draws"):
                        app.kill()
                    app.stdin.close()
                    app.wait(30)
                    self.assertTrue(self.gone(held))
                finally:
                    app.kill()
                    app.wait(30)
                    app.stdout.close()

    @unittest.skipUnless(hasattr(os, "fork"), "a job object ends all there")
    def test_what_the_helper_started_goes_with_it(self):
        """And one that got away keeps no thread here waiting for its pipes."""
        folder = os.path.dirname(self.module())
        for word in ("child", "stray"):
            decode(svg("a"))
            thread = _svg._helper.thread
            self.assertEqual(self.said(word, deadline=time.monotonic() + 2), "SVG takes too long to draw")
            path = os.path.join(folder, "child")
            text = ""
            while not text.endswith("."):
                time.sleep(0.01)
                if os.path.exists(path):
                    with open(path) as f:
                        text = f.read()
            child = int(text[:-1])
            os.unlink(path)
            try:
                thread.join(60)
                self.assertFalse(thread.is_alive(), word)
                if word == "child":
                    self.assertTrue(self.gone(child))
            finally:
                if word == "stray":
                    os.kill(child, 9)
                    self.assertTrue(self.gone(child))

    @unittest.skipUnless(hasattr(os, "fork"), "no fork here")
    def test_a_child_by_fork_has_a_helper_of_its_own(self):
        self.module()
        decode(svg("a"))
        child = os.fork()
        if not child:
            code = 1
            try:
                if _svg._helper is None and decode(svg("ab")).data[:1] == b"\2":
                    code = 0
                _svg.close()
            finally:
                os._exit(code)
        self.assertEqual(os.waitpid(child, 0)[1], 0)
        self.assertEqual(decode(svg("abc")).data[:1], b"\3")
        self.assertEqual(len(self.started), 1)


if __name__ == "__main__":
    unittest.main()
