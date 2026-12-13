"""X3.2: the command registry and its four surfaces: prefix keys, the menu
bar, the command palette, the pane context menu; what each command sends;
rebinding (saved to the config, seen by every surface)."""
import unittest
from unittest import mock

from tests.fake_server import (compose, layout_obj, make_client, one_pane, pump,  # noqa: F401
                               row_text, three_panes)

from console_ui import config  # noqa: E402

from conmux import client_commands as C  # noqa: E402
from conmux import proto as P  # noqa: E402

PREFIX = "CTRL_B"
#: Commands the brief names (X2.3 list and the placeholders).
REQUIRED = ["new-window", "split-horizontal", "split-vertical", "kill-pane", "kill-window",
            "select-pane-left", "select-pane-right", "select-pane-up", "select-pane-down",
            "next-window", "previous-window", "select-window-0", "select-window-9",
            "zoom-pane", "rename-window", "rename-session", "resize-pane-left",
            "resize-pane-down", "detach", "kill-session", "kill-server", "copy-mode",
            "page-up", "help", "command-palette", "record-start", "record-stop", "rewind",
            "save-replay", "overview", "stats", "send-prefix", "menu", "bind-key",
            "record-mark", "flight-recorder", "open-recording"]
PLACEHOLDERS = []             # every command has a handler now (the overview was the last)


def two_windows():
    tree, _ = three_panes(80, 24)
    return layout_obj(80, 24, [1, 2, 3], tree,
                      windows=[{"id": 2, "index": 1, "name": "vim", "active_pane": 4,
                                "zoomed": 0, "tree": one_pane(80, 24, 4), "_panes": [4]}])


def commands_sent(fs):
    return [(d[1], d[2]) for n, d in fs.take() if n == "COMMAND"]


def recorders(app):
    """Replace every handler by a recorder and enable everything."""
    calls = []
    for c in app.registry:
        c.handler = (lambda a, _id=c.id: calls.append(_id))
        c.enabled = (lambda a: True)
    return calls


class RegistryShape(unittest.TestCase):
    def setUp(self):
        self.reg = C.Registry(C.default_commands())

    def test_required_commands_present(self):
        ids = [c.id for c in self.reg]
        self.assertEqual(len(ids), len(set(ids)))
        for cid in REQUIRED:
            self.assertIn(cid, ids)

    def test_every_command_has_a_unique_key_and_a_menu(self):
        seen = {}
        menus = [m.replace("&", "") for m in C.MENUS]
        for c in self.reg:
            key, _g = self.reg.binding(c.id)
            self.assertTrue(key, c.id)
            if c.id != "send-prefix":
                self.assertNotIn(key, seen, "%s and %s share %s" % (c.id, seen.get(key), key))
                seen[key] = c.id
            self.assertIn(c.menu, menus, c.id)
        self.assertEqual(self.reg.binding("command-palette"), (":", "F1"))

    def test_placeholders_are_disabled_with_a_label(self):
        app = object()
        for cid in PLACEHOLDERS:
            c = self.reg.get(cid)
            self.assertFalse(c.enabled(app))
            self.assertTrue(c.plain_label)

    def test_hint_text(self):
        self.assertEqual(self.reg.hint("split-horizontal"), "Ctrl+B %")
        self.assertEqual(self.reg.hint("command-palette"), "Ctrl+B :, F1")
        self.assertEqual(self.reg.hint("send-prefix"), "Ctrl+B Ctrl+B")
        self.assertEqual(self.reg.hint("resize-pane-up"), "Ctrl+B Ctrl+Up")

    def test_bind_moves_the_key(self):
        self.reg.bind("kill-pane", "%")
        self.assertEqual(self.reg.prefix_table()["%"], "kill-pane")
        self.assertIsNone(self.reg.binding("split-horizontal")[0])
        cfg = self.reg.to_config({"palette": []})
        self.assertEqual(cfg["keys"], {"kill-pane": "%", "split-horizontal": None})
        self.assertEqual(cfg["palette"], [])
        again = C.Registry(C.default_commands(), cfg)
        self.assertEqual(again.prefix_table()["%"], "kill-pane")


