"""Each session keeps its own theme (the client's theme and the 16 ANSI colours of
its panes). The server holds it as the session option ``theme`` (``set-option``),
LAYOUT carries it in its ``session`` object, and every client of the session
shows it: at attach, after a detach, after a rename, after ``conmux upgrade``.
A session that never picked a theme shows the default (``theme`` in the
``apps.conmux`` block of console_ui's config, else the built-in one); picking a
theme in one session changes no other session and not that default. A server
from before session themes refuses the option: the client then keeps the old
behaviour (the choice is saved as the default)."""
import subprocess
import sys
import unittest

from tests import support
from tests.fake_server import layout_obj, make_client, one_pane, pump
from tests.multi_support import MultiTest
from tests.support import LINUX

from console_ui import config as _config  # noqa: E402
from console_ui.themes import THEMES  # noqa: E402

from conmux import client_polish as POL  # noqa: E402


def themed(obj, theme, sid=1, name="main"):
    obj = dict(obj)
    obj["session"] = {"id": sid, "name": name}
    if theme is not None:
        obj["session"]["theme"] = theme
    return obj


def commands(fs):
    return [(d[0], d[1], d[2]) for n, d in fs.take(0.2) if n == "COMMAND"]


class ClientSide(unittest.TestCase):
    """The client against the fake server."""

    def layout(self, theme, sid=1, name="main"):
        tree = one_pane(80, 24)
        return themed(layout_obj(80, 24, [1], tree, session=name), theme, sid, name)

    def test_the_session_theme_in_layout_is_shown(self):
        app, fs = make_client(self)
        base = app.theme_key
        fs.send_layout(self.layout("dracula"))
        pump(app)
        self.assertEqual(app.theme_key, "dracula")
        self.assertEqual(app.ansi[:16], POL.ansi_for(THEMES["dracula"]))
        fs.send_layout(self.layout("amber"))
        pump(app)
        self.assertEqual(app.theme_key, "amber")
        # another session with no theme: the default (no theme in the config: the built-in one)
        fs.send_layout(self.layout(None, sid=2, name="other"))
        pump(app)
        self.assertEqual(app.theme_key, base)
        from console_ui import cellcodec
        self.assertEqual(app.ansi, cellcodec.xterm_palette())
        self.assertIsNone(_config.load(app="conmux").get("theme"))

    def test_a_session_without_a_theme_takes_the_default_of_the_config(self):
        app, fs = make_client(self, cfg={"theme": "amber"})
        self.assertEqual(app.theme_key, "amber")
        fs.send_layout(self.layout("dracula"))
        pump(app)
        self.assertEqual(app.theme_key, "dracula")
        fs.send_layout(self.layout(None, sid=2, name="other"))
        pump(app)
        self.assertEqual(app.theme_key, "amber")
        self.assertEqual(app.ansi[:16], POL.ansi_for(THEMES["amber"]))

    def test_an_unknown_theme_key_shows_the_default(self):
        app, fs = make_client(self)
        base = app.theme_key
        fs.send_layout(self.layout("no-such-theme"))
        pump(app)
        self.assertEqual(app.theme_key, base)

    def test_a_layout_with_the_same_theme_does_not_undo_a_preview(self):
        app, fs = make_client(self)
        fs.send_layout(self.layout("dracula"))
        pump(app)
        app.set_theme("amber")                     # what the picker's preview does
        fs.send_layout(self.layout("dracula"))     # a pane moved: same session, same theme
        pump(app)
        self.assertEqual(app.theme_key, "amber")

    def test_picking_a_theme_sets_the_session_option_not_the_config(self):
        app, fs = make_client(self)
        fs.take()
        self.assertTrue(app.apply_theme("dracula"))
        self.assertEqual(app.theme_key, "dracula")
        sent = [c for c in commands(fs) if c[1] == "set-option"]
        self.assertEqual(len(sent), 1, sent)
        self.assertEqual(sent[0][2], {"name": "theme", "value": "dracula", "session": 1})
        fs.reply(sent[0][0], True, {"name": "theme", "value": "dracula"})
        pump(app)
        self.assertIsNone(_config.load(app="conmux").get("theme"))
        self.assertEqual(app.theme_key, "dracula")

    def test_the_theme_command_sets_the_option(self):
        app, fs = make_client(self)
        fs.take()
        start = app.theme_key
        app.transport.feed(["DOWN", "ESCAPE"])
        app.run_command("theme")
        self.assertEqual(app.theme_key, start)
        self.assertEqual([c for c in commands(fs) if c[1] == "set-option"], [])
        app.transport.feed(["DOWN", "ENTER"])
        app.run_command("theme")
        picked = app.theme_key
        self.assertNotEqual(picked, start)
        sent = [c for c in commands(fs) if c[1] == "set-option"]
        self.assertEqual([c[2]["value"] for c in sent], [picked])
        self.assertIsNone(_config.load(app="conmux").get("theme"))

    def test_an_old_server_refuses_the_option_and_the_config_keeps_it(self):
        app, fs = make_client(self)
        fs.take()
        app.apply_theme("dracula")
        sent = [c for c in commands(fs) if c[1] == "set-option"]
        fs.reply(sent[0][0], False, {"error": "bad-args", "message": "unknown option 'theme'"})
        pump(app)
        self.assertEqual(_config.load(app="conmux").get("theme"), "dracula")
        self.assertEqual(app.theme_key, "dracula")

    def test_a_read_only_client_shows_the_theme_and_keeps_nothing(self):
        app, fs = make_client(self, readonly=True)
        fs.take()
        self.assertTrue(app.apply_theme("dracula"))
        self.assertEqual(app.theme_key, "dracula")
        self.assertEqual([c for c in commands(fs) if c[1] == "set-option"], [])
        self.assertIsNone(_config.load(app="conmux").get("theme"))


