"""X7.10 on the client against the fake server: clickable links (Ctrl+click and
the key in copy mode, the confirmation, what may open), themes with the 16
ANSI colours of the panes, status line segments, the paste confirmation."""
import os
import unittest

from tests.fake_server import (RED, compose, layout_obj, make_client, one_pane, pump,  # noqa: F401
                               row_text, three_panes)

from console_ui import cellcodec  # noqa: E402
from console_ui import config as _config  # noqa: E402
from console_ui import keyboard  # noqa: E402
from console_ui.themes import THEMES  # noqa: E402

from conmux import client_polish as POL  # noqa: E402
from conmux import links  # noqa: E402
from conmux import proto as P  # noqa: E402

URL = "https://example.org/docs?a=1"


def ctrl_click(x, y, kind="MOUSE_DOWN"):
    ev = keyboard.MouseEvent((kind, x, y, 0))
    ev.mods = keyboard.MOD_CTRL
    return ev


def guard(test, app):
    """A dialog that opens when the test says none should would wait for a
    key for ever: Escape arrives after 3 s whatever happens."""
    h = app.call_every(3.0, lambda: app.transport.feed(["ESCAPE"]))
    test.addCleanup(h.cancel)


def commands(fs):
    return [(d[1], d[2]) for n, d in fs.take() if n == "COMMAND"]


def inputs(fs):
    return [(d[0], d[2]) for n, d in fs.take() if n == "INPUT"]


class Opener(object):
    def __init__(self):
        self.opened = []

    def __call__(self, url):
        self.opened.append(url)
        return "opened %s" % url


def linked(test, urls=(URL,), text="see docs here", flags=None, **kw):
    """A client whose pane 1 shows ``text`` at row 2 with ``urls[0]`` on 'docs'
    (columns 4 to 7), and the link opener replaced."""
    app, fs = make_client(test, **kw)
    guard(test, app)
    if flags:
        o = layout_obj(80, 24, [1, 2, 3], three_panes(80, 24)[0], flags=flags)
        fs.send_layout(o)
    p = fs.panes[1]
    for u in urls:
        p.link(u)
    p.write(2, text)
    st = (0, 0, 0, 0, p.link(urls[0]))
    p.write(2, "docs", 4, style=st)
    fs.rows(1, full=True)
    pump(app)
    compose(app)
    app.link_opener = Opener()
    return app, fs


