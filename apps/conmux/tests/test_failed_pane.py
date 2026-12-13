"""A failed pane: the native emulator raises RuntimeError from a call and
marks itself ``failed`` after a panic (``console_ui.vt_core``). The server
gives that pane a new emulator with one line that says so, the program in
it goes on, and nothing else stops: not the loop, not the other panes. The
recording tools turn it into an error message, the player into a message
on its bar.

Either core: a real panic of the native one (``VtCore._panic``), or on the
Python one a class swap after which every call raises, as on a failed
native pane."""
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stderr

from tests import support  # noqa: F401  (sys.path)
from tests.support import LINUX

from console_ui import vt as vtmod

from conmux import cast, model, player, recorder
from conmux.replay_ui import ReplayDeck

if LINUX:
    from conmux import core
    from tests.test_server_panes import Harness

#: what a failed native pane still answers
PLAIN = frozenset(("failed", "on_reply", "on_clipboard", "on_spill", "on_compress",
                   "__class__", "__dict__"))


def _poisoned(cls):
    """A subclass of a Python ``Vt`` class on which everything raises, as
    on a native pane after a panic."""
    class Poisoned(cls):
        def __getattribute__(self, name):
            if name in PLAIN:
                return object.__getattribute__(self, name)
            raise RuntimeError("the native terminal emulator failed in an earlier call")
    return Poisoned


def poison(vt):
    """Mark ``vt`` failed: a real panic of the native core, a class swap on
    the Python one."""
    core_ = getattr(sys.modules.get("console_ui._accel"), "core", None)
    if core_ is not None and hasattr(core_, "VtCore") and isinstance(vt, core_.VtCore):
        try:
            core_.VtCore._panic(vt, "index")
        except core_.PanicException:
            pass
        return
    cls = type(vt)
    vt.failed = True
    vt.__class__ = _poisoned(cls)


def fail_on_feed(vt):
    """Make the next ``vt.feed`` fail as a failed native emulator does."""
    def broken(data):
        poison(vt)
        raise RuntimeError("the native terminal emulator failed in feed: test")
    vt.feed = broken


def text(vt):
    return "\n".join(line.rstrip() for line in vt.text())


def shows_failed(vt):
    """The failure line is on the screen (wrapped or not)."""
    return model.FAILED_TEXT in "".join(vt.text())


class _Quiet(unittest.TestCase):
    """Rust prints every panic on file descriptor 2."""

    def setUp(self):
        sys.stderr.flush()
        kept = os.dup(2)
        null = os.open(os.devnull, os.O_WRONLY)
        os.dup2(null, 2)
        os.close(null)

        def back():
            os.dup2(kept, 2)
            os.close(kept)
        self.addCleanup(back)


class PaneModel(_Quiet):
    def test_a_failed_feed_gives_a_new_screen_and_the_pane_goes_on(self):
        replies = []
        p = model.Pane(1, 30, 6, ["sh"], on_reply=replies.append)
        p.feed(b"before\r\n")
        old = p.vt
        fail_on_feed(old)
        self.assertFalse(p.feed(b"boom"))
        self.assertIsNot(p.vt, old)
        self.assertEqual((p.vt.cols, p.vt.rows), (30, 6))
        self.assertTrue(shows_failed(p.vt))
        self.assertIn("test", p.error)
        self.assertEqual(p.vt_resets, 1)
        p.feed(b"after\r\n")
        self.assertIn("after", text(p.vt))
        self.assertNotIn("before", text(p.vt))
        p.vt.feed(b"\x1b[6n")                        # replies still go to the program
        self.assertEqual(len(replies), 1)
        self.assertTrue(replies[0].endswith(b";1R"), replies)

    def test_an_other_runtime_error_goes_to_the_caller(self):
        p = model.Pane(1, 30, 6, ["sh"])

        def broken(data):
            raise RuntimeError("not a failed pane")
        p.vt.feed = broken
        with self.assertRaises(RuntimeError):
            p.feed(b"x")
        self.assertEqual(p.vt_resets, 0)

    def test_exit_line_on_a_pane_that_failed_elsewhere(self):
        p = model.Pane(1, 40, 6, ["sh"])
        poison(p.vt)                    # failed in a call that is not guarded
        p.exited(0, True)
        t = text(p.vt)
        self.assertTrue(shows_failed(p.vt))
        self.assertIn("[process exited with status 0]", t)

    def test_feed_text_and_the_reset_hook(self):
        p = model.Pane(1, 40, 6, ["sh"])
        seen = []
        p.on_reset = seen.append
        p.vt.on_compress = cb = (lambda token, block: None)
        poison(p.vt)
        p.feed_text("\x1b]2;title\x07")
        self.assertEqual(seen, [p])
        self.assertEqual(p.vt.title, "title")
        self.assertIs(p.vt.on_compress, cb)

    def test_vt_check_replaces_a_pane_failed_elsewhere(self):
        p = model.Pane(1, 40, 6, ["sh"])
        self.assertFalse(p.vt_check())
        old = p.vt
        poison(old)                     # a frame cut that failed, say
        self.assertTrue(p.vt_check())
        self.assertIsNot(p.vt, old)
        self.assertTrue(shows_failed(p.vt))
        self.assertEqual(p.vt_resets, 1)
        self.assertFalse(p.vt_check())