@unittest.skipUnless(LINUX, "Linux only")
class ServerSide(MultiTest):
    """A real server and real clients."""
    name = "th"

    def make(self, c, name):
        return c.ok("new", support.spawn(self.env, name=name, command=["sh"]))

    def theme_of(self, app):
        return app.theme_key

    def attach(self, name):
        app = self.app(session=name)
        self.wait_app(app, lambda: app.layout is not None and app.layout.session_name == name,
                      "layout of %s" % name)
        return app

    def detach(self, app):
        app.stop()

    def test_option_layout_and_list(self):
        c = self.raw()
        s = self.make(c, "a")
        self.assertEqual(c.ok("set-option", {"name": "theme", "value": "dracula", "session": "a"}),
                         {"name": "theme", "value": "dracula"})
        c.wait(lambda: (c.layout or {}).get("session", {}).get("theme") == "dracula",
               what="theme in LAYOUT")
        ls = dict((x["name"], x) for x in c.ok("list-sessions")["sessions"])
        self.assertEqual(ls["a"].get("theme"), "dracula")
        for bad in (3, "", "a b", "x" * 65, ["dracula"]):
            ok, res = c.command("set-option", {"name": "theme", "value": bad, "session": s["session"]})
            self.assertFalse(ok, bad)
            self.assertEqual(res["error"], "bad-args")
        self.assertEqual(c.ok("set-option", {"name": "theme", "value": None, "session": "a"}),
                         {"name": "theme", "value": None})
        c.wait(lambda: "theme" not in (c.layout or {}).get("session", {"theme": 1}),
               what="theme gone from LAYOUT")
        ls = dict((x["name"], x) for x in c.ok("list-sessions")["sessions"])
        self.assertNotIn("theme", ls["a"])

    def test_three_sessions_keep_their_own_theme(self):
        c = self.raw()
        for n in ("a", "b", "c"):
            self.make(c, n)
        a = self.attach("a")
        base = a.theme_key
        a.apply_theme("dracula")
        b = self.attach("b")
        b.apply_theme("amber")
        k = self.attach("c")
        self.wait_app(a, lambda: True)
        for app in (a, b, k):
            self.detach(app)
        self.assertIsNone(_config.load(app="conmux").get("theme"))
        # attach again, in another order: each its own
        got = {}
        for n in ("c", "b", "a"):
            app = self.attach(n)
            self.wait_app(app, lambda: True)
            got[n] = (app.theme_key, app.ansi[1])
            self.detach(app)
        self.assertEqual(got["a"], ("dracula", POL.ansi_for(THEMES["dracula"])[1]))
        self.assertEqual(got["b"], ("amber", POL.ansi_for(THEMES["amber"])[1]))
        self.assertEqual(got["c"][0], base)
        # a rename keeps it
        c.ok("rename-session", {"target": "a", "name": "renamed"})
        app = self.attach("renamed")
        self.assertEqual(app.theme_key, "dracula")
        self.detach(app)

    def test_two_clients_of_one_session_follow_each_other(self):
        c = self.raw()
        self.make(c, "a")
        self.make(c, "b")
        one = self.attach("a")
        two = self.attach("a")
        other = self.attach("b")
        base = other.theme_key
        one.apply_theme("dracula")
        self.wait_app(two, lambda: two.theme_key == "dracula", "the second client follows")
        self.wait_app(other, lambda: True)
        self.assertEqual(other.theme_key, base)

    def test_upgrade_keeps_the_theme(self):
        c = self.raw()
        self.make(c, "a")
        c.ok("set-option", {"name": "theme", "value": "dracula", "session": "a"})
        r = subprocess.run([sys.executable, "-m", "conmux", "upgrade", "-L", self.name],
                           env=support.child_env(self.env), capture_output=True, text=True,
                           timeout=60, cwd=self.env.root)
        self.assertEqual(r.returncode, 0, r.stderr + self.srv.log())
        c2 = self.raw(session="a")
        c2.wait(lambda: (c2.layout or {}).get("session", {}).get("theme") == "dracula",
                what="theme after the upgrade")


class Resurrect(unittest.TestCase):
    def test_saved_and_read_back(self):
        from conmux import resurrect

        class S(object):
            def __init__(self, name, theme):
                self.name, self.used, self.size = name, 1, (80, 24)
                self.windows = [object()]
                self.options = {"remain-on-exit": False}
                if theme:
                    self.options["theme"] = theme

        spec = {"version": 1, "windows": [{"name": "w", "panes": [{"command": ["sh"]}]}]}
        e = {"name": "a", "order": 1, "size": [80, 24],
             "options": {"remain-on-exit": False, "theme": "dracula"}, "layout": spec}
        self.assertEqual(resurrect._entry(e, "s[0]").theme, "dracula")
        e["options"] = {"remain-on-exit": False}
        self.assertIsNone(resurrect._entry(e, "s[0]").theme)
        e["options"] = {"theme": 5}
        self.assertIsNone(resurrect._entry(e, "s[0]").theme)       # a bad one is dropped
        self.assertEqual(resurrect.session_options(S("a", "dracula")),
                         {"remain-on-exit": False, "theme": "dracula"})
        self.assertEqual(resurrect.session_options(S("b", None)), {"remain-on-exit": False})


if __name__ == "__main__":
    unittest.main()