class Keys(unittest.TestCase):
    def test_every_registry_command_reachable_by_key(self):
        app, fs = make_client(self)
        calls = recorders(app)
        for c in app.registry:
            key, _g = app.registry.binding(c.id)
            app._dispatch(PREFIX)
            app._dispatch(key)
            self.assertEqual(calls[-1:], [c.id], c.id)
            app._repeat_until = 0.0
        self.assertEqual(len(calls), len(app.registry))
        self.assertEqual([d for n, d in fs.take() if n == "INPUT"], [])

    def test_prefix_twice_sends_a_literal_prefix(self):
        app, fs = make_client(self)
        app._dispatch(PREFIX)
        self.assertTrue(app.prefix_pending)
        self.assertIn("^Ctrl+B", row_text(compose(app), 24))
        app._dispatch(PREFIX)
        self.assertFalse(app.prefix_pending)
        self.assertEqual(fs.take(), [("INPUT", (1, 1, "CTRL_B"))])

    def test_unbound_key_after_prefix_and_escape(self):
        app, fs = make_client(self)
        app._dispatch(PREFIX)
        app._dispatch("F7")
        self.assertIn("no binding", app._flash)
        self.assertIn("no binding", row_text(compose(app), 24))
        app._dispatch(PREFIX)
        app._dispatch("ESCAPE")
        app._dispatch("a")
        self.assertEqual(fs.take(), [("INPUT", (1, 1, "a"))])
        self.assertEqual(app._flash, "")

    def test_global_f1_opens_the_palette(self):
        app, fs = make_client(self)
        app.transport.feed("ESCAPE")
        seen = []
        orig = app.command_palette
        app.command_palette = lambda cmds, title=None: (seen.append(len(cmds)), orig(cmds, title))
        app._dispatch("F1")
        self.assertEqual(seen, [len(app.registry)])
        self.assertEqual(fs.take(), [])

    def test_repeatable_commands_need_one_prefix(self):
        app, fs = make_client(self)
        app._dispatch(PREFIX)
        app._dispatch("CTRL_RIGHT")
        app._dispatch("CTRL_RIGHT")
        app._dispatch("x")                         # not repeatable: to the pane
        sent = fs.take()
        self.assertEqual([d[1] for n, d in sent if n == "COMMAND"],
                         ["resize-pane", "resize-pane"])
        self.assertEqual([d[2] for n, d in sent if n == "INPUT"], ["x"])

    def test_configured_prefix(self):
        app, fs = make_client(self, cfg={"prefix": "CTRL_A", "keys": {"zoom-pane": "Z"}})
        app._dispatch("CTRL_B")                    # an ordinary key now
        app._dispatch("CTRL_A")
        app._dispatch("Z")
        sent = fs.take()
        self.assertEqual(sent[0], ("INPUT", (1, 1, "CTRL_B")))
        self.assertEqual(sent[1][1][1:], ("zoom-pane", {"pane": 1}))


