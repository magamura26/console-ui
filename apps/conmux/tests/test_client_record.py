"""X6.5: the client's Record menu against a real foreground server (the
real ClientApp headless on a PipeTransport): start and stop a recording by
key and through the menu (0600, plays in ReplaySource), record-mark lands
as a MARK, rewind shows a screen that was replaced while the live pane
runs on, save-replay writes a file the player opens, open recording; the
registry reaches every new command by key, menu and palette; the shared
scrub-bar deck on a recording file."""
import os
import select
import shutil
import sys
import tempfile
import time
import unittest

from tests.fake_server import isolate_env, make_client, row_text

from conmux import client_commands as C  # noqa: E402
from conmux import proto as P  # noqa: E402

LINUX = sys.platform.startswith("linux")
PREFIX = "CTRL_B"
NEW_COMMANDS = {"record-start": "R", "record-stop": "E", "record-mark": "M",
                "flight-recorder": "F", "rewind": "U", "save-replay": "Y",
                "open-recording": "O"}


class RegistryTests(unittest.TestCase):
    def test_record_commands_in_every_surface(self):
        app, fs = make_client(self)
        reg = app.registry
        for cid, key in NEW_COMMANDS.items():
            c = reg.get(cid)
            self.assertIsNotNone(c, cid)
            self.assertEqual(c.menu, "Record", cid)
            self.assertEqual(reg.binding(cid)[0], key, cid)
            self.assertEqual(reg.prefix_table()[key], cid)
        bar = dict(app.build_menubar())
        rec = {it["command"]: it for it in bar["&Record"]}
        self.assertEqual(set(rec), set(NEW_COMMANDS))
        for cid, key in NEW_COMMANDS.items():
            self.assertEqual(rec[cid]["hint"], "Ctrl+B %s" % key)
        pal = [e[0] for e in reg.palette(app, app.run_command)]
        for cid in NEW_COMMANDS:
            self.assertTrue(any(reg.get(cid).plain_label in label for label in pal), cid)
        # enabled(): nothing is recorded, so nothing to stop
        self.assertTrue(rec["record-start"]["disabled"] is False)
        self.assertTrue(rec["rewind"]["disabled"] is False)
        self.assertTrue(rec["record-stop"]["disabled"])

    def test_read_only_client_can_only_open_a_recording(self):
        app, fs = make_client(self, readonly=True)
        bar = dict(app.build_menubar())
        rec = {it["command"]: it["disabled"] for it in bar["&Record"]}
        self.assertEqual([c for c, off in rec.items() if not off], ["open-recording"])

    def test_record_flag_enables_stop_and_shows_rec(self):
        from tests.fake_server import compose, layout_obj, three_panes
        tree, _r = three_panes(80, 24)
        app, fs = make_client(self, obj=layout_obj(80, 24, [1, 2, 3], tree,
                                                    flags={2: P.PF_RECORDING}))
        self.assertTrue(app.registry.get("record-stop").enabled(app))
        self.assertIn("REC", row_text(compose(app), 24))


# ---- the deck (the player's scrub bar) on a file, without a server --------------------

@unittest.skipUnless(LINUX, "recordings are written on Linux")
class DeckTests(unittest.TestCase):
    def setUp(self):
        from tests.test_rec_format import Rec
        d = tempfile.mkdtemp(prefix="conmux-deck-", dir="/tmp")
        self.addCleanup(shutil.rmtree, d, True)
        self.path = os.path.join(d, "r.cmrec")
        r = Rec(self.path, "diff")
        t = 0.0
        for i in range(40):
            t += 0.5
            r.feed(t, "replayed line %d\r\n" % i)
        r.close()

    def test_replay_view_in_a_pane_and_its_bar(self):
        from tests.fake_server import compose
        app, fs = make_client(self)
        app.open_deck(1, self.path, "replay")
        deck = app.decks[1]
        deck.pause()
        deck.key("END")
        scr = compose(app)
        v = app.views[1]
        rows = [row_text(scr, y, 0, v.w) for y in range(v.h)]
        self.assertTrue(any("replayed line 39" in r for r in rows[:-1]))
        self.assertRegex(rows[-1], r"‖ 00:\d\d / 00:\d\d")  # the bar, last row of the pane
        self.assertIn("REPLAY 00:", row_text(scr, 24))
        app._dispatch("HOME")
        self.assertEqual(deck.src.time, 0)
        x0, x1 = deck.track(v.x, v.w)
        app._dispatch(("MOUSE_DOWN", x1 - 2, v.y + v.h - 1, 0))
        self.assertGreater(deck.src.time, 15)
        app._dispatch("ESCAPE")
        self.assertNotIn(1, app.decks)
        scr = compose(app)
        self.assertIn("pane 1 line 0", row_text(scr, 0, 0, v.w))
        self.assertNotIn("REPLAY", row_text(scr, 24))
        self.assertEqual([n for n, d in fs.take() if n in ("INPUT", "COMMAND")], [])