class LinkOpening(unittest.TestCase):
    def test_ctrl_click_asks_and_opens(self):
        app, fs = linked(self)
        app.transport.feed(["LEFT", "ENTER"])               # Open is the left button
        app._dispatch(ctrl_click(5, 2))
        self.assertEqual(app.link_opener.opened, [URL])
        self.assertEqual(commands(fs), [])                   # the click did not reach the pane
        self.assertIn("opened", app._flash)

    def test_the_confirmation_shows_the_url_and_the_text(self):
        app, fs = linked(self)
        shots = []

        def look():
            app.repaint()
            shots.append("\n".join(row_text(app.screen, y) for y in range(app.rows)))
            app.transport.feed(["ESCAPE"])
        h = app.call_later(0.05, look)
        self.addCleanup(h.cancel)
        app._dispatch(ctrl_click(5, 2))
        self.assertIn(URL, shots[0])
        self.assertIn("link text: docs", shots[0])
        self.assertIn("Open link", shots[0])
        self.assertEqual(app.link_opener.opened, [])         # Escape: nothing opened

    def test_cancel_is_the_default(self):
        app, fs = linked(self)
        app.transport.feed(["ENTER"])
        app._dispatch(ctrl_click(5, 2))
        self.assertEqual(app.link_opener.opened, [])

    def test_only_http_https_and_file_open(self):
        for bad in ("javascript:alert(1)", "data:text/html,x", "ssh://host", "mailto:a@b",
                    "x-handler://z"):
            app, fs = linked(self, urls=(bad,))
            app._dispatch(ctrl_click(5, 2))                  # no dialog: refused before it
            self.assertEqual(app.link_opener.opened, [], bad)
            self.assertTrue(any("only http, https, file" in t[0] for t in app._toasts), bad)
        for good in ("http://example.org/", "file:///home/u/x.txt"):
            app, fs = linked(self, urls=(good,))
            app.transport.feed(["LEFT", "ENTER"])
            app._dispatch(ctrl_click(5, 2))
            self.assertEqual(app.link_opener.opened, [good])

    def test_control_characters_and_long_urls_are_refused_and_shown_visibly(self):
        app, fs = linked(self, urls=("http://a\x1b]0;x\x07b",))
        app._dispatch(ctrl_click(5, 2))
        self.assertEqual(app.link_opener.opened, [])
        text = " ".join(t[0] for t in app._toasts)
        self.assertNotIn("\x1b", text)
        self.assertIn("\\x1b", text)
        long = "https://example.org/" + "a" * links.MAX_OPEN
        app, fs = linked(self, urls=(long,))
        app._dispatch(ctrl_click(5, 2))
        self.assertEqual(app.link_opener.opened, [])
        self.assertTrue(any("longer than" in t[0] for t in app._toasts))

    def test_link_text_is_data(self):
        app, fs = linked(self)
        p = fs.panes[1]
        st = (0, 0, 0, 0, p.link(URL))
        p.write(4, "\x1b[31mevil", 0, style=st)
        fs.rows(1)
        pump(app)
        compose(app)
        shots = []

        def look():
            app.repaint()
            shots.append("\n".join(row_text(app.screen, y) for y in range(app.rows)))
            app.transport.feed(["ESCAPE"])
        h = app.call_later(0.05, look)
        self.addCleanup(h.cancel)
        app._dispatch(ctrl_click(3, 4))
        self.assertNotIn("\x1b", shots[0])

    def test_no_link_under_the_click_means_an_ordinary_click(self):
        app, fs = linked(self)
        app._dispatch(ctrl_click(60, 2))                     # pane 2's region, no link
        app._dispatch(ctrl_click(60, 2, "MOUSE_UP"))
        self.assertEqual(app.link_opener.opened, [])
        self.assertEqual(commands(fs), [("select-pane", {"pane": 2})])

    def test_a_plain_click_on_a_link_does_not_open_it(self):
        app, fs = linked(self)
        app._dispatch(("MOUSE_DOWN", 5, 2, 0))
        app._dispatch(("MOUSE_UP", 5, 2, 0))
        self.assertEqual(app.link_opener.opened, [])

    def test_a_read_only_client_may_open_links(self):
        app, fs = linked(self, readonly=True)
        app.transport.feed(["LEFT", "ENTER"])
        app._dispatch(ctrl_click(5, 2))
        self.assertEqual(app.link_opener.opened, [URL])

    def test_the_key_on_the_link_under_the_copy_cursor(self):
        app, fs = linked(self)
        v = app.views[1]
        v.enter_copy_mode()
        v.copy_cursor = (v.first_line() + 2, 5)
        app.transport.feed(["LEFT", "ENTER"])
        app._dispatch("O")
        self.assertEqual(app.link_opener.opened, [URL])
        self.assertEqual(inputs(fs), [])                     # nothing reached the pane

    def test_the_key_with_no_link_says_so(self):
        app, fs = linked(self)
        v = app.views[1]
        v.enter_copy_mode()
        v.copy_cursor = (v.first_line() + 5, 0)
        app._dispatch("O")
        self.assertTrue(any("no link under the cursor" in t[0] for t in app._toasts))

    def test_the_registry_command_enters_copy_mode_first(self):
        app, fs = linked(self)
        app.run_command("open-link")
        self.assertTrue(app.views[1].copy_mode)
        self.assertEqual(app.registry.binding("open-link")[0], "h")

    def test_link_at_reads_the_run_of_the_link(self):
        app, fs = linked(self)
        src = app.sources[1]
        top = src.mirror.top
        self.assertEqual(POL.link_at(src, top + 2, 4), (URL, "docs"))
        self.assertEqual(POL.link_at(src, top + 2, 7), (URL, "docs"))
        self.assertIsNone(POL.link_at(src, top + 2, 8))
        self.assertIsNone(POL.link_at(src, top + 2, 3))
        self.assertIsNone(POL.link_at(src, top + 99, 0))


