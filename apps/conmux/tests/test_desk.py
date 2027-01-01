"""``conmux desk``: every session as a raw window running ``attach --no-status``
(Linux only). The real-server tests run the desk's loop on a PipeTransport
against a foreground server; the clients in the windows are real processes.
The menu tests use the mouse only: a click on a menu-bar label, then on the
item, then on the dialog's buttons (a name is typed where one is asked)."""
import json
import os
import signal
import stat
import sys
import time
import unittest
from unittest import mock

from tests import support
from tests.support import LINUX

from conmux import cli  # noqa: E402

TIMEOUT = 40.0
#: The poll interval of the desks the tests make (seconds).
POLL = 0.25


class Parser(unittest.TestCase):
    def test_desk_takes_l_and_force(self):
        args = cli.build_parser().parse_args(["desk", "-L", "work", "--force"])
        self.assertEqual((args.command, args.server, args.force), ("desk", "work", True))
        args = cli.build_parser().parse_args(["desk"])
        self.assertFalse(args.force)

    def test_dispatch(self):
        args = cli.build_parser().parse_args(["desk", "-L", "x"])
        mod, func, build = cli.DISPATCH["desk"]
        self.assertEqual((mod, func, build(args)), ("conmux.desk", "run", ("x",)))

    def test_nested_guard(self):
        self.assertIn("desk", cli.NESTED_GUARDED)
        with mock.patch.dict(os.environ, {"CONMUX": "/tmp/x.sock"}), \
                mock.patch("sys.stderr"), mock.patch.object(cli, "_dispatch") as d, \
                mock.patch.object(sys, "platform", "linux"):
            self.assertEqual(cli.main(["desk"]), 1)
            self.assertFalse(d.called)
            d.return_value = 0
            self.assertEqual(cli.main(["desk", "--force"]), 0)


@unittest.skipUnless(LINUX, "Linux only")
class Store(unittest.TestCase):
    def setUp(self):
        from tests.fake_server import isolate_env
        isolate_env(self)
        from conmux import desk_store
        self.store = desk_store

    def test_round_trip_mode_and_other_servers_kept(self):
        st = self.store
        self.assertEqual(st.load("a"), {"windows": {}, "z": []})
        self.assertIsNone(st.save("a", {"w1": (1, 2, 30, 10, False)}, ["w1"]))
        self.assertIsNone(st.save("b", {"w1": (5, 6, 40, 12, True)}, ["w1"]))
        self.assertIsNone(st.save("a", {"w2": (0, 0, 20, 6, False)}, ["w1", "w2"]))
        self.assertEqual(st.load("a"), {"windows": {"w1": (1, 2, 30, 10, False),
                                                   "w2": (0, 0, 20, 6, False)},
                                        "z": ["w1", "w2"]})
        self.assertEqual(st.load("b")["windows"], {"w1": (5, 6, 40, 12, True)})
        self.assertEqual(stat.S_IMODE(os.stat(st.path()).st_mode), 0o600)
        self.assertEqual([n for n in os.listdir(os.path.dirname(st.path()))
                          if n.endswith(".tmp")], [])

    def test_drop_takes_a_name_away(self):
        st = self.store
        st.save("a", {"old": (1, 2, 30, 10, False), "keep": (0, 0, 20, 6, False)}, ["old"])
        st.save("a", {"new": (1, 2, 30, 10, False)}, ["new"], drop=["old", "new"])
        self.assertEqual(sorted(st.load("a")["windows"]), ["keep", "new"])

    def test_damaged_link_and_bad_entries_read_as_empty(self):
        st = self.store
        p = st.path()
        with open(p, "w") as f:
            f.write("{not json")
        self.assertEqual(st.load("a")["windows"], {})
        with open(p, "w") as f:
            json.dump({"version": 1, "servers": {"a": {"windows": {
                "ok": {"x": 1, "y": 1, "w": 20, "h": 5},
                "neg": {"x": -1, "y": 1, "w": 20, "h": 5},
                "str": {"x": "1", "y": 1, "w": 20, "h": 5},
                "bad name!": {"x": 1, "y": 1, "w": 20, "h": 5}}, "z": ["neg", "ok", 3]}}}, f)
        self.assertEqual(st.load("a"), {"windows": {"ok": (1, 1, 20, 5, False)}, "z": ["ok"]})
        os.unlink(p)
        target = p + ".real"
        with open(target, "w") as f:
            json.dump({"version": 1, "servers": {"a": {"windows": {
                "ok": {"x": 1, "y": 1, "w": 20, "h": 5}}}}}, f)
        os.symlink(target, p)
        self.assertEqual(st.load("a")["windows"], {})


class PollReplies(unittest.TestCase):
    def test_garbage_sessions_are_left_out(self):
        from conmux import desk_poll
        got = []
        w = desk_poll.Watch(object(), "x", got.append)
        w._reply(True, {"sessions": [
            {"id": 1, "name": "a"}, {"id": "2", "name": "b"}, {"id": True, "name": "c"},
            {"id": 4, "name": None}, {"id": 5}, "junk", None, {"id": 6, "name": "f"}]})
        self.assertEqual(got, [[{"id": 1, "name": "a"}, {"id": 6, "name": "f"}]])
        w._reply(True, {"sessions": "junk"})
        w._reply(False, {"error": "x"})
        w._reply(True, None)
        self.assertEqual(len(got), 1)


def _raw():
    class Raw(object):
        def __init__(self, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *e):
            return False
    return Raw


def _label(text):
    from console_ui.widgets import parse_hotkey
    return parse_hotkey(text)[0]