@unittest.skipUnless(LINUX, "Linux only")
class PaneSetFailure(_Quiet):
    def setUp(self):
        _Quiet.setUp(self)
        self.h = Harness(self)
        self.tmp = tempfile.mkdtemp(prefix="conmux-t-", dir="/tmp")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def spawn(self, argv, cols=60, rows=8):
        return self.h.ps.spawn(argv, cols, rows, [], self.tmp)

    def test_one_failed_pane_does_not_stop_the_loop_or_the_others(self):
        loop = ["sh", "-c", "i=0; while :; do i=$((i+1)); echo tick$i; sleep 0.05; done"]
        a = self.spawn(loop)
        b = self.spawn(loop)
        self.h.run_until(lambda: "tick2" in text(a.vt) and "tick2" in text(b.vt))
        old = a.vt
        fail_on_feed(old)
        self.h.run_until(lambda: a.vt is not old)
        self.assertTrue(shows_failed(a.vt))
        self.assertIn(a.id, [pid for pid, _t in self.h.changes])
        n = len(self.h.changes)
        self.h.run_until(lambda: "tick" in text(a.vt).split(model.FAILED_TEXT)[-1])
        btext = text(b.vt)
        self.h.run_until(lambda: text(b.vt) != btext)
        self.assertGreater(len(self.h.changes), n)
        self.assertIs(a.vt.on_compress is None, self.h.ps.compressor is None)
        self.assertIsNone(a.spill)

    def test_a_resize_of_a_failed_pane(self):
        p = self.spawn(["sh", "-c", "sleep 30"])
        poison(p.vt)
        self.h.ps.resize(p, 50, 7)
        self.assertEqual((p.vt.cols, p.vt.rows), (50, 7))
        self.assertEqual((p.cols, p.rows), (50, 7))
        self.assertTrue(shows_failed(p.vt))

    def test_housekeeping_of_a_failed_pane(self):
        p = self.spawn(["sh", "-c", "sleep 30"])
        poison(p.vt)
        p.last_out = self.h.loop.clock() - 10
        self.h.ps._housekeep(p)
        self.assertTrue(shows_failed(p.vt))


class _Client(object):
    def __init__(self, pid):
        self.panes = {pid: [0, 99, 0, 1, 1], pid + 1: [0, 5, 0, 1, 1]}


@unittest.skipUnless(LINUX, "Linux only")
class ServerSide(_Quiet):
    def test_every_client_gets_a_keyframe_and_the_recorder_the_new_screen(self):
        p = model.Pane(3, 40, 6, ["sh"])
        tap = recorder.Tap(p.vt)
        rec = recorder.RecorderService.__new__(recorder.RecorderService)
        rec.taps = {p.id: tap}
        rec._dirty = set()

        class Srv(object):
            pass
        srv = Srv()
        srv.clients = {7: _Client(p.id), 8: _Client(p.id)}
        srv.rec = rec
        fail_on_feed(p.vt)
        p.feed(b"x")
        core.Server.pane_reset(srv, p)
        for c in srv.clients.values():
            self.assertNotIn(p.id, c.panes)          # the next frame is a keyframe
            self.assertIn(p.id + 1, c.panes)
        self.assertIs(tap.vt, p.vt)
        self.assertTrue(tap.need_key)
        self.assertIn(tap, rec._dirty)
        self.assertEqual(p.vt_resets_sent, p.vt_resets)


