"""``conmux desk``: what the full-screen client offers, reachable from the desk's
menu bar with the mouse (Session, Edit, Pane, Tab), each item acting on the
active window's session only; the theme of each session through a desk
restart; copy in one window and paste into another (Linux only, real server,
real clients in the windows)."""
import base64
import os
import unittest

from tests.support import LINUX
from tests.test_desk import POLL, DeskBase, _label  # noqa: F401

from console_ui.themes import THEMES, ordered


def _osc52(tp):
    """The texts the desk put on the terminal's clipboard (OSC 52)."""
    out = []
    data = "".join(tp.out)
    for part in data.split("\x1b]52;")[1:]:
        body = part.split("\x07", 1)[0].split("\x1b\\", 1)[0]
        try:
            out.append(base64.b64decode(body.split(";", 1)[1]).decode("utf-8"))
        except (ValueError, IndexError):
            pass
    return out


@unittest.skipUnless(LINUX, "Linux only")
class ItemsBase(DeskBase):
    def windows_of(self, name):
        return [w for w in self.ctl("list-windows", {"all": True})["windows"]
                if w["session_name"] == name]

    def panes_of(self, name):
        return [p for p in self.ctl("list-panes", {"all": True})["panes"]
                if p["session_name"] == name]

    def theme_of(self, name):
        return self.sessions().get(name, {}).get("theme")

    def inside(self, dk, name):
        """A cell inside the window of ``name``, away from the title and the prompt."""
        x, y, w, h = dk.desk.rect(self.slot(dk, name).win)
        return x + w // 2, y + h - 3

    def bg_at(self, dk, x, y):
        scr = dk.app.screen
        return scr.bg[y * scr.cols + x]

    def raise_window(self, dk, name):
        dk.desk.lift(self.slot(dk, name).win)
        return lambda: dk.active_slot() is not None and dk.active_slot().name == name


class Tree(ItemsBase):
    size = (80, 24)

    def test_the_menu_bar_and_that_it_fits_80x24(self):
        self.session("alpha")
        dk, tp = self.make()
        seen = {}

        def script():
            yield self.ready(dk, {"alpha": 1})
            yield lambda: bool(dk.app._menu_x)
            app = dk.app
            seen["menus"] = [(_label(m), [_label(it["label"]) for it in items if not it.get("sep")])
                             for m, items in app.menus()]
            spans = list(app._menu_x)
            seen["fit"] = []
            from console_ui.screen import display_width
            for (m, items), (x0, _x1) in zip(app.menus(), spans):
                w = max(display_width(_label(it.get("label", "")))
                        + (display_width(it.get("hint", "")) + 3 if it.get("hint") else 0) + 4
                        for it in items if not it.get("sep"))
                seen["fit"].append((_label(m), x0 - 1 + w <= 80, len(items) + 2 <= 23))
        self.drive(dk, script())
        names = [m for m, _ in seen["menus"]]
        self.assertEqual(names, ["≡", "Session", "Edit", "Pane", "Tab", "Window", "Desk"])
        items = dict(seen["menus"])
        self.assertEqual(items["≡"], ["Help", "Theme…", "Language…", "FPS counter",
                                      "Uncapped frame rate", "About", "Quit"])
        for want in ("Theme...", "All commands...", "Rename session...", "Close window",
                     "Kill session..."):
            self.assertIn(want, items["Session"])
        for want in ("Select text (copy mode)", "Copy selection", "Paste",
                     "Paste an earlier copy...", "Find in all panes..."):
            self.assertIn(want, items["Edit"])
        for want in ("Split left/right", "Split top/bottom", "Shell in a window", "Next pane", "Zoom pane",
                     "Kill pane..."):
            self.assertIn(want, items["Pane"])
        for want in ("New tab", "Rename tab...", "Next tab", "Previous tab", "Choose tab...",
                     "Overview", "Kill tab..."):
            self.assertIn(want, items["Tab"])
        for want in ("Keys and mouse...", "Key bindings...", "Quit desk"):
            self.assertIn(want, items["Desk"])
        for m, width_ok, height_ok in seen["fit"]:
            self.assertTrue(width_ok and height_ok, m)
        self.assert_clients_gone()

    def test_client_items_are_off_without_a_window(self):
        dk, tp = self.make(sessions=False)
        seen = {}

        def script():
            yield lambda: bool(dk.app._menu_x)
            for m in ("Edit", "Pane", "Tab"):
                seen[m] = self.menu_labels(dk, m)
            seen["Session"] = dict(self.menu_labels(dk, "Session"))
        self.drive(dk, script())
        for m in ("Edit", "Pane", "Tab"):
            self.assertTrue(all(off for _l, off in seen[m]), (m, seen[m]))
        self.assertTrue(seen["Session"]["Theme..."])
        self.assertTrue(seen["Session"]["All commands..."])