class DefaultOpener(unittest.TestCase):
    def test_xdg_open_gets_the_url_as_one_argument_and_no_shell(self):
        calls = []

        class Child(object):
            def poll(self):
                return 0
        def popen(argv, **kw):
            calls.append((argv, kw))
            return Child()
        msg = links.open_default("https://example.org/a;rm$(x)&y", lambda u: self.fail("copied"),
                                 which=lambda n: "/usr/bin/xdg-open", popen=popen)
        self.assertEqual(calls[0][0], ["/usr/bin/xdg-open", "https://example.org/a;rm$(x)&y"])
        self.assertNotIn("shell", calls[0][1])
        self.assertTrue(calls[0][1]["start_new_session"])
        self.assertIn("opened", msg)

    def test_without_xdg_open_the_url_is_copied(self):
        copied = []
        msg = links.open_default(URL, copied.append, which=lambda n: None,
                                 popen=lambda *a, **k: self.fail("started"))
        self.assertEqual(copied, [URL])
        self.assertIn("copied to the clipboard", msg)

    def test_a_failing_xdg_open_falls_back_to_the_clipboard(self):
        copied = []

        def popen(*a, **k):
            raise OSError("no")
        links.open_default(URL, copied.append, which=lambda n: "/x/xdg-open", popen=popen)
        self.assertEqual(copied, [URL])

    def test_the_opener_refuses_what_open_link_would(self):
        with self.assertRaises(links.Refused):
            links.open_default("javascript:alert(1)", lambda u: None, which=lambda n: None)
        with self.assertRaises(links.Refused):
            links.open_default("https://x/" + "a" * links.MAX_OPEN, lambda u: None,
                               which=lambda n: None)

    def test_the_client_default_goes_through_open_default(self):
        app, fs = linked(self)
        app.link_opener = None
        seen = []
        orig = links.open_default
        links.open_default = lambda url, copy, *a, **k: (seen.append(url), "ok")[1]
        self.addCleanup(setattr, links, "open_default", orig)
        app.transport.feed(["LEFT", "ENTER"])
        app._dispatch(ctrl_click(5, 2))
        self.assertEqual(seen, [URL])