# ---- against a real server ------------------------------------------------------------

@unittest.skipUnless(LINUX, "the server is Linux only")
class RealServerRecord(unittest.TestCase):
    COLS, ROWS = 100, 31

    def setUp(self):
        from tests.support import ServerProc, TempEnv
        isolate_env(self)
        self.env = TempEnv()
        self.addCleanup(self.env.close)
        self.env.apply()                    # the client finds the same state dir
        self.srv = ServerProc(self.env, "rec")
        self.addCleanup(self.srv.stop)

    def client(self):
        from console_ui.transport import PipeTransport
        from conmux.client_app import STATUS_ROWS, ClientApp
        from conmux.client_conn import Connection
        from tests.support import spawn
        app = ClientApp(transport=PipeTransport(self.COLS, self.ROWS), cfg={})
        conn = Connection.connect(self.srv.socket)
        conn.handshake(size=app.client_size(), new=True, status_rows=STATUS_ROWS)
        app.conn = conn
        app.startup = ("new", spawn(self.env, name="rec", command=["sh"]))
        self.addCleanup(app.stop)
        app.start()
        self.wait(app, lambda: app.active_pane in app.sources
                  and app.sources[app.active_pane].mirror.valid, "the first keyframe")
        self.wait(app, lambda: any(l.endswith("$") or l.endswith("#")
                                   for l in self.pane_text(app)), "a prompt")
        return app

    def wait(self, app, pred, what, timeout=20.0):
        end = time.monotonic() + timeout
        while not pred():
            left = end - time.monotonic()
            if left <= 0:
                self.fail("timed out waiting for %s\nserver log:\n%s" % (what, self.srv.log()))
            if app.conn.closed:
                self.fail("connection closed waiting for %s: %s" % (what, app.exit_message))
            select.select([app.conn.sock], [], [], min(left, 0.5))
            app.on_readable()
            if app.conn.pending:
                app.conn.flush()

    def pane_text(self, app):
        m = app.sources[app.active_pane].mirror
        return ["".join(r[0]).rstrip() for r in m.rows] if m.valid else []

    def screen(self, app):
        app.repaint()
        return [row_text(app.screen, y) for y in range(app.rows)]

    def keys(self, app, *keys):
        for k in keys:
            app._dispatch(k)
        app.conn.flush()

    def type(self, app, text):
        self.keys(app, *(list(text) + ["ENTER"]))

    def flags(self, app):
        return app.layout.flags(app.active_pane)

    def check_file(self, path, needle):
        from conmux.player import ReplaySource
        self.assertTrue(os.path.isfile(path), path)
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        src = ReplaySource(path)
        self.addCleanup(src.close)
        src.seek(src.duration)
        self.assertTrue(any(needle in line for line in src.text()), src.text())
        return src

    def test_record_by_key_and_menu_with_a_mark(self):
        app = self.client()
        # start by key (the dialog's default: this pane, diff)
        app.transport.feed("ENTER")
        self.keys(app, PREFIX, "R")
        self.wait(app, lambda: self.flags(app) & P.PF_RECORDING, "PF_RECORDING")
        self.assertIn("REC", self.screen(app)[self.ROWS - 1])
        self.assertTrue(app.registry.get("record-stop").enabled(app))
        app.transport.feed(list("bookmark one") + ["ENTER"])
        self.keys(app, PREFIX, "M")
        self.type(app, "echo first-$((20+3))")
        self.wait(app, lambda: "first-23" in self.pane_text(app), "the output")
        # stop through the menu bar
        items = {it["command"]: it for _m, its in app.build_menubar() for it in its}
        self.assertFalse(items["record-stop"]["disabled"])
        items["record-stop"]["action"](app)
        app.conn.flush()
        self.wait(app, lambda: len(app.stopped) == 1, "the stopped recording")
        self.wait(app, lambda: not self.flags(app) & P.PF_RECORDING, "the flag cleared")
        self.assertNotIn("REC", self.screen(app)[self.ROWS - 1])
        info = app.stopped[0]
        self.assertEqual(info["mode"], "diff")
        src = self.check_file(info["path"], "first-23")
        self.assertEqual([m[1:4:2] for m in src.marks() if m[1] == "U"], [("U", "bookmark one")])
        self.assertTrue(any(info["path"] in t[0] for t in app._toasts))
        # start through the menu (session, stream), stop by key
        app.transport.feed("DOWN", "DOWN", "DOWN", "ENTER")
        items = {it["command"]: it for _m, its in app.build_menubar() for it in its}
        items["record-start"]["action"](app)
        app.conn.flush()
        self.wait(app, lambda: self.flags(app) & P.PF_RECORDING, "PF_RECORDING again")
        self.type(app, "echo second-$((30+4))")
        self.wait(app, lambda: "second-34" in self.pane_text(app), "the output")
        self.keys(app, PREFIX, "E")
        self.wait(app, lambda: len(app.stopped) == 2, "the second recording")
        info = app.stopped[1]
        self.assertEqual(info["mode"], "stream")
        self.check_file(info["path"], "second-34")

    def test_rewind_shows_a_replaced_screen_while_the_pane_runs_on(self):
        from tests.support import RawClient
        app = self.client()
        pane = app.active_pane
        # A lines, held long enough to be recorded, then cleared, then B lines
        self.type(app, "for i in $(seq 1 40); do echo AAAA$i; done; sleep 0.5")
        self.wait(app, lambda: any(l.endswith("$") or l.endswith("#") for l in
                                   self.pane_text(app)) and "AAAA40" in self.pane_text(app),
                  "the A lines and the prompt")
        self.type(app, "printf '\\033[H\\033[2J'")
        self.wait(app, lambda: "AAAA40" not in self.pane_text(app), "the clear")
        self.type(app, "for i in $(seq 1 40); do echo BBBB$i; done")
        self.wait(app, lambda: "BBBB40" in self.pane_text(app), "the B lines")
        self.keys(app, PREFIX, "U")
        self.wait(app, lambda: pane in app.decks, "the rewind view")
        deck = app.decks[pane]
        path = deck.path
        self.assertTrue(os.path.isfile(path))
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        rows = self.screen(app)
        self.assertTrue(any("BBBB40" in r for r in rows))          # it opens at the end
        self.assertIn("REWIND", rows[self.ROWS - 1])
        # back to the A screen: Home, then search for it
        app.transport.feed(list("AAAA40") + ["ENTER"])
        self.keys(app, "HOME", "/")
        self.assertIn("found", deck.message)
        rows = self.screen(app)
        self.assertTrue(any(r.startswith("AAAA40") for r in rows), rows)
        self.assertFalse(any("BBBB" in r for r in rows))
        # the pane runs on underneath (input from another client)
        ctl = RawClient(self.srv.socket)
        self.addCleanup(ctl.close)
        ctl.hello(size=None, mode="control")
        ctl.ok("send-keys", {"pane": pane, "text": "echo live-$((5*9))\r"})
        self.wait(app, lambda: "live-45" in self.pane_text(app), "output during the rewind")
        rows = self.screen(app)
        self.assertFalse(any("live-45" in r for r in rows))        # not on the rewind view
        self.assertTrue(any(r.startswith("AAAA40") for r in rows))
        # Esc: live again, the rewind file deleted by rewind-close
        self.keys(app, "ESCAPE")
        self.assertNotIn(pane, app.decks)
        self.wait(app, lambda: not os.path.exists(path), "rewind-close")
        rows = self.screen(app)
        self.assertTrue(any("live-45" in r for r in rows), rows)
        self.assertNotIn("REWIND", rows[self.ROWS - 1])

    def test_save_replay_and_open_recording(self):
        app = self.client()
        pane = app.active_pane
        self.type(app, "echo saved-$((6*7))")
        self.wait(app, lambda: "saved-42" in self.pane_text(app), "the output")
        app.transport.feed("ENTER")                             # minutes: empty, all of it
        self.keys(app, PREFIX, "Y")
        self.wait(app, lambda: app.saved, "the saved replay")
        path = app.saved[0]
        self.assertTrue(any(path in t[0] for t in app._toasts))
        self.check_file(path, "saved-42")
        self.assertEqual(os.path.dirname(path),
                         os.path.join(self.env.statedir(), "recordings"))
        # flight recorder off and on again
        self.keys(app, PREFIX, "F")
        self.wait(app, lambda: any("flight recorder off" in t[0] for t in app._toasts),
                  "flight recorder off")
        self.keys(app, PREFIX, "F")
        self.wait(app, lambda: any("flight recorder on" in t[0] for t in app._toasts),
                  "flight recorder on")
        # open recording: the file dialog starts in the recordings
        seen = []

        def dialog(title, start=".", mode="open", filters=None):
            seen.append(start)
            return path
        app.file_dialog = dialog
        self.keys(app, PREFIX, "O")
        self.assertEqual(seen, [os.path.join(self.env.statedir(), "recordings")])
        deck = app.decks[pane]
        deck.pause()
        deck.key("END")
        del app._toasts[:]                                      # nothing over the pane
        rows = self.screen(app)
        self.assertIn("REPLAY", rows[self.ROWS - 1])
        self.assertTrue(any("saved-42" in r for r in rows), rows)
        self.keys(app, "q")
        self.assertNotIn(pane, app.decks)
        self.assertTrue(os.path.exists(path))                   # a recording stays


if __name__ == "__main__":
    unittest.main()