@unittest.skipUnless(LINUX, "Linux only")
class DeskBase(unittest.TestCase):
    server = "dk"
    size = (120, 35)

    def setUp(self):
        from tests.fake_server import isolate_env
        from console_ui import keyboard
        isolate_env(self)
        self.env = support.TempEnv()
        self.addCleanup(self.env.close)
        self.env.apply()
        self.srv = support.ServerProc(self.env, self.server)
        self.addCleanup(self.srv.stop)
        patch = mock.patch.object(keyboard, "RawMode", _raw())
        patch.start()
        self.addCleanup(patch.stop)
        self.pids = []

    # ---- the server -------------------------------------------------------------------
    def session(self, name, command=("sh",)):
        c = support.RawClient(self.srv.socket)
        try:
            c.hello(size=(80, 24))
            return c.ok("new", support.spawn(self.env, name=name, command=list(command)))["pane"]
        finally:
            c.close()

    def ctl(self, name, args=None):
        from conmux import control
        return control.command(self.server, name, args)

    def sessions(self):
        """The server's sessions by name, {} when it has gone."""
        from conmux import control
        try:
            return dict((s["name"], s) for s in self.ctl("list-sessions")["sessions"])
        except control.NoServer:
            return {}

    def screen(self, pane):
        return "\n".join(self.ctl("capture-pane", {"pane": pane}).get("lines", ()))

    def attached(self):
        return dict((n, s["attached"]) for n, s in self.sessions().items())

    def pane_of(self, name):
        for p in self.ctl("list-panes", {"all": True})["panes"]:
            if p["session_name"] == name:
                return p["id"]
        return None

    def pane_size(self, pane):
        for p in self.ctl("list-panes", {"all": True})["panes"]:
            if p["id"] == pane:
                return tuple(p["size"])
        return None

    # ---- the desk ---------------------------------------------------------------------
    def make(self, own=None, sessions=True, interval=POLL):
        from console_ui.transport import PipeTransport
        from conmux import desk
        tp = PipeTransport(*self.size)
        self.addCleanup(tp.close)
        dk = desk.SessionDesk(self.server, transport=tp, own=own, interval=interval)
        self.addCleanup(dk.finish, 5.0)
        dk.open_all(desk.list_sessions(self.server) if sessions else None)
        self.note_pids(dk)
        return dk, tp

    def note_pids(self, dk):
        for s in dk.slots.values():
            if s.term.pid not in self.pids:
                self.pids.append(s.term.pid)

    def drive(self, dk, script, timeout=TIMEOUT, signals=False):
        """Run the desk's loop; ``script`` yields conditions (callables) to
        wait for. At its end the desk quits; the loop must end by itself.
        The conditions are also checked while a menu or dialog is open
        (timers run in its loop)."""
        app = dk.app
        state = {"cond": None, "error": None, "done": False}
        deadline = time.monotonic() + timeout

        def step():
            if state["done"]:
                return
            self.note_pids(dk)
            try:
                if time.monotonic() > deadline:
                    raise AssertionError("timed out\n%s\nwindows:\n%s" % (
                        self.desk_text(dk), "\n".join(
                            "%s: %r" % (s.name, [ln for ln in s.term.vt.text() if ln.strip()])
                            for s in dk.slots.values())))
                while True:
                    cond = state["cond"]
                    if cond is not None and not cond():
                        return
                    state["cond"] = next(script)
            except StopIteration:
                state["done"] = True
                dk.quit()
            except BaseException as e:      # noqa: BLE001 - re-raised below
                state["error"] = e
                state["done"] = True
                dk.quit()
        app.call_every(0.01, step)
        guard = app.call_later(timeout + 10, app.quit)
        t0 = time.monotonic()
        dk.run(signals=signals)
        guard.cancel()
        if state["error"] is not None:
            raise state["error"]
        self.assertLess(time.monotonic() - t0, timeout + 9, "the loop did not end after quit")

    @staticmethod
    def desk_text(dk):
        scr = dk.app.screen
        return "\n".join("".join(scr.ch[y * scr.cols:(y + 1) * scr.cols]).rstrip()
                         for y in range(scr.rows))

    @staticmethod
    def view_text(slot):
        return "\n".join(slot.term.vt.text())

    def slot(self, dk, name):
        for s in dk.slots.values():
            if s.name == name:
                return s
        return None

    def shelved(self, dk):
        return sorted(s["name"] for s in dk.not_open())

    def ready(self, dk, want):
        """Each window's client is attached and runs (it put its terminal in
        raw mode and on the alternate screen: keys typed earlier are lost)."""
        return lambda: (all(s.term.vt.modes.alt_screen for s in dk.slots.values())
                        and self.attached() == want)

    def wait(self, secs):
        end = time.monotonic() + secs
        return lambda: time.monotonic() >= end

    # ---- the mouse ----------------------------------------------------------------------
    def click(self, tp, x, y, btn=0):
        tp.feed(("MOUSE_DOWN", x, y, btn), ("MOUSE_UP", x, y, btn))

    def find(self, dk, text, after=None):
        """``(x, y)`` of ``text`` on the desk's screen, rows 1 to the one
        above the taskbar, the last match (a dialog's buttons are below
        its title); with ``after`` only rows below the first row showing
        that text. None when it is not there."""
        rows = self.desk_text(dk).split("\n")
        lo = 1
        if after is not None:
            for y in range(1, len(rows) - 1):
                if after in rows[y]:
                    lo = y + 1
                    break
            else:
                return None
            for y in range(lo, len(rows) - 1):
                x = rows[y].find(text)
                if x >= 0:
                    return x, y
            return None
        got = None
        for y in range(lo, len(rows) - 1):
            x = rows[y].find(text)
            if x >= 0:
                got = (x, y)
        return got

    def click_text(self, dk, tp, text, after=None):
        """Wait for ``text`` (see ``find``), then click its middle."""
        box = {}

        def there():
            box["at"] = self.find(dk, text, after)
            return box["at"] is not None
        yield there
        x, y = box["at"]
        self.click(tp, x + len(text) // 2, y)

    def menu(self, dk, tp, menu, label):
        """Open menu ``menu`` with a click on its label, then click ``label``."""
        app = dk.app
        yield lambda: bool(app._menu_x) and app.overlay is None
        menus = app.menus()
        mi = [_label(m[0]) for m in menus].index(menu)
        x0 = app._menu_x[mi][0]
        self.click(tp, x0, 0)
        yield lambda: app.overlay is not None
        items = app.menus()[mi][1]
        idx = [_label(it.get("label", "")) for it in items].index(label)
        self.assertFalse(items[idx].get("disabled"), "%s > %s is disabled" % (menu, label))
        self.click(tp, x0 + 1, 2 + idx)
        yield lambda: app.overlay is None or app.overlay is not None    # one pass

    def menu_labels(self, dk, menu):
        app = dk.app
        menus = app.menus()
        mi = [_label(m[0]) for m in menus].index(menu)
        return [(_label(it.get("label", "")), bool(it.get("disabled")))
                for it in menus[mi][1] if not it.get("sep")]

    def taskbar_at(self, dk, title):
        """The cell of the taskbar entry showing ``title``."""
        for x0, _x1, win in dk.desk._tasks:
            if win.title == title:
                return x0 + 2, dk.desk.y + dk.desk.h - 1
        return None

    def assert_clients_gone(self):
        """Every client the desk started is reaped and the server lists no
        client in any session."""
        for pid in self.pids:
            try:
                got, _st = os.waitpid(pid, os.WNOHANG)
            except ChildProcessError:
                got = pid
            self.assertNotEqual(got, 0, "client %d not reaped" % pid)
        end = time.monotonic() + 10
        while any(self.attached().values()) and time.monotonic() < end:
            time.sleep(0.05)
        self.assertEqual(set(self.attached().values()) - {0}, set(), self.attached())
        left = [p for p in self.env.pids() if "attach" in support.proc_cmdline(p)]
        self.assertEqual(left, [], support.describe(left) if left else "")


class Windows(DeskBase):
    def test_two_sessions_two_windows_typing_reaches_one(self):
        pa = self.session("alpha")
        pb = self.session("beta")
        dk, tp = self.make()
        self.assertEqual(sorted(s.name for s in dk.slots.values()), ["alpha", "beta"])
        self.assertTrue(all(w.raw for w in dk.desk.wins))
        self.assertEqual([w.title for w in dk.desk.order], ["alpha", "beta"])
        seen = {}

        def script():
            yield self.ready(dk, {"alpha": 1, "beta": 1})
            a = self.slot(dk, "alpha")
            dk.desk.lift(a.win)
            tp.feed(*"echo mark$((6*7))")
            tp.feed("ENTER")
            yield lambda: "mark42" in self.screen(pa)
            yield lambda: "mark42" in self.view_text(a)
            seen["b"] = self.screen(pb)
            seen["desk"] = self.desk_text(dk)
        self.drive(dk, script())
        self.assertNotIn("mark42", seen["b"])
        self.assertIn("alpha", seen["desk"])
        self.assertIn("beta", seen["desk"])
        self.assertEqual(seen["desk"].split("\n")[0].split()[:2], ["\u2261", "Session"])
        self.assert_clients_gone()

    def test_corner_drag_resizes_the_pane(self):
        pa = self.session("alpha")
        self.session("beta")
        dk, tp = self.make()
        seen = {}

        def script():
            yield self.ready(dk, {"alpha": 1, "beta": 1})
            dk.desk.lift(self.slot(dk, "alpha").win)
            v = self.slot(dk, "alpha").term.view
            yield lambda: self.pane_size(pa) == (v.w, v.h)
            seen["before"] = self.pane_size(pa)
            x, y, w, h = dk.desk.rect(self.slot(dk, "alpha").win)
            cx, cy = x + w - 1, y + h - 1
            tp.feed(("MOUSE_DOWN", cx, cy, 0), ("MOUSE_DRAG", cx - 20, cy - 5, 0),
                    ("MOUSE_UP", cx - 20, cy - 5, 0))
            yield lambda: dk.desk.rect(self.slot(dk, "alpha").win)[2:] == (w - 20, h - 5)
            seen["want"] = (w - 22, h - 7)
            yield lambda: self.pane_size(pa) == seen["want"]
        self.drive(dk, script())
        self.assertNotEqual(seen["before"], seen["want"])
        self.assert_clients_gone()

    def test_a_window_alone_can_be_dragged(self):
        self.session("alpha")
        dk, tp = self.make()
        seen = {}

        def script():
            yield self.ready(dk, {"alpha": 1})
            win = self.slot(dk, "alpha").win
            seen["work"] = dk.desk.work()
            x, y, w, h = seen["rect"] = dk.desk.rect(win)
            tp.feed(("MOUSE_DOWN", x + 4, y, 0), ("MOUSE_DRAG", 4, 1, 0), ("MOUSE_UP", 4, 1, 0))
            yield lambda: dk.desk.rect(win)[:2] == (0, 1)
        self.drive(dk, script())
        wx, wy, ww, wh = seen["work"]
        x, y, w, h = seen["rect"]
        self.assertEqual((w, h), (ww * 4 // 5, wh * 4 // 5))
        self.assertEqual((x, y), (wx + (ww - w) // 2, wy + (wh - h) // 2))
        self.assert_clients_gone()

    def test_close_detaches_and_a_dim_entry_opens_it_again(self):
        self.session("alpha")
        self.session("beta")
        dk, tp = self.make()
        seen = {}

        def script():
            yield self.ready(dk, {"alpha": 1, "beta": 1})
            win = self.slot(dk, "alpha").win
            dk.desk.lift(win)
            x, y, w, _h = dk.desk.rect(win)
            self.click(tp, x + w - 3, y)
            yield lambda: self.slot(dk, "alpha") is None
            yield lambda: self.attached() == {"alpha": 0, "beta": 1}
            seen["shelf"] = self.shelved(dk)
            seen["running"] = dk.app._running
            yield lambda: self.taskbar_at(dk, "alpha") is not None
            seen["bar"] = self.desk_text(dk).split("\n")[-1]
            self.click(tp, *self.taskbar_at(dk, "alpha"))
            yield lambda: self.slot(dk, "alpha") is not None
            yield self.ready(dk, {"alpha": 1, "beta": 1})
            seen["shelf2"] = self.shelved(dk)
        self.drive(dk, script())
        self.assertEqual(seen["shelf"], ["alpha"])
        self.assertTrue(seen["running"])
        self.assertIn("· alpha", seen["bar"])
        self.assertEqual(seen["shelf2"], [])
        self.assert_clients_gone()

    def test_ctrl_c_interrupts_the_shell_not_the_desk(self):
        pa = self.session("alpha")
        dk, tp = self.make()
        seen = {}

        def script():
            yield self.ready(dk, {"alpha": 1})
            tp.feed(*"sleep 30")
            tp.feed("ENTER")
            yield lambda: "sleep 30" in self.screen(pa)
            yield self.wait(0.3)
            tp.feed("CTRL_C")
            tp.feed(*"echo back$((1+1))")
            tp.feed("ENTER")
            yield lambda: "back2" in self.screen(pa)
            seen["running"] = dk.app._running
        self.drive(dk, script(), timeout=25)
        self.assertTrue(seen["running"])
        self.assert_clients_gone()

    def test_app_keys_reach_the_window(self):
        pa = self.session("alpha", ("cat", "-vT"))
        dk, tp = self.make()

        def script():
            yield self.ready(dk, {"alpha": 1})
            tp.feed("1", "TAB", "SHIFT_TAB", "F6", "2", "ENTER")
            yield lambda: "1^I^[[Z^[[17~2" in self.screen(pa)
        self.drive(dk, script(), timeout=25)
        self.assert_clients_gone()

    def test_a_client_that_ends_takes_its_window_and_says_why(self):
        self.session("alpha")
        self.session("beta")
        dk, tp = self.make()
        seen = {}

        def script():
            yield self.ready(dk, {"alpha": 1, "beta": 1})
            self.ctl("kill-session", {"target": "alpha"})
            yield lambda: self.slot(dk, "alpha") is None
            seen["toasts"] = [str(t) for t in getattr(dk.app, "_toasts", ())]
            seen["ended"] = list(dk.closed_clients)
            yield self.wait(3 * POLL)
            seen["wins"] = [w.key for w in dk.desk.wins if w.key not in dk.shelf]
            seen["beta"] = self.slot(dk, "beta").win.key
            seen["shelf"] = self.shelved(dk)
        self.drive(dk, script())
        self.assertEqual(seen["wins"], [seen["beta"]])
        self.assertEqual(seen["shelf"], [])
        (name, status, why), = seen["ended"]
        self.assertEqual(name, "alpha")
        self.assertTrue(why)
        self.assertTrue(any("alpha: " + why in t for t in seen["toasts"]), seen["toasts"])
        self.assert_clients_gone()

    def test_desk_key_opens_the_menu_bar_and_the_window_keeps_the_rest(self):
        pa = self.session("alpha", ("cat", "-vT"))
        dk, tp = self.make()
        seen = {}

        def script():
            yield self.ready(dk, {"alpha": 1})
            tp.feed("F12")
            yield lambda: dk.app.overlay is not None
            seen["row0"] = self.desk_text(dk).split("\n")[0]
            tp.feed("x")                    # not an item's letter in Session: nothing
            tp.feed("ESCAPE")
            yield lambda: dk.app.overlay is None
            tp.feed("q", "ENTER")
            yield lambda: "q" in self.screen(pa)
            seen["running"] = dk.app._running
        self.drive(dk, script(), timeout=25)
        self.assertIn("Session", seen["row0"])
        self.assertTrue(seen["running"])
        self.assert_clients_gone()


class Names(DeskBase):
    def test_a_name_that_starts_with_a_dash_opens(self):
        pa = self.session("-r")
        dk, tp = self.make()

        def script():
            yield self.ready(dk, {"-r": 1})
            tp.feed(*"echo dash$((2*3))")
            tp.feed("ENTER")
            yield lambda: "dash6" in self.screen(pa)
        self.drive(dk, script(), timeout=25)
        self.assertEqual(dk.closed_clients, [])
        self.assert_clients_gone()


class Small(DeskBase):
    size = (24, 5)

    def test_more_windows_than_fit_on_a_tiny_screen(self):
        for n in ("a", "b", "c", "d"):
            self.session(n)
        dk, tp = self.make()
        seen = {}

        def script():
            yield self.ready(dk, {"a": 1, "b": 1, "c": 1, "d": 1})
            seen["rects"] = [dk.desk.rect(w) for w in dk.desk.wins if w.open]
            seen["text"] = self.desk_text(dk)
        self.drive(dk, script())
        for x, y, w, h in seen["rects"]:
            self.assertTrue(0 <= x and x + w <= 24 and 1 <= y and y + h <= 5, seen["rects"])
        self.assertEqual(dk.closed_clients, [])
        self.assert_clients_gone()


class Positions(DeskBase):
    def test_saved_on_quit_and_restored(self):
        from conmux import desk_store
        self.session("alpha")
        dk, tp = self.make()
        seen = {}

        def script():
            yield self.ready(dk, {"alpha": 1})
            win = self.slot(dk, "alpha").win
            x, y, w, h = dk.desk.rect(win)
            # the title bar, pressed 4 cells in, dragged so the window starts at (7, 3)
            tp.feed(("MOUSE_DOWN", x + 4, y, 0), ("MOUSE_DRAG", 7 + 4, 3, 0),
                    ("MOUSE_UP", 7 + 4, 3, 0))
            yield lambda: dk.desk.rect(win)[:2] == (7, 3)
            seen["rect"] = dk.desk.rect(win)
        self.drive(dk, script())
        p = desk_store.path()
        self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o600)
        x, y, w, h = seen["rect"]
        self.assertEqual(desk_store.load(self.server)["windows"]["alpha"],
                         (x, y - 1, w, h, False))      # cells of the work area (row 1 on)
        self.assert_clients_gone()
        # the next desk puts it back there
        dk2, _tp = self.make()
        self.assertEqual(dk2.desk.rect(self.slot(dk2, "alpha").win), seen["rect"])
        self.assertEqual(dk2.finish(), [])


class Menus(DeskBase):
    """Each item of the menu bar, with the mouse."""

    def test_new_session_opens_a_window_on_it(self):
        self.session("alpha")
        dk, tp = self.make()
        seen = {}

        def script():
            yield self.ready(dk, {"alpha": 1})
            yield from self.menu(dk, tp, "Session", "New session")
            yield lambda: len(self.sessions()) == 2 and len(dk.slots) == 2
            name = (set(self.sessions()) - {"alpha"}).pop()
            seen["name"] = name
            yield self.ready(dk, {"alpha": 1, name: 1})
            seen["top"] = dk.active_slot().name
        self.drive(dk, script())
        self.assertEqual(seen["top"], seen["name"])
        self.assert_clients_gone()

    def test_new_session_named(self):
        self.session("alpha")
        dk, tp = self.make()
        seen = {}

        def script():
            yield self.ready(dk, {"alpha": 1})
            yield from self.menu(dk, tp, "Session", "New session named...")
            yield lambda: self.find(dk, "[ OK ]") is not None
            tp.feed(*"bad name")            # refused: a space
            yield from self.click_text(dk, tp, "[ OK ]")
            yield lambda: self.find(dk, "A-Z a-z 0-9") is not None
            tp.feed(*["BACKSPACE"] * 8)
            tp.feed(*"zeta")
            yield from self.click_text(dk, tp, "[ OK ]")
            yield lambda: "zeta" in self.sessions() and self.slot(dk, "zeta") is not None
            yield self.ready(dk, {"alpha": 1, "zeta": 1})
            # and Cancel makes nothing
            yield from self.menu(dk, tp, "Session", "New session named...")
            yield lambda: self.find(dk, "[ Cancel ]") is not None
            tp.feed(*"nope")
            yield from self.click_text(dk, tp, "[ Cancel ]")
            yield lambda: dk.app.overlay is None
            yield self.wait(3 * POLL)
            seen["names"] = sorted(self.sessions())
        self.drive(dk, script())
        self.assertEqual(seen["names"], ["alpha", "zeta"])
        self.assert_clients_gone()

    def test_close_window_open_session_and_open_all(self):
        for n in ("alpha", "beta", "gamma"):
            self.session(n)
        dk, tp = self.make()
        seen = {}

        def script():
            yield self.ready(dk, {"alpha": 1, "beta": 1, "gamma": 1})
            for n in ("gamma", "beta"):
                dk.desk.lift(self.slot(dk, n).win)
                yield from self.menu(dk, tp, "Session", "Close window")
                yield lambda n=n: self.slot(dk, n) is None
            yield lambda: self.attached() == {"alpha": 1, "beta": 0, "gamma": 0}
            seen["shelf"] = self.shelved(dk)
            yield from self.menu(dk, tp, "Session", "Open session...")
            yield from self.click_text(dk, tp, "gamma", after="Open session")
            yield lambda: self.slot(dk, "gamma") is not None
            yield self.ready(dk, {"alpha": 1, "beta": 0, "gamma": 1})
            seen["shelf2"] = self.shelved(dk)
            # Cancel in the list opens nothing
            yield from self.menu(dk, tp, "Session", "Open session...")
            yield from self.click_text(dk, tp, "Cancel", after="Open session")
            yield lambda: dk.app.overlay is None
            seen["shelf3"] = self.shelved(dk)
            yield from self.menu(dk, tp, "Session", "Open all")
            yield self.ready(dk, {"alpha": 1, "beta": 1, "gamma": 1})
            seen["shelf4"] = self.shelved(dk)
            seen["open"] = dict(self.menu_labels(dk, "Session"))["Open session..."]
        self.drive(dk, script())
        self.assertEqual(seen["shelf"], ["beta", "gamma"])
        self.assertEqual(seen["shelf2"], ["beta"])
        self.assertEqual(seen["shelf3"], ["beta"])
        self.assertEqual(seen["shelf4"], [])
        self.assertTrue(seen["open"])               # disabled: nothing left to open
        self.assert_clients_gone()

    def test_rename_session(self):
        from conmux import desk_store
        self.session("alpha")
        dk, tp = self.make()
        seen = {}

        def script():
            yield self.ready(dk, {"alpha": 1})
            yield from self.menu(dk, tp, "Session", "Rename session...")
            yield lambda: self.find(dk, "[ OK ]") is not None
            tp.feed(*["BACKSPACE"] * 5)
            tp.feed(*"omega")
            yield from self.click_text(dk, tp, "[ OK ]")
            yield lambda: "omega" in self.sessions()
            s = list(dk.slots.values())[0]
            seen["slot"] = (s.name, s.argv[-2], s.win.title.split(":")[0])
            yield self.wait(3 * POLL)
            seen["names"] = sorted(self.sessions())
        self.drive(dk, script())
        self.assertEqual(seen["slot"], ("omega", "-tomega", "omega"))
        self.assertEqual(seen["names"], ["omega"])
        self.assertEqual(sorted(desk_store.load(self.server)["windows"]), ["omega"])
        self.assert_clients_gone()

    def test_kill_session_asks_first(self):
        self.session("alpha")
        self.session("beta")
        dk, tp = self.make()
        seen = {}

        def script():
            yield self.ready(dk, {"alpha": 1, "beta": 1})
            dk.desk.lift(self.slot(dk, "beta").win)
            yield from self.menu(dk, tp, "Session", "Kill session...")
            yield from self.click_text(dk, tp, "Cancel", after="Kill session")
            yield lambda: dk.app.overlay is None
            yield self.wait(0.3)
            seen["after_cancel"] = sorted(self.sessions())
            yield from self.menu(dk, tp, "Session", "Kill session...")
            yield from self.click_text(dk, tp, " Kill ", after="Kill session beta?")
            yield lambda: sorted(self.sessions()) == ["alpha"]
            yield lambda: self.slot(dk, "beta") is None
            yield self.wait(3 * POLL)
            seen["shelf"] = self.shelved(dk)
        self.drive(dk, script())
        self.assertEqual(seen["after_cancel"], ["alpha", "beta"])
        self.assertEqual(seen["shelf"], [])
        self.assert_clients_gone()

    def test_window_menu(self):
        for n in ("alpha", "beta", "gamma"):
            self.session(n)
        dk, tp = self.make()
        seen = {}

        def rects():
            return [dk.desk.rect(self.slot(dk, n).win) for n in ("alpha", "beta", "gamma")]

        def script():
            yield self.ready(dk, {"alpha": 1, "beta": 1, "gamma": 1})
            yield from self.menu(dk, tp, "Window", "Cascade")
            yield lambda: len(set(r[:2] for r in rects())) == 3 and len(set(r[2:] for r in rects())) == 1
            seen["cascade"] = rects()
            yield from self.menu(dk, tp, "Window", "Tile")
            yield lambda: rects() != seen["cascade"]
            seen["tile"] = rects()
            top = dk.active_slot()
            yield from self.menu(dk, tp, "Window", "Maximize")
            yield lambda: top.win.maxed
            seen["max"] = dk.desk.rect(top.win) == dk.desk.work()
            yield from self.menu(dk, tp, "Window", "Restore")
            yield lambda: not top.win.maxed
            yield from self.menu(dk, tp, "Window", "Minimize")
            yield lambda: not top.win.open
            seen["min_active"] = dk.active_slot() is not top
            yield from self.menu(dk, tp, "Window", "1 alpha")
            yield lambda: dk.active_slot().name == "alpha"
            yield from self.menu(dk, tp, "Window", "3 gamma")      # the minimized one comes back
            yield lambda: dk.active_slot().name == "gamma" and self.slot(dk, "gamma").win.open
            order = []
            for _ in range(3):
                yield from self.menu(dk, tp, "Window", "Next window")
                yield self.wait(0.05)
                order.append(dk.active_slot().name)
            yield from self.menu(dk, tp, "Window", "Previous window")
            yield self.wait(0.05)
            order.append(dk.active_slot().name)
            seen["order"] = order
        self.drive(dk, script())
        self.assertTrue(seen["max"])
        self.assertTrue(seen["min_active"])
        self.assertEqual(len(set(seen["order"][:3])), 3)
        self.assertEqual(seen["order"][3], seen["order"][1])
        self.assert_clients_gone()

    def test_keys_help_and_quit(self):
        self.session("alpha")
        dk, tp = self.make()
        app = dk.app
        state = {"step": 0}
        script = iter([])

        def go():
            yield self.ready(dk, {"alpha": 1})
            yield from self.menu(dk, tp, "Desk", "Keys and mouse...")
            yield lambda: self.find(dk, "Drag a title bar") is not None
            state["help"] = True
            yield from self.click_text(dk, tp, " OK ", after="Keys and mouse")
            yield lambda: app.overlay is None
            yield from self.menu(dk, tp, "Desk", "Quit desk")
            state["quit"] = True
            yield lambda: False             # the desk ends the loop itself
        script = go()
        cur = {"cond": None}

        def step():
            try:
                while True:
                    if cur["cond"] is not None and not cur["cond"]():
                        return
                    cur["cond"] = next(script)
            except StopIteration:
                pass
        app.call_every(0.01, step)
        guard = app.call_later(TIMEOUT, app.quit)
        t0 = time.monotonic()
        dk.run()
        guard.cancel()
        self.assertTrue(state.get("help"))
        self.assertTrue(state.get("quit"))
        self.assertTrue(dk.quitting)
        self.assertLess(time.monotonic() - t0, TIMEOUT - 5)
        self.assert_clients_gone()

    def test_start_button_opens_the_menu_bar(self):
        self.session("alpha")
        dk, tp = self.make()
        seen = {}

        def script():
            yield self.ready(dk, {"alpha": 1})
            self.click(tp, 1, dk.desk.y + dk.desk.h - 1)
            yield lambda: dk.app.overlay is not None
            yield lambda: "New session" in self.desk_text(dk).split("\n")[2]
            seen["row1"] = self.desk_text(dk).split("\n")[2]
            self.click(tp, 60, 20)                  # outside: closes it
            yield lambda: dk.app.overlay is None
        self.drive(dk, script())
        self.assertIn("New session", seen["row1"])
        self.assert_clients_gone()


class RightClick(DeskBase):
    def test_title_bar_desktop_and_window(self):
        pa = self.session("alpha")
        dk, tp = self.make()
        seen = {}
        sent = []

        def script():
            yield self.ready(dk, {"alpha": 1})
            slot = self.slot(dk, "alpha")
            win = slot.win
            x, y, w, h = dk.desk.rect(win)
            # the title bar: the window's menu
            self.click(tp, x + 6, y, 2)
            yield from self.click_text(dk, tp, "Maximize")
            yield lambda: win.maxed
            self.click(tp, x + 6, dk.desk.y, 2)
            yield from self.click_text(dk, tp, "Restore")
            yield lambda: not win.maxed
            # the bare desktop: the desktop menu
            x, y, w, h = dk.desk.rect(win)
            self.click(tp, x + w + 2 if x + w + 2 < 120 else 0, dk.desk.y + 1, 2)
            yield lambda: self.find(dk, "New session") is not None
            seen["desktop"] = dk.app.overlay is not None
            tp.feed("ESCAPE")
            yield lambda: dk.app.overlay is None
            # inside the window: the program gets it, no desk menu
            real = slot.term.write

            def spy(data):
                sent.append(data)
                return real(data)
            slot.term.write = spy
            self.click(tp, x + 5, y + 3, 2)
            yield lambda: bool(sent)
            yield self.wait(0.2)
            seen["overlay"] = dk.app.overlay
            slot.term.write = real
        self.drive(dk, script())
        self.assertTrue(seen["desktop"])
        self.assertIsNone(seen["overlay"])
        self.assertTrue(any(b"\x1b[<2;" in bytes(d) or b"\x1b[M" in bytes(d) for d in sent), sent)
        self.assert_clients_gone()


class Sessions(DeskBase):
    def test_no_server_then_new_session_starts_it(self):
        from conmux import desk
        self.srv.stop()
        with mock.patch.dict(os.environ, {"CONMUX": "/nowhere.sock", "CONMUX_PANE": "77",
                                          "TMUX": "/tmp/tmux-x,1,0"}):
            dk, tp = self.make(sessions=False)
            self.assertIsNone(dk.known)
            seen = {"hint": dk.desk.hint_text}

            def script():
                yield lambda: "no server" in self.desk_text(dk)
                yield from self.menu(dk, tp, "Session", "New session")
                yield lambda: len(dk.slots) == 1
                name = list(dk.slots.values())[0].name
                yield self.ready(dk, {name: 1})
                tp.feed(*'echo "C=$CONMUX P=$CONMUX_PANE X=$TMUX D=$(pwd)"')
                tp.feed("ENTER")
                pane = self.pane_of(name)
                seen["pane"] = pane
                yield lambda: "D=/" in self.screen(pane)
                seen["out"] = self.screen(pane).replace("\n", "")
                seen["known"] = dict(dk.known)
            self.drive(dk, script())
        self.assertIn("no server", seen["hint"])
        sock = self.env.socket(self.server)
        self.assertIn("C=%s P=%d X= D=%s" % (sock, seen["pane"], os.path.expanduser("~")),
                      seen["out"])
        self.assertEqual(len(seen["known"]), 1)
        self.assertEqual(desk.new_args()["cwd"], os.path.expanduser("~"))
        self.assert_clients_gone()

    def test_new_session_takes_no_desk_variables(self):
        self.session("alpha")
        dk, tp = self.make()
        seen = {}

        def script():
            yield self.ready(dk, {"alpha": 1})
            with mock.patch.dict(os.environ, {"CONMUX": "/nowhere.sock", "CONMUX_PANE": "77",
                                              "DESK_ONLY_MARK": "leak", "LANG": "C.UTF-8"}):
                yield from self.menu(dk, tp, "Session", "New session")
                yield lambda: len(dk.slots) == 2
            name = dk.active_slot().name
            yield self.ready(dk, {"alpha": 1, name: 1})
            tp.feed(*'echo "C=$CONMUX P=$CONMUX_PANE M=$DESK_ONLY_MARK L=$LANG D=$(pwd)"')
            tp.feed("ENTER")
            pane = seen["pane"] = self.pane_of(name)
            yield lambda: "D=/" in self.screen(pane)
            seen["out"] = self.screen(pane).replace("\n", "")
        self.drive(dk, script())
        self.assertIn("C=%s P=%d M= L=C.UTF-8 D=%s" % (self.env.socket(self.server), seen["pane"],
                                                        os.path.expanduser("~")), seen["out"])
        self.assert_clients_gone()

    def test_kill_the_last_session_then_create_one(self):
        self.session("alpha")
        dk, tp = self.make()
        seen = {}

        def script():
            yield self.ready(dk, {"alpha": 1})
            yield from self.menu(dk, tp, "Session", "Kill session...")
            yield from self.click_text(dk, tp, " Kill ", after="Kill session alpha?")
            yield lambda: not dk.slots and dk.known is None
            yield lambda: not self.srv.alive()
            seen["hint"] = dk.desk.hint_text
            seen["text"] = self.desk_text(dk)
            yield from self.menu(dk, tp, "Session", "New session")
            yield lambda: len(dk.slots) == 1
            name = list(dk.slots.values())[0].name
            yield self.ready(dk, {name: 1})
            tp.feed(*"echo again$((3*3))")
            tp.feed("ENTER")
            yield lambda: "again9" in self.screen(self.pane_of(name))
            seen["known"] = sorted(s["name"] for s in dk.known.values())
            seen["name"] = name
        self.drive(dk, script())
        self.assertIn("no server", seen["hint"])
        self.assertIn("no server", seen["text"])
        self.assertEqual(seen["known"], [seen["name"]])
        self.assert_clients_gone()

    def test_no_kill_or_rename_of_a_session_from_a_server_that_went(self):
        """A menu built before the server was lost and started again (it
        reuses session ids): its Kill and Rename touch nothing, and no
        question is asked."""
        from conmux import desk_menu
        self.session("alpha")
        dk, tp = self.make()
        asked = []
        dk.app.confirm = lambda *a, **k: asked.append(a) or True
        seen = {}

        def script():
            yield self.ready(dk, {"alpha": 1})
            old = self.slot(dk, "alpha")
            seen["old_id"] = old.sid
            menu = dk.app.menus()               # built now, picked after the restart
            items = dict((_label(it["label"]), it["action"]) for it in menu[1][1]
                         if not it.get("sep"))
            self.srv.stop()
            yield lambda: dk.known is None and self.slot(dk, "alpha") is None
            self.srv = support.ServerProc(self.env, self.server)
            self.addCleanup(self.srv.stop)
            self.session("alpha")
            yield lambda: dk.known is not None and len(dk.known) == 1
            seen["new_id"] = list(dk.known)[0]
            # the stale slot, also when it were still on the desk
            dk.slots[old.win.key] = old
            with mock.patch.object(desk_menu, "ask_name", lambda *a, **k: asked.append(a) or "zz"):
                items["Kill session..."](dk.app)
                items["Rename session..."](dk.app)
            del dk.slots[old.win.key]
            # a shelf entry's info from before the restart
            dk.kill_dialog(None, {"id": seen["old_id"], "name": "alpha"}, old.gen)
            yield self.wait(3 * POLL)
            seen["names"] = sorted(self.sessions())
            seen["overlay"] = dk.app.overlay
        self.drive(dk, script())
        self.assertEqual(seen["old_id"], seen["new_id"])        # the id came back
        self.assertEqual(seen["names"], ["alpha"])
        self.assertEqual(asked, [])
        self.assertIsNone(seen["overlay"])
        self.assert_clients_gone()

    def test_rename_from_another_terminal(self):
        from conmux import desk_store
        self.session("alpha")
        self.session("beta")
        desk_store.save(self.server, {"alpha": (3, 2, 50, 12, False)}, ["alpha"])
        dk, tp = self.make()
        seen = {}

        def script():
            yield self.ready(dk, {"alpha": 1, "beta": 1})
            dk.desk.close(self.slot(dk, "beta").win)       # minimized: its taskbar entry follows
            self.ctl("rename-session", {"target": "alpha", "name": "omega"})
            self.ctl("rename-session", {"target": "beta", "name": "delta"})
            yield lambda: self.slot(dk, "omega") is not None and self.slot(dk, "delta") is not None
            yield lambda: self.slot(dk, "omega").win.title.startswith("omega")
            s = self.slot(dk, "delta")
            seen["delta"] = (s.win.title.split(":")[0], s.argv[-2])
            seen["bar"] = self.desk_text(dk).split("\n")[-1]
        self.drive(dk, script())
        self.assertEqual(seen["delta"], ("delta", "-tdelta"))
        self.assertIn("omega", seen["bar"])
        saved = desk_store.load(self.server)["windows"]
        self.assertEqual(sorted(saved), ["delta", "omega"])        # "alpha" went
        self.assertEqual(saved["omega"], (3, 2, 50, 12, False))
        self.assert_clients_gone()

    def test_a_session_made_elsewhere_gets_a_dim_entry(self):
        self.session("alpha")
        dk, tp = self.make()
        seen = {}

        def script():
            yield self.ready(dk, {"alpha": 1})
            self.session("later")
            yield lambda: self.shelved(dk) == ["later"]
            yield lambda: self.taskbar_at(dk, "later") is not None
            seen["attached"] = self.attached()["later"]
            self.click(tp, *self.taskbar_at(dk, "later"))
            yield lambda: self.slot(dk, "later") is not None
            yield self.ready(dk, {"alpha": 1, "later": 1})
        self.drive(dk, script())
        self.assertEqual(seen["attached"], 0)       # not opened by itself
        self.assert_clients_gone()

    def test_at_most_auto_open_windows_at_the_start(self):
        from conmux import desk
        for n in ("s1", "s2", "s3", "s4"):
            self.session(n)
        with mock.patch.object(desk, "AUTO_OPEN", 2):
            dk, tp = self.make()
        seen = {}

        def script():
            yield self.ready(dk, {"s1": 1, "s2": 1, "s3": 0, "s4": 0})
            seen["shelf"] = self.shelved(dk)
            seen["labels"] = [w.title.split(":")[0] for w in dk.desk.order]
            seen["open"] = dict(self.menu_labels(dk, "Session"))["Open session..."]
        self.drive(dk, script())
        self.assertEqual(seen["shelf"], ["s3", "s4"])
        self.assertEqual(seen["labels"], ["s1", "s2", "s3", "s4"])
        self.assertFalse(seen["open"])              # enabled
        self.assert_clients_gone()

    def test_own_session_left_out_of_the_poll_and_the_open_list(self):
        self.session("alpha")
        self.session("beta")
        own = self.sessions()["alpha"]["id"]
        dk, tp = self.make(own=(own, "alpha"))
        seen = {}

        def script():
            yield self.ready(dk, {"alpha": 0, "beta": 1})
            n = dk.watch.polls
            yield lambda: dk.watch.polls >= n + 2
            self.ctl("rename-session", {"target": "alpha", "name": "alpha2"})
            yield lambda: dk.watch.polls >= n + 5
            seen["shelf"] = self.shelved(dk)
            seen["known"] = sorted(s["name"] for s in dk.known.values())
            seen["open"] = dict(self.menu_labels(dk, "Session"))["Open session..."]
        self.drive(dk, script())
        self.assertEqual(seen["shelf"], [])
        self.assertEqual(seen["known"], ["beta"])
        self.assertTrue(seen["open"])               # disabled
        self.assert_clients_gone()


class Quit(DeskBase):
    def test_sigterm_with_a_dialog_open(self):
        self.session("alpha")
        dk, tp = self.make()
        seen = {}
        before = signal.getsignal(signal.SIGTERM)

        def script():
            yield self.ready(dk, {"alpha": 1})
            yield from self.menu(dk, tp, "Session", "Kill session...")
            yield lambda: self.find(dk, "Kill session alpha?") is not None
            seen["t0"] = time.monotonic()
            os.kill(os.getpid(), signal.SIGTERM)
            yield lambda: False             # the signal ends the loop
        t0 = time.monotonic()
        self.drive(dk, script(), signals=True)
        self.assertTrue(dk.quitting)
        self.assertLess(time.monotonic() - seen["t0"], 5.0)
        self.assertIsNone(dk.app.overlay)
        self.assertEqual(sorted(self.sessions()), ["alpha"])     # not killed
        self.assertIs(signal.getsignal(signal.SIGTERM), before)
        self.assertLess(time.monotonic() - t0, TIMEOUT)
        self.assert_clients_gone()


@unittest.skipUnless(LINUX, "Linux only")
class Entry(DeskBase):
    def test_own_session_is_found(self):
        from conmux import desk
        pa = self.session("alpha")
        self.session("beta")
        sid = self.sessions()["alpha"]["id"]
        with mock.patch.dict(os.environ, {"CONMUX": self.srv.socket, "CONMUX_PANE": str(pa)}):
            self.assertEqual(desk.own_session(self.server), "alpha")
            self.assertEqual(desk.own_pane_session(self.server), (sid, "alpha"))
        with mock.patch.dict(os.environ, {"CONMUX": "/elsewhere.sock", "CONMUX_PANE": str(pa)}):
            self.assertIsNone(desk.own_session(self.server))
        self.assertIsNone(desk.own_session(self.server))

    def test_no_server_opens_an_empty_desk(self):
        from conmux import desk
        self.srv.stop()
        made = []

        class Fake(object):
            def __init__(self, server, own=None, **kw):
                made.append((server, own))

            def open_all(self, sessions):
                made.append(sessions)

            def run(self, signals=False):
                made.append(signals)
                return 0
        with mock.patch.object(desk, "SessionDesk", Fake):
            self.assertEqual(desk.run(self.server), 0)
        self.assertEqual(made, [(self.server, None), None, True])

    def test_client_command(self):
        from conmux import desk
        argv = desk.client_argv("dk", "alpha")
        self.assertEqual(argv[1:], ["-m", "conmux", "attach", "-Ldk", "-talpha",
                                    "--no-status"])
        # names may start with "-": each still reaches attach as the value
        for server, name in (("dk", "-r"), ("-x", "--force"), ("dk", "-5")):
            args = cli.build_parser().parse_args(desk.client_argv(server, name)[3:])
            self.assertEqual((args.command, args.server, args.target, args.read_only,
                              args.force, args.no_status),
                             ("attach", server, name, False, False, True))
        env = desk.client_env()
        self.assertIsNone(env["CONMUX"])
        self.assertIsNone(env["CONMUX_PANE"])

    def test_new_args_pass_only_client_variables(self):
        from conmux import desk
        args = desk.new_args("x", {"CONMUX": "/s", "CONMUX_PANE": "3", "TERM": "dumb",
                                   "COLUMNS": "9", "LANG": "C", "LC_ALL": "C", "FOO": "1"})
        self.assertEqual(sorted(args["env"]), ["LANG=C", "LC_ALL=C"])
        self.assertEqual(args["name"], "x")
        self.assertTrue(os.path.isabs(args["cwd"]))


@unittest.skipUnless(LINUX, "Linux only")
class Idle(DeskBase):
    """An idle desk with ten sessions (nine windows, ``AUTO_OPEN``): the CPU
    ticks of this process over ten seconds (the desk's loop and its poll;
    the clients are processes of their own and are measured apart)."""
    SECS = 10.0

    def test_idle_cpu(self):
        from conmux import desk
        names = ["i%d" % k for k in range(10)]
        for n in names:
            self.session(n)
        dk, tp = self.make(interval=desk.desk_poll.INTERVAL)
        app = dk.app
        hz = os.sysconf("SC_CLK_TCK")
        got = {}
        want = dict((n, 1) for n in names[:desk.AUTO_OPEN])
        want.update((n, 0) for n in names[desk.AUTO_OPEN:])

        def clients():
            total = 0
            for s in dk.slots.values():
                try:
                    with open("/proc/%d/stat" % s.term.pid) as f:
                        f = f.read().rsplit(")", 1)[1].split()
                    total += int(f[11]) + int(f[12])
                except (OSError, ValueError, IndexError):
                    pass
            return total

        def start():
            if not self.ready(dk, want)():
                app.call_later(0.2, start)
                return
            app.call_later(2.0, measure)        # let the first frames settle

        def measure():
            t = os.times()
            got["t0"], got["c0"], got["p0"] = t.user + t.system, clients(), dk.watch.polls
            app.call_later(self.SECS, done)

        def done():
            t = os.times()
            got["ticks"] = round((t.user + t.system - got["t0"]) * hz)
            got["client_ticks"] = clients() - got["c0"]
            got["polls"] = dk.watch.polls - got["p0"]
            dk.quit()
        app.call_later(0.2, start)
        guard = app.call_later(TIMEOUT + self.SECS, app.quit)
        dk.run()
        guard.cancel()
        self.assertIn("ticks", got, "the desk did not get ready")
        sys.stderr.write("\n[desk idle] %d windows, %d sessions: %d CPU ticks of the desk "
                         "in %.0f s (%d polls), %d ticks of the %d clients (HZ=%d)\n"
                         % (len(dk.names), len(names), got["ticks"], self.SECS, got["polls"],
                            got["client_ticks"], desk.AUTO_OPEN, hz))
        self.assertLessEqual(got["ticks"], 30)
        self.assertGreaterEqual(got["polls"], int(self.SECS / desk.desk_poll.INTERVAL) - 2)
        self.assert_clients_gone()


if __name__ == "__main__":
    unittest.main()