class Panes(ItemsBase):
    def test_shell_window_belongs_to_the_active_session(self):
        self.session("alpha")
        self.session("beta")
        dk, tp = self.make()

        def script():
            yield self.ready(dk, {"alpha": 1, "beta": 1})
            yield self.raise_window(dk, "beta")
            yield from self.menu(dk, tp, "Pane", "Shell in a window")
            yield lambda: len(self.panes_of("beta")) == 2
            self.assertEqual(len(self.panes_of("alpha")), 1)
            tp.feed(*"echo floating-$((7*6))", "ENTER")
            yield lambda: "floating-42" in self.desk_text(dk)
            tp.feed(*"exit", "ENTER")
            yield lambda: len(self.panes_of("beta")) == 1

        self.drive(dk, script())
        self.assert_clients_gone()

    def test_split_zoom_and_kill_pane_act_on_the_active_session_only(self):
        self.session("alpha")
        self.session("beta")
        dk, tp = self.make()
        seen = {}

        def script():
            yield self.ready(dk, {"alpha": 1, "beta": 1})
            yield self.raise_window(dk, "beta")
            yield from self.menu(dk, tp, "Pane", "Split left/right")
            yield lambda: len(self.panes_of("beta")) == 2
            yield from self.menu(dk, tp, "Pane", "Split top/bottom")
            yield lambda: len(self.panes_of("beta")) == 3
            yield from self.menu(dk, tp, "Pane", "Zoom pane")
            yield lambda: bool(self.windows_of("beta")[0]["zoomed"])
            yield from self.menu(dk, tp, "Pane", "Zoom pane")
            yield lambda: not self.windows_of("beta")[0]["zoomed"]
            before = self.windows_of("beta")[0]["active_pane"]
            yield from self.menu(dk, tp, "Pane", "Next pane")
            yield lambda: self.windows_of("beta")[0]["active_pane"] != before
            # kill asks first: Cancel keeps it
            yield from self.menu(dk, tp, "Pane", "Kill pane...")
            yield from self.click_text(dk, tp, "Cancel", after="Kill pane")
            yield lambda: dk.app.overlay is None
            yield self.wait(0.5)
            seen["after_cancel"] = len(self.panes_of("beta"))
            yield from self.menu(dk, tp, "Pane", "Kill pane...")
            yield from self.click_text(dk, tp, " Kill ", after="Kill the active pane")
            yield lambda: len(self.panes_of("beta")) == 2
            seen["alpha"] = len(self.panes_of("alpha"))
        self.drive(dk, script())
        self.assertEqual(seen["after_cancel"], 3)
        self.assertEqual(seen["alpha"], 1)
        self.assert_clients_gone()

    def test_a_changed_prefix_and_rebound_key_change_nothing(self):
        from console_ui import config as _config
        _config.save({"prefix": "CTRL_A", "keys": {"split-horizontal": "|"}}, app="conmux")
        self.session("alpha")
        dk, tp = self.make()
        seen = {}

        def script():
            yield self.ready(dk, {"alpha": 1})
            items = dict((_label(it["label"]), it) for it in
                         dk.app.menus()[[_label(m) for m, _ in dk.app.menus()].index("Pane")][1]
                         if not it.get("sep"))
            seen["hint"] = items["Split left/right"].get("hint")
            yield from self.menu(dk, tp, "Pane", "Split left/right")
            yield lambda: len(self.panes_of("alpha")) == 2
        self.drive(dk, script())
        self.assertEqual(seen["hint"], "Ctrl+A |")
        self.assert_clients_gone()


