"""Client side of X7.2 to X7.6 against the fake server: what each command
sends, how replies are shown, the registry entries (key, menu, palette)."""
import json
import os
import unittest
from unittest import mock

from tests.fake_server import compose, layout_obj, make_client, pump, row_text, three_panes  # noqa: F401

from conmux import client_commands as C  # noqa: E402
from conmux import layouts  # noqa: E402
from conmux import proto as P  # noqa: E402

PREFIX = "CTRL_B"
GOOD = {"version": 1, "windows": [{"name": "dev", "preset": "tiled",
                                   "panes": [{"cwd": "/tmp"}, {}, {}]}]}


def commands_sent(fs):
    return [(d[1], d[2]) for n, d in fs.take() if n == "COMMAND"]


def last_req(fs):
    got = [d for n, d in fs.take() if n == "COMMAND"]
    return got[-1][0], got[-1][1], got[-1][2]


class Base(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(P.os, "getcwd", lambda: "/home/test")
        p.start()
        self.addCleanup(p.stop)

    def run_keys(self, app, *keys):
        app._dispatch(PREFIX)
        for k in keys:
            app._dispatch(k)

    def put(self, name, data, mode=0o600):
        d = layouts.layouts_dir()
        os.makedirs(d, mode=0o700, exist_ok=True)
        path = os.path.join(d, name + ".json")
        with open(path, "w") as f:
            f.write(data if isinstance(data, str) else json.dumps(data))
        if os.name == "posix":
            os.chmod(path, mode)
        return path

    def toasts(self, app):
        return [t[0] for t in app._toasts]


class Registry(Base):
    def test_entries(self):
        reg = C.Registry(C.default_commands())
        for n, name in enumerate(layouts.PRESETS, 1):
            cmd = reg.get("layout-" + name)
            self.assertEqual((cmd.menu, reg.binding(cmd.id)[0]), ("Window", "ALT_%d" % n))
        self.assertEqual(reg.binding("next-layout")[0], " ")
        self.assertEqual(reg.hint("next-layout"), "Ctrl+B Space")
        self.assertEqual(reg.hint("layout-tiled"), "Ctrl+B Alt+5")
        for cid in ("new-window-layout", "save-layout"):
            self.assertEqual(reg.get(cid).menu, "Window")


class Presets(Base):
    def test_each_key_sends_its_preset(self):
        app, fs = make_client(self)
        for n, name in enumerate(layouts.PRESETS, 1):
            self.run_keys(app, "ALT_%d" % n)
        self.assertEqual(commands_sent(fs), [("select-layout", {"window": 1, "name": n})
                                             for n in layouts.PRESETS])

    def test_next_layout_cycles_on_the_server(self):
        app, fs = make_client(self)
        self.run_keys(app, " ")
        self.assertEqual(commands_sent(fs), [("select-layout", {"window": 1, "cycle": True})])

    def test_not_available_with_one_pane(self):
        from tests.fake_server import one_pane
        app, fs = make_client(self, obj=layout_obj(80, 24, [1], one_pane(80, 24)))
        self.run_keys(app, "ALT_1")
        self.assertEqual(commands_sent(fs), [])
        self.assertTrue(any("not available" in t for t in self.toasts(app)))

    def test_reply_is_flashed(self):
        app, fs = make_client(self)
        self.run_keys(app, "ALT_5")
        req, _n, _a = last_req(fs)
        fs.reply(req, True, {"window": 1, "name": "tiled", "panes": 3})
        pump(app)
        self.assertEqual(app._flash, "layout: tiled")


class LayoutFiles(Base):
    def test_new_window_from_a_layout_file(self):
        app, fs = make_client(self)
        self.put("alpha", GOOD)
        self.put("beta", dict(GOOD, name="beta"))
        app.transport.feed(["DOWN", "ENTER"])               # the second one
        self.run_keys(app, "L")
        (name, args), = commands_sent(fs)
        self.assertEqual(name, "apply-layout")
        self.assertEqual(args["layout"], dict(GOOD, name="beta"))
        self.assertEqual(args["cwd"], "/home/test")
        self.assertIsInstance(args["env"], list)

    def test_no_files(self):
        app, fs = make_client(self)
        self.run_keys(app, "L")
        self.assertTrue(any("no layout files" in t for t in self.toasts(app)))
        self.assertEqual(commands_sent(fs), [])

    def test_invalid_file_is_a_toast_and_sends_nothing(self):
        app, fs = make_client(self)
        self.put("broken", {"version": 1, "windows": [{"layout": {"split": "q"}}]})
        app.transport.feed("ENTER")
        self.run_keys(app, "L")
        self.assertEqual(commands_sent(fs), [])
        self.assertTrue(any("windows[0].layout.split" in t for t in self.toasts(app)))

    @unittest.skipUnless(os.name == "posix", "file modes")
    def test_loose_file_is_refused(self):
        app, fs = make_client(self)
        self.put("loose", GOOD, 0o666)
        app.transport.feed("ENTER")
        self.run_keys(app, "L")
        self.assertEqual(commands_sent(fs), [])
        self.assertTrue(any("writable by others" in t for t in self.toasts(app)))

    def test_save_layout_writes_what_the_server_dumps(self):
        app, fs = make_client(self)
        app.transport.feed(list("mine") + ["ENTER"])
        self.run_keys(app, "S")
        req, name, args = last_req(fs)
        self.assertEqual((name, args), ("dump-layout", {"window": 1}))
        fs.reply(req, True, {"layout": GOOD})
        pump(app)
        path = os.path.join(layouts.layouts_dir(), "mine.json")
        with open(path) as f:
            self.assertEqual(json.load(f), GOOD)
        if os.name == "posix":
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        self.assertTrue(any("layout saved" in t for t in self.toasts(app)))

    def test_save_layout_asks_before_replacing(self):
        app, fs = make_client(self)
        path = self.put("mine", GOOD)
        app.transport.feed(list("mine") + ["ENTER", "ESCAPE"])    # the name, then "no"
        self.run_keys(app, "S")
        self.assertEqual(commands_sent(fs), [])
        app.transport.feed(list("mine") + ["ENTER", "y"])
        self.run_keys(app, "S")
        req, name, _args = last_req(fs)
        self.assertEqual(name, "dump-layout")
        fs.reply(req, True, {"layout": dict(GOOD, name="new")})
        pump(app)
        with open(path) as f:
            self.assertEqual(json.load(f)["name"], "new")

    def test_save_layout_bad_dump_is_a_toast(self):
        app, fs = make_client(self)
        app.transport.feed(list("x") + ["ENTER"])
        self.run_keys(app, "S")
        req, _n, _a = last_req(fs)
        fs.reply(req, True, {"layout": {"version": 1, "windows": []}})
        pump(app)
        self.assertFalse(os.path.exists(os.path.join(layouts.layouts_dir(), "x.json")))
        self.assertTrue(any("windows" in t for t in self.toasts(app)))


class Resurrection(Base):
    def test_registry_entry(self):
        reg = C.Registry(C.default_commands())
        self.assertEqual((reg.get("set-pane-command").menu, reg.binding("set-pane-command")[0]),
                         ("Pane", "C"))

    def test_set_pane_command_sends_the_words(self):
        app, fs = make_client(self)
        app.transport.feed(list("make -j4 'all tests'") + ["ENTER"])
        self.run_keys(app, "C")
        (name, args), = commands_sent(fs)
        self.assertEqual((name, args), ("set-pane-command",
                                        {"pane": 1, "command": ["make", "-j4", "all tests"]}))

    def test_empty_means_a_shell(self):
        app, fs = make_client(self)
        app.transport.feed(["ENTER"])
        self.run_keys(app, "C")
        (name, args), = commands_sent(fs)
        self.assertEqual(args, {"pane": 1, "command": None})

    def test_bad_quoting_is_a_toast_and_sends_nothing(self):
        app, fs = make_client(self)
        app.transport.feed(list("echo 'oops") + ["ENTER"])
        self.run_keys(app, "C")
        self.assertEqual(commands_sent(fs), [])
        self.assertTrue(any("not a command" in t for t in self.toasts(app)))

    def test_escape_cancels(self):
        app, fs = make_client(self)
        app.transport.feed(["ESCAPE"])
        self.run_keys(app, "C")
        self.assertEqual(commands_sent(fs), [])

    def test_read_only_client_has_no_such_command(self):
        app, fs = make_client(self, readonly=True)
        self.run_keys(app, "C")
        self.assertEqual(commands_sent(fs), [])
        self.assertTrue(any("not available" in t for t in self.toasts(app)))


class SyncUi(Base):
    def synced_app(self, panes=(1, 2)):
        tree, _r = three_panes(80, 24)
        obj = layout_obj(80, 24, [1, 2, 3], tree, flags=dict((p, P.PF_SYNC) for p in panes))
        return make_client(self, obj=obj)

    def test_registry_entries(self):
        reg = C.Registry(C.default_commands())
        self.assertEqual((reg.get("sync-panes").menu, reg.binding("sync-panes")[0]), ("Pane", "y"))
        self.assertEqual((reg.get("sync-pane").menu, reg.binding("sync-pane")[0]), ("Pane", "a"))

    def test_commands_send_the_window_and_the_pane(self):
        app, fs = make_client(self)
        self.run_keys(app, "y")
        self.run_keys(app, "a")
        self.assertEqual(commands_sent(fs), [("sync-panes", {"window": 1}),
                                             ("sync-pane", {"pane": 1})])

    def test_reply_is_flashed(self):
        app, fs = make_client(self)
        self.run_keys(app, "y")
        req, _n, _a = last_req(fs)
        fs.reply(req, True, {"window": 1, "panes": [1, 2, 3]})
        pump(app)
        self.assertEqual(app._flash, "synchronized input ON for 3 panes")
        self.run_keys(app, "y")
        req, _n, _a = last_req(fs)
        fs.reply(req, True, {"window": 1, "panes": []})
        pump(app)
        self.assertEqual(app._flash, "synchronized input off")

    def test_status_line_and_borders_mark_it(self):
        app, fs = self.synced_app()
        left, wins, right = app.status.text_parts()
        self.assertIn("SYNC", right)
        runs = app.layout.border_runs(app.active_pane)
        self.assertTrue(any(hi == 2 for _x, _y, _t, hi in runs))
        self.assertEqual(app.layout.synced(), [1, 2])
        compose(app)                    # draws without error

    def test_not_marked_when_off(self):
        app, fs = make_client(self)
        self.assertNotIn("SYNC", app.status.text_parts()[2])
        runs = app.layout.border_runs(app.active_pane)
        self.assertFalse(any(hi == 2 for _x, _y, _t, hi in runs))

    def test_all_three_panes_synced_gives_every_border_the_marker(self):
        app, fs = self.synced_app((1, 2, 3))
        cells = app.layout.border_cells(app.active_pane)
        self.assertTrue(cells)
        self.assertTrue(all(v[1] == 2 for v in cells.values()))

    def test_read_only_client_cannot_use_it(self):
        app, fs = make_client(self, readonly=True)
        self.run_keys(app, "y")
        self.assertEqual(commands_sent(fs), [])

    def test_one_pane_cannot(self):
        from tests.fake_server import one_pane
        app, fs = make_client(self, obj=layout_obj(80, 24, [1], one_pane(80, 24)))
        self.run_keys(app, "y")
        self.assertEqual(commands_sent(fs), [])


class MarksUi(Base):
    def cmd_obj(self, status=0, secs=3.2, panes=(1,)):
        tree, _r = three_panes(80, 24)
        obj = layout_obj(80, 24, [1, 2, 3], tree)
        for p in obj["panes"]:
            if p["id"] in panes:
                p["cmd"] = {"status": status, "secs": secs}
        return obj

    def test_registry_entries(self):
        reg = C.Registry(C.default_commands())
        for cid, key in (("prompt-previous", "ALT_UP"), ("prompt-next", "ALT_DOWN"),
                         ("select-output", "ALT_o")):
            self.assertEqual((reg.get(cid).menu, reg.binding(cid)[0]), ("View", key))

    def test_badge_text(self):
        from conmux.client_layout import badge_text
        self.assertEqual(badge_text(0, 3.24), "\u2713 3.2s")
        self.assertEqual(badge_text(0, 0.0), "\u2713 0.0s")
        self.assertEqual(badge_text(2, 41.2), "\u2717 2 41s")
        self.assertEqual(badge_text(127, 125), "\u2717 127 2m05s")
        self.assertEqual(badge_text(0, 3780), "\u2713 1h03m")
        self.assertEqual(badge_text(None, 1.0), "\u00b7 1.0s")
        self.assertEqual(badge_text(0, None), "\u2713")

    def test_badge_sits_on_the_border_row_and_in_the_status_line(self):
        app, fs = make_client(self, obj=self.cmd_obj(2, 41.0, panes=(1, 3)))
        lay = app.layout
        spots = dict((p, (x, y, n)) for p, x, y, n in lay.badge_spots(app.active_pane))
        # pane 1 (left, full height) has no border row above or below: no spot;
        # pane 3 (bottom right) has the border row above it
        self.assertNotIn(1, spots)
        x, y, n = spots[3]
        r3 = lay.rects[3]
        self.assertEqual(y, r3[1] - 1)
        self.assertEqual(x + n, r3[0] + r3[2] - 1)
        # the active pane (1) is in the status line
        self.assertIn("[\u2717 2 41s]", app.status.text_parts()[2])
        scr = compose(app)
        self.assertIn("\u2717 2 41s", row_text(scr, y))

    def test_pane_on_the_top_row_uses_the_row_below_when_it_is_free(self):
        app, fs = make_client(self, obj=self.cmd_obj(0, 1.5, panes=(2,)))
        spots = dict((p, (x, y, n)) for p, x, y, n in app.layout.badge_spots(app.active_pane))
        r2 = app.layout.rects[2]
        self.assertEqual(spots[2][1], r2[1] + r2[3])        # the border between 2 and 3

    def test_two_panes_never_share_a_border_row_span(self):
        # 2 and 3 meet at one border row: 3's badge (above it) wins, 2 shows none
        app, fs = make_client(self, obj=self.cmd_obj(0, 1.5, panes=(2, 3)))
        spots = dict((p, (x, y, n)) for p, x, y, n in app.layout.badge_spots(app.active_pane))
        self.assertIn(3, spots)
        self.assertNotIn(2, spots)

    def test_no_badge_without_marks(self):
        app, fs = make_client(self)
        self.assertEqual(app.layout.badge_spots(app.active_pane), [])
        self.assertNotIn("[", app.status.text_parts()[2].replace('["', ""))

    def enter_copy(self, app):
        self.run_keys(app, "[")
        self.assertTrue(app.active_view.copy_mode)

    def test_prompt_keys_ask_the_server_and_move_the_cursor(self):
        app, fs = make_client(self)
        self.enter_copy(app)
        fs.take()
        cur = app.active_view.copy_cursor
        app._dispatch("[")
        req, name, args = last_req(fs)
        self.assertEqual((name, args), ("prompt-mark", {"pane": 1, "line": cur[0], "dir": "prev"}))
        fs.reply(req, True, {"pane": 1, "line": 3})
        pump(app)
        self.assertEqual(app.active_view.copy_cursor[0], 3)
        app._dispatch("]")
        req, name, args = last_req(fs)
        self.assertEqual((name, args["dir"], args["line"]), ("prompt-mark", "next", 3))
        fs.reply(req, True, {"pane": 1, "line": 9})
        pump(app)
        self.assertEqual(app.active_view.copy_cursor[0], 9)
        app._dispatch("ALT_UP")
        req, name, args = last_req(fs)
        self.assertEqual(args["dir"], "prev")
        fs.reply(req, True, {"pane": 1, "line": None})
        pump(app)
        self.assertEqual(app.active_view.copy_cursor[0], 9)         # stays
        self.assertIn("no earlier prompt", app._flash)

    def test_o_selects_the_output_and_y_copies_those_lines(self):
        app, fs = make_client(self)
        self.enter_copy(app)
        fs.take()
        app._dispatch("o")
        req, name, args = last_req(fs)
        self.assertEqual(name, "command-output")
        fs.reply(req, True, {"pane": 1, "line0": 4, "line1": 7, "status": 0, "running": False,
                             "prompt": 3})
        pump(app)
        v = app.active_view
        self.assertEqual(v.selection, ((4, 0), (7, v.w - 1)))
        self.assertIn("output selected: 4 lines", app._flash)
        app._dispatch("y")
        sent = commands_sent(fs)
        self.assertEqual(sent[-1][0], "copy-range")
        self.assertEqual((sent[-1][1]["line0"], sent[-1][1]["line1"], sent[-1][1]["lines"]),
                         (4, 7, True))

    def test_o_without_marks_is_the_servers_error_as_a_toast(self):
        app, fs = make_client(self)
        self.enter_copy(app)
        fs.take()
        app._dispatch("o")
        req, _n, _a = last_req(fs)
        fs.reply(req, False, {"error": "failed", "message": "no marks in this pane"})
        pump(app)
        self.assertTrue(any("no marks in this pane" in t for t in self.toasts(app)))
        self.assertIsNone(app.active_view.selection)

    def test_commands_outside_copy_mode_enter_it(self):
        app, fs = make_client(self)
        self.run_keys(app, "ALT_UP")
        self.assertTrue(app.active_view.copy_mode)
        self.assertEqual(commands_sent(fs)[-1][0], "prompt-mark")
        app.active_view.exit_copy_mode()
        fs.take()
        self.run_keys(app, "ALT_o")
        self.assertTrue(app.active_view.copy_mode)
        self.assertEqual(commands_sent(fs)[-1][0], "command-output")

    def test_read_only_client_may_use_them(self):
        app, fs = make_client(self, readonly=True)
        self.run_keys(app, "ALT_UP")
        self.assertEqual(commands_sent(fs)[-1][0], "prompt-mark")

class MonitorUi(Base):
    def test_registry_entries(self):
        reg = C.Registry(C.default_commands())
        for cid, key in (("monitor-activity", "ALT_a"), ("monitor-silence", "ALT_s"),
                         ("notify-finish", "ALT_n"), ("add-trigger", "ALT_t")):
            self.assertEqual((reg.get(cid).menu, reg.binding(cid)[0]), ("View", key))

    def test_activity_toggle(self):
        app, fs = make_client(self)
        self.run_keys(app, "ALT_a")
        req, name, args = last_req(fs)
        self.assertEqual((name, args), ("set-monitor", {"pane": 1, "activity": "toggle"}))
        fs.reply(req, True, {"pane": 1, "activity": True, "silence": None, "finish": None})
        pump(app)
        self.assertEqual(app._flash, "activity monitor on for pane 1")

    def test_silence_asks_for_seconds(self):
        app, fs = make_client(self)
        app.transport.feed(list("30") + ["ENTER"])
        self.run_keys(app, "ALT_s")
        req, name, args = last_req(fs)
        self.assertEqual((name, args), ("set-monitor", {"pane": 1, "silence": 30.0}))
        fs.reply(req, True, {"pane": 1, "activity": False, "silence": 30.0, "finish": None})
        pump(app)
        self.assertEqual(app._flash, "silence monitor 30s for pane 1")
        app.transport.feed(["ENTER"])                         # empty: off
        self.run_keys(app, "ALT_s")
        self.assertEqual(last_req(fs)[2], {"pane": 1, "silence": None})

    def test_silence_rejects_nonsense_before_sending(self):
        app, fs = make_client(self)
        for text in ("soon", "0", "100000"):
            app.transport.feed(list(text) + ["ENTER"])
            self.run_keys(app, "ALT_s")
        self.assertEqual(commands_sent(fs), [])
        self.assertEqual(sum("seconds from 0.5" in t for t in self.toasts(app)), 3)

    def test_notify_finish_says_which_way_it_will_know(self):
        app, fs = make_client(self)
        self.run_keys(app, "ALT_n")
        req, name, args = last_req(fs)
        self.assertEqual((name, args), ("set-monitor", {"pane": 1, "finish": "toggle"}))
        fs.reply(req, True, {"pane": 1, "activity": False, "silence": None, "finish": "mark"})
        pump(app)
        self.assertIn("told when the command finishes", app._flash)
        self.run_keys(app, "ALT_n")
        req, _n, _a = last_req(fs)
        fs.reply(req, True, {"pane": 1, "activity": False, "silence": None, "finish": "quiet"})
        pump(app)
        self.assertIn("no prompt marks", app._flash)

    def test_add_trigger_asks_for_the_expression_then_the_action(self):
        app, fs = make_client(self)
        app.transport.feed(list("ERROR|FATAL") + ["ENTER", "DOWN", "ENTER"])
        self.run_keys(app, "ALT_t")
        req, name, args = last_req(fs)
        self.assertEqual(name, "trigger-add")
        self.assertEqual(args["match"], "ERROR|FATAL")
        self.assertEqual([a for a in args["actions"]], [{"toast": "trigger {line}"}, {"bell": True}])
        fs.reply(req, True, {"name": "t1"})
        pump(app)
        self.assertIn("trigger t1 added", app._flash)

    def test_cancelling_sends_nothing(self):
        app, fs = make_client(self)
        app.transport.feed(["ESCAPE"])
        self.run_keys(app, "ALT_t")
        app.transport.feed(list("x") + ["ENTER", "ESCAPE"])
        self.run_keys(app, "ALT_t")
        self.assertEqual(commands_sent(fs), [])

    def test_windows_with_activity_or_silence_are_flagged_in_the_status_line(self):
        from tests.test_client_commands import two_windows
        obj = two_windows()
        for p in obj["panes"]:
            if p["id"] == 4:
                p["flags"] = P.PF_ACTIVITY | P.PF_SILENCE
        app, fs = make_client(self, obj=obj)
        left, wins, right = app.status.text_parts()
        texts = [t for _wid, t, _a in wins]
        self.assertTrue(any(t.endswith("#~") for t in texts), texts)

    def test_read_only_client_cannot_set_monitors(self):
        app, fs = make_client(self, readonly=True)
        self.run_keys(app, "ALT_a")
        self.assertEqual(commands_sent(fs), [])


if __name__ == "__main__":
    unittest.main()