class WhatCommandsSend(unittest.TestCase):
    def setUp(self):
        # spawn commands need an absolute POSIX cwd (Windows runs too)
        p = mock.patch.object(P.os, "getcwd", lambda: "/home/test")
        p.start()
        self.addCleanup(p.stop)

    def _run(self, app, *keys):
        app._dispatch(PREFIX)
        for k in keys:
            app._dispatch(k)

    def test_spawning_commands(self):
        app, fs = make_client(self)
        self._run(app, "%")
        self._run(app, '"')
        self._run(app, "c")
        sent = commands_sent(fs)
        self.assertEqual([s[0] for s in sent], ["split", "split", "new-window"])
        self.assertEqual(sent[0][1]["dir"], "h")
        self.assertEqual(sent[1][1]["dir"], "v")
        self.assertEqual(sent[0][1]["pane"], 1)
        for _name, args in sent:
            self.assertEqual(args["cwd"], "/home/test")
            self.assertIsInstance(args["env"], list)

    def test_pane_and_window_commands(self):
        app, fs = make_client(self, obj=two_windows())
        self._run(app, "RIGHT")                   # pane 1 -> 2 (top right)
        self.assertEqual(app.active_pane, 2)
        app._repeat_until = 0
        self._run(app, "DOWN")
        app._repeat_until = 0
        self._run(app, "o")                        # next pane: 3 -> 1
        self._run(app, "z")
        self._run(app, "x")
        self._run(app, "&")
        self._run(app, "n")
        self._run(app, "1")
        self._run(app, "CTRL_LEFT")
        sent = commands_sent(fs)
        self.assertEqual(sent, [
            ("select-pane", {"pane": 2}), ("select-pane", {"pane": 3}),
            ("select-pane", {"pane": 1}), ("zoom-pane", {"pane": 1}),
            ("kill-pane", {"pane": 1}), ("kill-window", {"window": 1}),
            ("select-window", {"delta": 1}), ("select-window", {"index": 1}),
            ("resize-pane", {"pane": 1, "move": "left", "amount": 1})])

    def test_rename_through_input_box(self):
        app, fs = make_client(self)
        app.transport.feed(["BACKSPACE"] * 4 + list("work") + ["ENTER"])
        self._run(app, ",")
        app.transport.feed(["BACKSPACE"] * 4 + list("proj") + ["ENTER"])
        self._run(app, "$")
        self.assertEqual(commands_sent(fs), [
            ("rename-window", {"window": 1, "name": "work"}),
            ("rename-session", {"target": 1, "name": "proj"})])

    def test_kill_session_and_server_ask_first(self):
        app, fs = make_client(self)
        app.transport.feed("ESCAPE")
        self._run(app, "K")
        self.assertEqual(commands_sent(fs), [])
        app.transport.feed("y")
        self._run(app, "K")
        app.transport.feed("y")
        self._run(app, "X")
        self.assertEqual(commands_sent(fs), [("kill-session", {"target": 1}),
                                             ("kill-server", {})])

    def test_detach(self):
        app, fs = make_client(self)
        self._run(app, "d")
        self.assertEqual(fs.take(), [("DETACH", None)])
        self.assertEqual((app.exit_message, app.exit_status),
                         ("[detached (from session main)]", 0))

    def test_error_reply_becomes_a_toast(self):
        app, fs = make_client(self)
        self._run(app, "z")
        req = [d for n, d in fs.take() if n == "COMMAND"][0][0]
        self.assertGreater(req, 0)
        fs.reply(req, False, {"error": "unknown-command", "message": "no zoom here"})
        pump(app)
        self.assertIn("zoom-pane: no zoom here", [t[0] for t in app._toasts])

    def test_overview_asks_the_server_and_says_when_it_is_done(self):
        app, fs = make_client(self)
        app.transport.feed(["ESCAPE"])             # (it was a placeholder until X7.11)
        self._run(app, "W")
        sent = [(d[1], sorted(d[2])) for n, d in fs.take() if n == "COMMAND"]
        self.assertEqual(sent, [("overview-open", ["h", "w"]), ("overview-close", [])])

    def test_copy_mode_and_page_up(self):
        app, fs = make_client(self)
        self._run(app, "[")
        v = app.active_view
        self.assertTrue(v.copy_mode)
        app._dispatch("q")                         # copy mode keeps the keys
        self.assertFalse(v.copy_mode)
        self._run(app, "PGUP")
        self.assertTrue(v.copy_mode)
        self.assertEqual([n for n, d in fs.take() if n == "INPUT"], [])