class Themes(unittest.TestCase):
    def test_every_bundled_theme_gets_sixteen_legible_colours(self):
        for key, theme in THEMES.items():
            pal = POL.ansi_for(theme)
            self.assertEqual(len(pal), 16, key)
            for c in pal:
                self.assertRegex(c, r"^#[0-9a-f]{6}$", key)
            for i in range(1, 7):
                self.assertGreaterEqual(POL.contrast(pal[i], theme["winBg"]), 2.9, (key, i))
            self.assertGreaterEqual(POL.contrast(pal[8], theme["winBg"]), 2.9, key)
            self.assertNotEqual(pal[0], pal[7], key)
            lum = lambda c: POL._lum(POL._rgb(c))      # noqa: E731
            dark = lum(theme["winBg"]) < lum(theme["text"])
            if dark:
                self.assertLess(lum(pal[0]), lum(pal[15]), key)
                self.assertLessEqual(lum(pal[0]), lum(theme["winBg"]) + 1e-9, key)
            else:
                self.assertLess(lum(pal[0]), lum(theme["winBg"]), key)   # black text on light
            # hues: red is reddish, green greenish, blue bluish
            import colorsys
            for i, hue in ((1, 0), (2, 120), (4, 215)):
                h, s, v = colorsys.rgb_to_hsv(*(x / 255.0 for x in POL._rgb(pal[i])))
                d = abs((h * 360 - hue + 180) % 360 - 180)
                self.assertLessEqual(d, 60, (key, i, pal[i]))

    def test_themes_differ(self):
        pals = set(tuple(POL.ansi_for(t)) for t in THEMES.values())
        self.assertGreater(len(pals), len(THEMES) // 2)

    def test_palette_resolution_order(self):
        import copy
        cfg = {}
        x = cellcodec.xterm_palette()
        self.assertEqual(POL.palette_for(cfg, "dracula", THEMES), x)           # no theme chosen
        cfg = {"theme": "dracula"}
        derived = POL.ansi_for(THEMES["dracula"])
        self.assertEqual(POL.palette_for(cfg, "dracula", THEMES)[:16], derived)
        self.assertEqual(POL.palette_for(cfg, "dracula", THEMES)[16:], x[16:])
        pinned = ["#%02x%02x%02x" % (i, i, i) for i in range(16)]
        cfg = {"theme": "dracula", "palettes": {"dracula": pinned}}
        self.assertEqual(POL.palette_for(cfg, "dracula", THEMES)[:16], pinned)
        self.assertEqual(POL.palette_for(cfg, "amber", THEMES)[:16], POL.ansi_for(THEMES["amber"]))
        explicit = ["#ff0000"] * 16
        cfg = {"theme": "dracula", "palettes": {"dracula": pinned}, "palette": explicit}
        self.assertEqual(POL.palette_for(cfg, "dracula", THEMES)[:16], explicit)
        bad = {"theme": "dracula", "palettes": {"dracula": ["#zzzzzz"] * 16}, "palette": [1, 2]}
        self.assertEqual(POL.palette_for(bad, "dracula", THEMES)[:16], derived)
        some = {"theme": "dracula", "palette": ["#010101", "#020202"]}      # a short list: as many as it has
        got = POL.palette_for(some, "dracula", THEMES)
        self.assertEqual(got[:3], ["#010101", "#020202", derived[2]])
        self.assertIsNot(copy, None)

    def run_theme(self, app, fs, steps):
        pass

    def test_apply_theme_recolours_the_panes_and_is_kept_by_the_session(self):
        app, fs = make_client(self)
        p = fs.panes[1]
        p.write(0, "red text", 0, style=RED)
        fs.rows(1)
        pump(app)
        scr = compose(app)
        before = scr.fg[0]
        self.assertEqual(before, cellcodec.xterm_palette()[1])
        fs.take()
        self.assertTrue(app.apply_theme("dracula"))
        scr = compose(app)
        want = POL.ansi_for(THEMES["dracula"])[1]
        self.assertEqual(scr.fg[0], want)
        self.assertEqual(app.theme_key, "dracula")
        # the session keeps it (test_session_theme), the config's default does not change
        self.assertIn(("set-option", {"name": "theme", "value": "dracula", "session": 1}),
                      commands(fs))
        self.assertIsNone(_config.load(app="conmux").get("theme"))
        # the default of the config is what a new client starts with
        from console_ui.transport import PipeTransport
        from conmux.client_app import ClientApp
        again = ClientApp(transport=PipeTransport(80, 25), cfg={"theme": "dracula"})
        self.assertEqual(again.theme_key, "dracula")
        self.assertEqual(again.ansi[:16], POL.ansi_for(THEMES["dracula"]))
        self.assertFalse(app.apply_theme("no-such-theme"))

    def test_the_theme_command_previews_applies_and_cancels(self):
        app, fs = make_client(self)
        fs.take()
        start = app.theme_key
        pal0 = list(app.ansi)
        app.transport.feed(["DOWN", "ESCAPE"])
        app.run_command("theme")
        self.assertEqual((app.theme_key, app.ansi), (start, pal0))      # cancelled: as it was
        self.assertEqual([c for c in commands(fs) if c[0] == "set-option"], [])
        app.transport.feed(["DOWN", "ENTER"])
        app.run_command("theme")
        self.assertNotEqual(app.theme_key, start)
        self.assertEqual([c[1]["value"] for c in commands(fs) if c[0] == "set-option"],
                         [app.theme_key])
        self.assertIsNone(_config.load(app="conmux").get("theme"))
        self.assertEqual(app.ansi[:16], POL.ansi_for(THEMES[app.theme_key]))

    def test_the_registry_entry(self):
        app, fs = make_client(self)
        cmd = app.registry.get("theme")
        self.assertEqual((cmd.menu, app.registry.binding("theme")[0]), ("View", "T"))
        self.assertTrue(cmd.enabled(app))


class StatusLine(unittest.TestCase):
    def status(self, cfg=None, **kw):
        app, fs = make_client(self, cfg=cfg, **kw)
        compose(app)
        return app, row_text(app.screen, 24).rstrip()

    def test_the_default_is_the_look_it_always_had(self):
        app, row = self.status()
        left, show, right = app.status_text()
        self.assertEqual((left, show), ("[main] ", True))
        self.assertTrue(row.startswith("[main] 0:bash*"), row)
        self.assertRegex(right, r"^\"sh1\"  \d\d:\d\d$")
        self.assertTrue(row.endswith(right), (row, right))

    def test_markers_in_their_old_order(self):
        app, fs = make_client(self, readonly=True, obj=layout_obj(
            80, 24, [1, 2, 3], three_panes(80, 24)[0],
            flags={1: P.PF_RECORDING | P.PF_SYNC, 2: P.PF_SYNC}))
        compose(app)
        right = app.status_text()[2]
        self.assertRegex(right, r"^SYNC  RO  REC  \"sh1\"  \d\d:\d\d$")
        app.prefix_pending = True
        self.assertTrue(app.status_text()[2].startswith("^Ctrl+B  SYNC"))

    def test_segments_from_the_config(self):
        cfg = {"status": {"left": ["session", "text:|", "windows"],
                          "right": ["host", "clock:%Y", "title:2", "bogus", 7, "text:end"],
                          "sep": " / "}}
        app, row = self.status(cfg)
        left, show, right = app.status_text()
        self.assertEqual((left, show), ("[main] | ", True))
        parts = right.split(" / ")
        self.assertRegex(parts[1], r"^\d{4}$")
        self.assertEqual(parts[2:], ['"sh…"', "end"])
        self.assertRegex(row, r"/ \d{4} / \"sh…\" / end$")

    def test_windows_can_be_left_out_and_nothing_else_breaks(self):
        app, row = self.status({"status": {"left": ["session"], "right": ["clock:%H"]}})
        left, show, right = app.status_text()
        self.assertEqual((left, show), ("[main] ", False))
        self.assertNotIn("0:bash", row)

    def test_a_bad_block_is_ignored_piece_by_piece(self):
        c = POL.status_config({"status": {"left": "nope", "right": ["clock", {"x": 1}, "title:" + "9" * 90],
                                          "sep": "a" * 20, "clock": 5, "title": True}})
        self.assertEqual(c["left"], POL.DEFAULT_STATUS["left"])
        self.assertEqual(c["right"], ["clock"])
        self.assertEqual((c["sep"], c["clock"], c["title"]), ("  ", "%H:%M", 40))
        self.assertEqual(POL.status_config({"status": 5}), POL.DEFAULT_STATUS)
        self.assertEqual(POL.status_config(None), POL.DEFAULT_STATUS)

    def test_literal_text_is_data(self):
        app, row = self.status({"status": {"right": ["text:a\x1b[31mb"]}})
        self.assertNotIn("\x1b", app.status_text()[2])

    def test_float_marker(self):
        obj = layout_obj(80, 24, [1, 2, 3, 4], three_panes(80, 24)[0])
        obj["windows"][0]["floating"] = [{"pane": 4, "rect": [10, 5, 30, 8], "z": 0}]
        app, row = self.status(obj=obj)
        self.assertIn("FLOAT 1", row)


class Paste(unittest.TestCase):
    TEXT = "echo one\necho two\necho three\n"

    def paste(self, app, text, keys=()):
        guard(self, app)
        app.transport.feed(list(keys))
        app._dispatch(("PASTE", text))

    def test_multi_line_paste_without_bracketed_paste_asks(self):
        app, fs = make_client(self)
        self.paste(app, self.TEXT, ["p"])
        self.assertEqual(inputs(fs), [(1, ("PASTE", self.TEXT))])

    def test_cancel_is_the_default_and_pastes_nothing(self):
        app, fs = make_client(self)
        self.paste(app, self.TEXT, ["ENTER"])
        self.assertEqual(inputs(fs), [])
        self.paste(app, self.TEXT, ["ESCAPE"])
        self.assertEqual(inputs(fs), [])

    def test_as_one_line(self):
        app, fs = make_client(self)
        self.paste(app, self.TEXT, ["o"])
        self.assertEqual(inputs(fs), [(1, ("PASTE", "echo one echo two echo three"))])
        self.paste(app, self.TEXT, ["RIGHT", "ENTER"][:0] + ["LEFT", "ENTER"])   # the middle one
        self.assertEqual(inputs(fs), [(1, ("PASTE", "echo one echo two echo three"))])

    def test_never_asked_when_the_pane_has_bracketed_paste_on(self):
        obj = layout_obj(80, 24, [1, 2, 3], three_panes(80, 24)[0], flags={1: P.PF_BRACKETED_PASTE})
        app, fs = make_client(self, obj=obj)
        self.paste(app, self.TEXT)
        self.assertEqual(inputs(fs), [(1, ("PASTE", self.TEXT))])

    def test_one_line_is_never_asked_even_with_a_newline(self):
        app, fs = make_client(self)
        self.paste(app, "ls\n")
        self.assertEqual(inputs(fs), [(1, ("PASTE", "ls\n"))])
        self.paste(app, "no newline at all")
        self.assertEqual(inputs(fs), [(1, ("PASTE", "no newline at all"))])

    def test_the_question_can_be_turned_off(self):
        app, fs = make_client(self, cfg={"confirm_paste": 0})
        self.paste(app, self.TEXT)
        self.assertEqual(inputs(fs), [(1, ("PASTE", self.TEXT))])
        app, fs = make_client(self, cfg={"confirm_paste": 4})
        self.paste(app, self.TEXT)                              # 3 lines: under the limit
        self.assertEqual(inputs(fs), [(1, ("PASTE", self.TEXT))])

    def test_a_read_only_client_pastes_nothing_and_is_not_asked(self):
        app, fs = make_client(self, readonly=True)
        self.paste(app, self.TEXT)
        self.assertEqual(inputs(fs), [])

    def test_the_dialog_shows_the_count_and_the_first_lines_visibly(self):
        app, fs = make_client(self)
        text = "\n".join("line %d\x1b[31m" % i for i in range(9)) + "\n"
        shots = []

        def look():
            app.repaint()
            shots.append("\n".join(row_text(app.screen, y) for y in range(app.rows)))
            app.transport.feed(["ESCAPE"])
        h = app.call_later(0.05, look)
        self.addCleanup(h.cancel)
        app._dispatch(("PASTE", text))
        s = shots[0]
        self.assertIn("Paste 9 lines?", s)
        self.assertIn("9 lines", s)
        self.assertIn("line 0", s)
        self.assertIn("line 4", s)
        self.assertNotIn("line 5", s)
        self.assertIn("and 4 more lines", s)
        self.assertNotIn("\x1b", s)
        self.assertIn("\u241b", s)                             # the escape, made visible
        self.assertIn("Paste as one line", s)

    def test_a_paste_in_copy_mode_or_a_deck_is_not_asked(self):
        app, fs = make_client(self)
        app.views[1].enter_copy_mode()
        self.paste(app, self.TEXT)
        self.assertEqual(inputs(fs), [])


if __name__ == "__main__":
    unittest.main()