class Tabs(ItemsBase):
    def test_new_next_and_kill_tab(self):
        self.session("alpha")
        self.session("beta")
        dk, tp = self.make()
        seen = {}

        def active(name):
            return [w["index"] for w in self.windows_of(name) if w["active"]]

        def script():
            yield self.ready(dk, {"alpha": 1, "beta": 1})
            yield self.raise_window(dk, "alpha")
            yield from self.menu(dk, tp, "Tab", "New tab")
            yield lambda: len(self.windows_of("alpha")) == 2
            yield lambda: active("alpha") == [1]
            yield from self.menu(dk, tp, "Tab", "Next tab")
            yield lambda: active("alpha") == [0]
            yield from self.menu(dk, tp, "Tab", "Previous tab")
            yield lambda: active("alpha") == [1]
            yield from self.menu(dk, tp, "Tab", "Kill tab...")
            yield from self.click_text(dk, tp, " Kill ", after="Kill the active tab")
            yield lambda: len(self.windows_of("alpha")) == 1
            seen["beta"] = len(self.windows_of("beta"))
        self.drive(dk, script())
        self.assertEqual(seen["beta"], 1)
        self.assert_clients_gone()


class Themes(ItemsBase):
    def pick_theme(self, dk, tp, name, title):
        """Session > Theme... in the active window, then a click on ``title``
        in the client's list (scrolled with the wheel until it shows)."""
        yield from self.menu(dk, tp, "Session", "Theme...")
        yield lambda: self.find(dk, "Theme (and the colours") is not None
        yield from self.click_text(dk, tp, title, after="Theme (and the colours")
        yield lambda: self.theme_of(name) is not None

    def test_each_session_keeps_its_theme_through_a_desk_restart(self):
        from console_ui import config as _config
        for n in ("alpha", "beta", "gamma"):
            self.session(n)
        keys = ordered()
        first, second = THEMES[keys[1]]["name"], THEMES[keys[2]]["name"]
        dk, tp = self.make()
        seen = {}

        def script():
            yield self.ready(dk, {"alpha": 1, "beta": 1, "gamma": 1})
            yield self.raise_window(dk, "alpha")
            yield from self.pick_theme(dk, tp, "alpha", first)
            yield self.raise_window(dk, "beta")
            yield from self.pick_theme(dk, tp, "beta", second)
            yield self.wait(1.0)
            seen["themes"] = dict((n, self.theme_of(n)) for n in ("alpha", "beta", "gamma"))
            seen["bg"] = dict((n, self.bg_at(dk, *self.inside(dk, n)))
                              for n in ("alpha", "beta", "gamma"))
        self.drive(dk, script())
        self.assertEqual(seen["themes"], {"alpha": keys[1], "beta": keys[2], "gamma": None})
        self.assertIsNone(_config.load(app="conmux").get("theme"))
        self.assertEqual(len(set(seen["bg"].values())), 3, seen["bg"])
        # a new desk: every window shows its own session's theme again
        dk2, tp2 = self.make()
        again = {}

        def script2():
            yield self.ready(dk2, {"alpha": 1, "beta": 1, "gamma": 1})
            yield self.wait(1.5)
            again["bg"] = dict((n, self.bg_at(dk2, *self.inside(dk2, n)))
                               for n in ("alpha", "beta", "gamma"))
        self.drive(dk2, script2())
        self.assertEqual(again["bg"], seen["bg"])
        self.assert_clients_gone()