def _cast_file(d, events):
    path = os.path.join(d, "x.cast")
    with open(path, "w", encoding="utf-8") as f:
        f.write(json.dumps({"version": 2, "width": 40, "height": 6}) + "\n")
        for e in events:
            f.write(json.dumps(e) + "\n")
    return path


class _FailingVt(vtmod.PyVt):
    """A Python emulator whose second feed fails like a native one."""
    n = 0

    def feed(self, data):
        _FailingVt.n += 1
        if _FailingVt.n >= 2:
            poison(self)
            raise RuntimeError("the native terminal emulator failed in feed: test")
        return vtmod.PyVt.feed(self, data)


class RecordingTools(_Quiet):
    def setUp(self):
        _Quiet.setUp(self)
        self.d = tempfile.mkdtemp(prefix="conmux-fail-")
        self.addCleanup(shutil.rmtree, self.d, True)
        _FailingVt.n = 0

    def failing(self):
        kept = vtmod.Vt
        vtmod.Vt = _FailingVt
        self.addCleanup(setattr, vtmod, "Vt", kept)

    def test_import_of_a_cast_says_the_emulator_failed(self):
        path = _cast_file(self.d, [[0.1, "o", "one\r\n"], [0.2, "o", "two\r\n"]])
        self.failing()
        with self.assertRaises(ValueError) as cm:
            cast.import_cast(path, os.path.join(self.d, "x.cmrec"))
        self.assertIn("terminal emulator failed", str(cm.exception))

    def test_text_export_says_the_emulator_failed(self):
        path = _cast_file(self.d, [[0.1, "o", "one\r\n"], [0.2, "o", "two\r\n"],
                                   [0.3, "o", "three\r\n"]])
        rec = os.path.join(self.d, "x.cmrec")
        cast.import_cast(path, rec)
        self.failing()
        with self.assertRaises(ValueError) as cm:
            cast.export_text(rec, os.path.join(self.d, "x.txt"))
        self.assertIn("terminal emulator failed", str(cm.exception))
        err = io.StringIO()
        _FailingVt.n = 0
        with redirect_stderr(err):
            st = player.replay(rec, export_text=os.path.join(self.d, "y.txt"))
        self.assertEqual(st, 1)
        self.assertIn("terminal emulator failed", err.getvalue())

    def test_the_player_holds_the_screen_and_says_why(self):
        path = _cast_file(self.d, [[0.1 * i, "o", "line %d\r\n" % i] for i in range(1, 6)])
        rec = os.path.join(self.d, "x.cmrec")
        cast.import_cast(path, rec)
        src = player.ReplaySource(rec)
        self.addCleanup(src.close)
        fail_on_feed(src.vt)
        while src.step() is not None:
            pass
        self.assertIsNone(src.vt)
        self.assertTrue(src.failed)
        self.assertGreaterEqual(src.errors, 1)
        src.sync()                                  # no call into the failed pane

        class App(object):
            def invalidate(self):
                pass

            def call_later(self, delay, fn, *args):
                return None
        deck = ReplayDeck(App(), src)
        deck.changed()
        self.assertIn("terminal emulator failed", deck.message)
        src.seek(0.0)                               # a seek rebuilds the screen
        self.assertIsNotNone(src.vt)
        self.assertIsNone(src.failed)

    def test_the_player_drops_an_emulator_that_fails_in_a_resize_or_a_sync(self):
        from conmux import cmrec
        path = _cast_file(self.d, [[0.1, "o", "one\r\n"]])
        rec = os.path.join(self.d, "x.cmrec")
        cast.import_cast(path, rec)
        src = player.ReplaySource(rec)
        self.addCleanup(src.close)
        poison(src.vt)
        src._apply((cmrec.RESIZE, 0, cmrec.resize_payload(30, 5)))
        self.assertIsNone(src.vt)
        self.assertTrue(src.failed)
        src = player.ReplaySource(rec)
        self.addCleanup(src.close)
        self.assertIsNotNone(src.vt)
        src._stale = True
        poison(src.vt)
        src.sync()
        self.assertIsNone(src.vt)
        self.assertTrue(src.failed)


if __name__ == "__main__":
    unittest.main()