class Surfaces(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(P.os, "getcwd", lambda: "/home/test")
        p.start()
        self.addCleanup(p.stop)

    def test_every_command_in_the_menu_bar(self):
        app, fs = make_client(self)
        calls = recorders(app)
        bar = app.build_menubar()
        self.assertEqual([m for m, _ in bar], list(C.MENUS))
        items = {it["command"]: it for _m, its in bar for it in its}
        self.assertEqual(set(items), {c.id for c in app.registry})
        for c in app.registry:
            self.assertEqual(items[c.id]["hint"], app.registry.hint(c.id))
            items[c.id]["action"](app)
        self.assertEqual(calls, [c.id for c in app.registry])

    def test_menu_bar_opens_on_demand_and_runs(self):
        app, fs = make_client(self)
        app.transport.feed("RIGHT", "RIGHT", "ENTER")   # Pane menu, first item
        app._dispatch(PREFIX)
        app._dispatch("m")
        self.assertEqual(commands_sent(fs)[0][0], "split")
        self.assertIsNone(app._bar_open)
        bar = dict(app.menubar)
        rec = {it["command"]: it["disabled"] for it in bar["&Record"]}
        self.assertTrue(rec["record-stop"])        # nothing is recorded
        self.assertFalse(rec["record-start"])

    def test_every_command_in_the_palette(self):
        app, fs = make_client(self)
        calls = recorders(app)
        entries = app.registry.palette(app, app.run_command)
        self.assertEqual(len(entries), len(app.registry))
        for (label, cb, keys), c in zip(entries, app.registry):
            self.assertIn(c.plain_label, label)
            self.assertEqual(keys, app.registry.hint(c.id))
            cb(app)
        self.assertEqual(calls, [c.id for c in app.registry])

    def test_palette_typed_and_run(self):
        app, fs = make_client(self)
        app.transport.feed(list("top/bottom") + ["ENTER"])
        app._dispatch(PREFIX)
        app._dispatch(":")
        sent = commands_sent(fs)
        self.assertEqual(sent[0][0], "split")
        self.assertEqual(sent[0][1]["dir"], "v")

    def test_context_menu_on_right_click(self):
        app, fs = make_client(self)
        compose(app)
        x, y = three_panes(80, 24)[1][3][:2]
        app.transport.feed("ENTER")                  # first item: new window
        app._dispatch(("MOUSE_DOWN", x + 2, y + 2, 2))
        sent = commands_sent(fs)
        self.assertEqual(sent[0], ("select-pane", {"pane": 3}))
        self.assertEqual(sent[1][0], "new-window")
        items = app.registry.context_items(app, app.run_command)
        self.assertEqual([it["command"] for it in items],
                         [c.id for c in app.registry if c.context and c.enabled(app)])
        self.assertNotIn("copy-selection", [it["command"] for it in items])   # nothing selected

    def test_context_menu_puts_copy_selection_first_while_text_is_selected(self):
        app, fs = make_client(self)
        compose(app)
        v = app.active_view
        v.enter_copy_mode()
        line = v.first_line()
        v.selection = ((line, 0), (line, 3))
        items = app.pane_context_menu(app.active_pane)
        self.assertEqual(items[0]["command"], "copy-selection")
        fs.take()
        items[0]["action"](app)
        sent = commands_sent(fs)
        self.assertEqual(sent[-1][0], "copy-range")
        self.assertFalse(v.copy_mode)

    def test_context_menu_not_when_the_pane_takes_the_mouse(self):
        tree, rects = three_panes(80, 24)
        obj = layout_obj(80, 24, [1, 2, 3], tree, flags={1: P.PF_MOUSE})
        app, fs = make_client(self, obj=obj)
        compose(app)
        app._dispatch(("MOUSE_DOWN", 3, 4, 2))
        self.assertEqual(fs.take(), [("INPUT", (1, 1, ("MOUSE_DOWN", 3, 4, 2)))])

    def test_help_lists_every_binding(self):
        app, fs = make_client(self)
        lines = app.registry.help_lines()
        text = "\n".join(lines)
        for c in app.registry:
            self.assertIn(c.plain_label, text)
        shown = []
        app.help_popup = lambda lines, title=None: shown.append(lines)
        app._dispatch(PREFIX)
        app._dispatch("?")
        self.assertEqual(shown, [lines])


class Rebinding(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(P.os, "getcwd", lambda: "/home/test")
        p.start()
        self.addCleanup(p.stop)

    def test_rebind_updates_every_surface_and_the_config(self):
        app, fs = make_client(self)
        app.rebind("split-horizontal", "|")
        self.assertEqual(config.load(app="conmux")["keys"], {"split-horizontal": "|"})
        # keys
        app._dispatch(PREFIX)
        app._dispatch("%")
        app._dispatch(PREFIX)
        app._dispatch("|")
        self.assertEqual([s[0] for s in commands_sent(fs)], ["split"])
        # menu, palette, context menu, help
        items = {it["command"]: it for _m, its in app.build_menubar() for it in its}
        self.assertEqual(items["split-horizontal"]["hint"], "Ctrl+B |")
        pal = {e[0]: e[2] for e in app.registry.palette(app, app.run_command)}
        self.assertEqual(pal["Pane: Split left/right"], "Ctrl+B |")
        self.assertIn("Ctrl+B |", "\n".join(app.registry.help_lines()))
        # a new client reads it back
        app2, fs2 = make_client(self, cfg=config.load(app="conmux"))
        self.assertEqual(app2.registry.prefix_table()["|"], "split-horizontal")

    def test_bind_key_dialog(self):
        app, fs = make_client(self)
        idx = [c.id for c in app.registry].index("zoom-pane")
        app.transport.feed(["DOWN"] * idx + ["ENTER", "Q"])
        app._dispatch(PREFIX)
        app._dispatch("b")
        self.assertEqual(app.registry.binding("zoom-pane")[0], "Q")
        self.assertEqual(config.load(app="conmux")["keys"]["zoom-pane"], "Q")


if __name__ == "__main__":
    unittest.main()