class CopyPaste(ItemsBase):
    MARK = "HELLO-FROM-ALPHA"

    def test_copy_in_one_window_and_paste_into_another_with_the_mouse(self):
        pa = self.session("alpha", ("sh", "-c", "printf '%s\\n' " + self.MARK + "; exec cat"))
        pb = self.session("beta", ("cat",))
        dk, tp = self.make()
        seen = {}

        def script():
            yield self.ready(dk, {"alpha": 1, "beta": 1})
            yield self.raise_window(dk, "alpha")
            yield lambda: self.find(dk, self.MARK) is not None
            x, y = self.find(dk, self.MARK)
            n = len(self.MARK)
            tp.feed(("MOUSE_DOWN", x, y, 0), ("MOUSE_DRAG", x + n // 2, y, 0),
                    ("MOUSE_DRAG", x + n - 1, y, 0), ("MOUSE_UP", x + n - 1, y, 0))
            yield self.wait(0.5)
            self.click(tp, x + 2, y, 2)             # right click: the client's pane menu
            yield from self.click_text(dk, tp, "Copy selection")
            yield lambda: self.MARK in dk.clips
            seen["osc52"] = _osc52(tp)
            yield self.raise_window(dk, "beta")
            yield from self.menu(dk, tp, "Edit", "Paste")
            yield lambda: self.MARK in self.screen(pb)
            # an earlier copy: Edit > Paste an earlier copy... lists them
            dk.clips.insert(0, "second-copy")
            yield from self.menu(dk, tp, "Edit", "Paste an earlier copy...")
            yield from self.click_text(dk, tp, self.MARK, after="Paste an earlier copy")
            yield lambda: self.screen(pb).count(self.MARK) >= 2
            seen["alpha"] = self.screen(pa)
        self.drive(dk, script())
        self.assertIn(self.MARK, seen["osc52"])
        self.assertEqual(seen["alpha"].count(self.MARK), 1)
        self.assert_clients_gone()

    def test_title_bar_menu_pastes_and_selects(self):
        self.session("alpha", ("cat",))
        pb = self.session("beta", ("cat",))
        dk, tp = self.make()

        def script():
            yield self.ready(dk, {"alpha": 1, "beta": 1})
            dk.clips.insert(0, "from-the-title-bar")
            win = self.slot(dk, "beta").win
            x, y, w, h = dk.desk.rect(win)
            self.click(tp, x + 6, y, 2)
            yield from self.click_text(dk, tp, "Paste")
            yield lambda: "from-the-title-bar" in self.screen(pb)
            self.click(tp, x + 6, y, 2)
            yield from self.click_text(dk, tp, "Select text")
            # the client of beta shows its copy-mode mark on its last row
            yield lambda: "COPY" in self.desk_text(dk).split("\n")[y + h - 2]
        self.drive(dk, script())
        self.assert_clients_gone()


class Help(ItemsBase):
    def test_key_bindings_follow_the_config(self):
        from console_ui import config as _config
        _config.save({"prefix": "CTRL_A"}, app="conmux")
        self.session("alpha")
        dk, tp = self.make()
        seen = {}

        def script():
            yield self.ready(dk, {"alpha": 1})
            yield from self.menu(dk, tp, "Desk", "Key bindings...")
            yield lambda: self.find(dk, "Ctrl+A $") is not None
            seen["text"] = self.desk_text(dk)
            tp.feed("ESCAPE")
            yield lambda: dk.app.overlay is None
        self.drive(dk, script())
        self.assertIn("Rename session...", seen["text"])
        self.assertNotIn("Ctrl+B", seen["text"])
        self.assert_clients_gone()


class Link(unittest.TestCase):
    """The desk's line to its clients, without a desk."""

    def test_only_known_commands_of_the_shown_session_run(self):
        from conmux import desk_link

        class Lay(object):
            session_id = 7

        class App(object):
            overlay = None
            _bar_open = None
            layout = Lay()

            def __init__(self):
                self.ran, self.toasts = [], []

            def run_command(self, cid):
                self.ran.append(cid)
                return True

            def toast(self, text, *a, **k):
                self.toasts.append(text)

        app = App()
        desk_link.run_line(app, b"run split-horizontal 7")
        desk_link.run_line(app, b"run kill-server 7")          # not a desk item
        desk_link.run_line(app, b"run split-vertical 8")       # another session
        desk_link.run_line(app, b"garbage")
        app.overlay = object()
        desk_link.run_line(app, b"run zoom-pane 7")            # a dialog is open
        self.assertEqual(app.ran, ["split-horizontal"])
        self.assertEqual(len(app.toasts), 2, app.toasts)

    @unittest.skipUnless(LINUX, "Linux only")
    def test_the_pipe(self):
        from conmux import desk_link
        link = desk_link.Link()
        try:
            env = link.env()
            fd = int(env[desk_link.ENV])
            self.assertTrue(os.get_inheritable(fd))
            self.assertFalse(os.get_inheritable(link.fd))
            self.assertIsNone(link.send("zoom-pane", 3))
            self.assertEqual(os.read(fd, 100), b"run zoom-pane 3\n")
            link.spawned()
            self.assertIsNone(link.child_fd)
            self.assertIsNotNone(link.send("zoom-pane", 3))     # no reader: an error text
        finally:
            link.close()
        self.assertIsNotNone(link.send("zoom-pane", 3))         # closed: an error text

    def test_a_line_too_long_is_dropped_to_its_newline(self):
        from conmux import desk_link

        class App(object):
            def __init__(self):
                self.posted = []

            def add_reader(self, fd, cb):
                pass

            def post(self, fn, app, line):
                self.posted.append(line)

        chunks = [b"x" * (desk_link.MAX_LINE + 1), b"run kill-pane 1\nrun zoom-pane 1\n"]
        real_read = desk_link.os.read
        desk_link.os.read = lambda fd, n: chunks.pop(0)
        try:
            app = App()
            cl = desk_link.ClientLink(app, -1)
            cl._readable()
            cl._readable()
        finally:
            desk_link.os.read = real_read
        self.assertEqual(app.posted, [b"run zoom-pane 1"])   # the tail never runs

    def test_kill_items_refuse_a_window_from_before_a_lost_server(self):
        from conmux import desk as D

        class Win(object):
            key = "s3"

        class Slot(object):
            gen, win, name = 0, Win(), "alpha"

        class Watch(object):
            gen = 1

        class App(object):
            def __init__(self):
                self.toasts, self.asked = [], []

            def toast(self, text, **k):
                self.toasts.append(text)

            def confirm(self, *a, **k):
                self.asked.append(a)
                return True

        dk = D.SessionDesk.__new__(D.SessionDesk)
        slot = Slot()
        dk.app, dk.watch, dk.quitting, dk.slots = App(), Watch(), False, {"s3": slot}
        self.assertFalse(dk.run_in(slot, "kill-pane", ("Kill pane", "Kill %s?", "gone")))
        self.assertEqual(dk.app.asked, [])
        self.assertEqual(len(dk.app.toasts), 1)

    @unittest.skipUnless(LINUX, "Linux only")
    def test_the_client_claims_its_end(self):
        from conmux import desk_link
        link = desk_link.Link()
        self.addCleanup(link.close)
        env = dict(link.env(), OTHER="1")
        fd = desk_link.claim(env)
        self.assertEqual(fd, link.child_fd)
        self.assertEqual(env, {"OTHER": "1"})           # the variable is gone
        self.assertFalse(os.get_inheritable(fd))
        self.assertFalse(os.get_blocking(fd))
        with open(os.devnull) as f:                     # not a pipe: refused
            self.assertIsNone(desk_link.claim({desk_link.ENV: str(f.fileno())}))
        self.assertIsNone(desk_link.claim({desk_link.ENV: "x"}))
        self.assertIsNone(desk_link.claim({}))


if __name__ == "__main__":
    unittest.main()
