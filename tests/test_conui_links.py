"""
OSC 8 hyperlinks (``Screen.link``).

A link is recorded per row over cells already drawn; ``render`` sends the
frame as before and then, in a Python pass after the renderer (the Python
one or the accelerator's ``render_lean_py``, which is not changed), sends
the cells of each link span the frame painted again, wrapped in
``ESC ] 8 ; ; url ESC \\`` ... ``ESC ] 8 ; ; ESC \\``. The checks run on both
renderers where the accelerator is built (``use_core``), and replay every
stream into the strict model terminal (``tests/wire_interp.py``), which
knows OSC 8 and tracks the address of every cell.
"""
import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)
sys.path.insert(0, HERE)

from console_ui import markup  # noqa: E402
from console_ui import screen as screen_mod  # noqa: E402
from console_ui.screen import (  # noqa: E402
    LINK_CLOSE, LINK_MAX, LINK_OPEN, Screen, link_url, resolve_hyperlinks,
)
from console_ui.themes import THEMES  # noqa: E402
from wire_interp import Terminal, WireError, link_spans, mismatches  # noqa: E402

PAL = THEMES["syard"]
URL = "https://example.com/a"
SGR_TEXT = "\x1b[0;38;2;240;240;240;48;2;22;22;26m"     # text on winBg, syard
CORES = [False] + ([True] if screen_mod._core is not None else [])


def screen(cols, rows, core=False, **switches):
    scr = Screen(cols, rows)
    scr.color_mode = "truecolor"
    scr.wire = None
    scr.lean = True
    scr.plain = False
    scr.use_rep = False
    scr.hyperlinks = True
    scr.use_core = core
    scr.carry_sgr = scr.short_moves = scr.use_erase = scr.sync_output = True
    for k, v in switches.items():
        setattr(scr, k, v)
    scr.fill(0, 0, cols, rows, " ", "text", "winBg")
    return scr


def wrapped(x, y, text, url=URL, sgr=SGR_TEXT):
    """What the link pass sends for one run of text in one colour."""
    return "\x1b[%d;%dH" % (y + 1, x + 1) + LINK_OPEN % url + sgr + text + LINK_CLOSE


class Both(unittest.TestCase):
    """Run ``check(core)`` for the Python renderer and the accelerator."""

    def each(self, fn):
        for core in CORES:
            with self.subTest(core=core):
                fn(core)


class TestLinkUrl(unittest.TestCase):
    def test_clean(self):
        self.assertEqual(link_url(" https://x.org/p?q=1#f "), "https://x.org/p?q=1#f")
        self.assertEqual(link_url("https://x.org/\x1b]8;;evil\x07\x1b\\"),
                         "https://x.org/]8;;evil\\")
        self.assertEqual(link_url("https://x.org/a b"), "https://x.org/a%20b")
        self.assertEqual(link_url("https://x.org/é日"),
                         "https://x.org/%C3%A9%E6%97%A5")
        self.assertEqual(link_url("https://x.org/\x9b\x7f\n"), "https://x.org/")
        for bad in (None, "", "   ", "\x1b\x07", "x" * (LINK_MAX + 1)):
            self.assertIsNone(link_url(bad), repr(bad)[:20])
        self.assertEqual(len(link_url("x" * LINK_MAX)), LINK_MAX)

    def test_every_cleaned_address_is_printable_ascii(self):
        for raw in ("a b", "\ud800x", "tab\there", "\x00\x01z", " nbsp"):
            got = link_url(raw)
            self.assertTrue(got and all(32 < ord(c) < 127 for c in got), (raw, got))


class TestSwitch(unittest.TestCase):
    def test_term(self):
        for term in ("dumb", "vt100", "vt220", "linux", "screen", "screen-256color"):
            self.assertFalse(resolve_hyperlinks({"TERM": term}), term)
        for term in ("", "xterm-256color", "tmux-256color", "xterm-kitty", "ms-terminal"):
            self.assertTrue(resolve_hyperlinks({"TERM": term}), term)
        self.assertTrue(resolve_hyperlinks({}))

    def test_variable(self):
        self.assertFalse(resolve_hyperlinks({"TERM": "xterm", "CONUI_NO_LINKS": "1"}))
        self.assertFalse(resolve_hyperlinks({"CONUI_NO_LINKS": "yes"}))
        self.assertTrue(resolve_hyperlinks({"TERM": "linux", "CONUI_NO_LINKS": "0"}))
        self.assertTrue(resolve_hyperlinks({"TERM": "xterm", "CONUI_NO_LINKS": "maybe"}))

    def test_the_class_takes_it_at_import(self):
        code = "from console_ui.screen import Screen; print(Screen.hyperlinks)"
        for extra, want in (({"TERM": "xterm"}, "True"), ({"TERM": "linux"}, "False"),
                            ({"TERM": "xterm", "CONUI_NO_LINKS": "1"}, "False")):
            env = {k: v for k, v in os.environ.items() if k != "CONUI_NO_LINKS"}
            env.update(extra)
            out = subprocess.run([sys.executable, "-c", code], cwd=REPO, env=env,
                                 capture_output=True, text=True, check=True).stdout
            self.assertEqual(out.strip(), want, extra)

    def test_off_records_and_sends_nothing(self):
        for core in CORES:
            scr = screen(20, 2, core, hyperlinks=False)
            scr.text(2, 0, "hello", "text", "winBg")
            self.assertFalse(scr.link(2, 0, 5, URL))
            self.assertEqual(scr.links, {})
            out = scr.render(PAL)
            self.assertNotIn("\x1b]8", out)

    def test_switched_off_after_a_link_was_shown_repaints_it_plain(self):
        for core in CORES:
            scr, term = screen(20, 2, core), Terminal(20, 2)
            scr.text(2, 0, "hello", "text", "winBg")
            scr.link(2, 0, 5, URL)
            term.feed(scr.render(PAL))
            scr.hyperlinks = False
            out = scr.render(PAL)
            self.assertNotIn("\x1b]8", out)
            term.feed(out)
            self.assertEqual(link_spans(term), {})
            self.assertEqual(mismatches(term, scr, PAL), [])


class TestWrappedSpans(Both):
    def test_first_frame_bytes(self):
        def check(core):
            plain = screen(20, 2, core)
            plain.text(2, 0, "hello", "text", "winBg")
            base = plain.render(PAL)
            scr = screen(20, 2, core)
            scr.text(2, 0, "hello", "text", "winBg")
            self.assertTrue(scr.link(2, 0, 5, URL))
            self.assertEqual(scr.links, {0: [(2, 7, URL)]})
            out = scr.render(PAL)
            # the frame as without the link, then the span again, wrapped
            self.assertEqual(out, base + wrapped(2, 0, "hello") + "\x1b[0m")
            term = Terminal(20, 2)
            term.feed(out)
            self.assertEqual(link_spans(term), {0: [(2, 7, URL)]})
            self.assertEqual(mismatches(term, scr, PAL), [])
            self.assertIsNone(term.link)
            self.assertEqual(scr.render(PAL), "")       # nothing changed: nothing sent
        self.each(check)

    def test_colours_and_attributes_inside_a_span(self):
        def check(core):
            scr = screen(30, 2, core)
            scr.text(1, 1, "ab", "accent", "winBg", 1)
            scr.text(3, 1, "cd", "text", "winBg2")
            scr.link(1, 1, 4, URL)
            out = scr.render(PAL)
            tail = out[out.index("\x1b]8") - len("\x1b[2;2H"):]
            sgr = scr._sgr_cache
            self.assertEqual(tail, "\x1b[2;2H" + LINK_OPEN % URL
                             + sgr[("accent", "winBg", 1)] + "ab"
                             + sgr[("text", "winBg2", 0)] + "cd" + LINK_CLOSE + "\x1b[0m")
            term = Terminal(30, 2)
            term.feed(out)
            self.assertEqual(link_spans(term), {1: [(1, 5, URL)]})
            self.assertEqual(mismatches(term, scr, PAL), [])
        self.each(check)

    def test_two_links_on_a_row_and_the_hardware_cursor(self):
        def check(core):
            scr = screen(30, 3, core)
            scr.text(0, 2, "one two", "text", "winBg")
            scr.link(0, 2, 3, "https://a/")
            scr.link(4, 2, 3, "https://b/")
            scr.cursor = (10, 1)
            out = scr.render(PAL)
            self.assertIn(wrapped(0, 2, "one", "https://a/") + wrapped(4, 2, "two", "https://b/")
                          + "\x1b[0m", out)
            self.assertTrue(out.endswith("\x1b[?25h\x1b[2;11H"))   # absolute: after links
            term = Terminal(30, 3)
            term.feed(out)
            self.assertEqual(link_spans(term), {2: [(0, 3, "https://a/"), (4, 7, "https://b/")]})
            self.assertEqual((term.x, term.y), (10, 1))
        self.each(check)

    def test_wide_glyphs(self):
        def check(core):
            scr, term = screen(20, 2, core), Terminal(20, 2)
            scr.text(2, 0, "日本x", "text", "winBg")       # cells 2-3, 4-5, 6
            scr.link(3, 0, 4, URL)          # starts on the second half of the first
            term.feed(scr.render(PAL))
            self.assertEqual(mismatches(term, scr, PAL), [])
            spans = link_spans(term)[0]
            self.assertEqual(spans, [(2, 7, URL)])
        self.each(check)

    def test_clipped(self):
        def check(core):
            scr = screen(20, 3, core)
            scr.text(0, 1, "abcdefghij", "text", "winBg")
            with scr.clip(3, 1, 4, 1):
                self.assertTrue(scr.link(0, 1, 10, URL))
                self.assertFalse(scr.link(0, 2, 10, URL))     # row outside the clip
            self.assertEqual(scr.links, {1: [(3, 7, URL)]})
            self.assertFalse(scr.link(25, 1, 3, URL))
            self.assertFalse(scr.link(2, 1, 0, URL))
            self.assertFalse(scr.link(2, 1, 3, ""))
        self.each(check)

    def test_a_later_link_replaces_an_earlier_one_where_they_overlap(self):
        scr = screen(20, 2)
        scr.text(0, 0, "abcdefghij", "text", "winBg")
        scr.link(0, 0, 10, "https://a/")
        scr.link(3, 0, 2, "https://b/")
        self.assertEqual(scr.links, {0: [(0, 3, "https://a/"), (3, 5, "https://b/"),
                                         (5, 10, "https://a/")]})
        term = Terminal(20, 2)
        term.feed(scr.render(PAL))
        self.assertEqual(link_spans(term)[0], [(0, 3, "https://a/"), (3, 5, "https://b/"),
                                               (5, 10, "https://a/")])

    def test_other_wire_modes(self):
        for kw in ({"carry_sgr": False, "short_moves": False, "use_erase": False,
                    "sync_output": False}, {"lean": False}, {"use_rep": True},
                   {"color_mode": "256"}, {"color_mode": "16"}):
            for core in CORES:
                with self.subTest(kw=kw, core=core):
                    scr, term = screen(40, 4, core, **kw), Terminal(40, 4)
                    scr.text(3, 2, "link text", "accent", "winBg")
                    scr.link(3, 2, 9, URL)
                    term.feed(scr.render(PAL))
                    self.assertEqual(link_spans(term), {2: [(3, 12, URL)]})
                    self.assertEqual(mismatches(term, scr, PAL), [])
                    scr.put(0, 0, "Z", "text", "winBg")
                    scr.put(12, 2, "Q", "text", "winBg")
                    term.feed(scr.render(PAL))
                    self.assertEqual(link_spans(term), {2: [(3, 12, URL)]})
                    self.assertEqual(mismatches(term, scr, PAL), [])


class TestPartialRedraw(Both):
    def first(self, core, cols=30, rows=3):
        scr, term = screen(cols, rows, core), Terminal(cols, rows)
        scr.text(4, 1, "abcdef", "text", "winBg")
        scr.link(4, 1, 6, URL)
        term.feed(scr.render(PAL))
        return scr, term

    def test_a_change_elsewhere_sends_no_link(self):
        def check(core):
            scr, term = self.first(core)
            scr.put(20, 2, "Z", "text", "winBg")
            out = scr.render(PAL)
            self.assertNotIn("\x1b]8", out)
            term.feed(out)
            self.assertEqual(link_spans(term), {1: [(4, 10, URL)]})
            self.assertEqual(mismatches(term, scr, PAL), [])
        self.each(check)

    def test_a_change_beside_it_on_the_row_sends_no_link(self):
        def check(core):
            scr, term = self.first(core)
            scr.put(20, 1, "Z", "text", "winBg")
            out = scr.render(PAL)
            self.assertNotIn("\x1b]8", out)
            term.feed(out)
            self.assertEqual(link_spans(term), {1: [(4, 10, URL)]})
        self.each(check)

    def test_a_gap_the_frame_writes_through_gets_the_link_again(self):
        # cells 3 and 10 change; the 6 link cells between them are a gap
        # the lean stream would only write through up to 4 cells: with a
        # 2-cell link it does, and the link pass must send it again
        def check(core):
            scr, term = screen(30, 3, core), Terminal(30, 3)
            scr.text(4, 1, "ab", "text", "winBg")
            scr.link(4, 1, 2, URL)
            term.feed(scr.render(PAL))
            scr.put(3, 1, "X", "text", "winBg")
            scr.put(6, 1, "Y", "text", "winBg")
            out = scr.render(PAL)
            term.feed(out)
            self.assertIn("XabY", out)              # written through...
            self.assertIn(wrapped(4, 1, "ab"), out)  # ...so sent again, wrapped
            self.assertEqual(link_spans(term), {1: [(4, 6, URL)]})
            self.assertEqual(mismatches(term, scr, PAL), [])
        self.each(check)

    def test_a_change_inside_sends_the_whole_span(self):
        def check(core):
            scr, term = self.first(core)
            scr.text(4, 1, "abcXef", "text", "winBg")
            scr.link(4, 1, 6, URL)           # drawn again, linked again
            out = scr.render(PAL)
            self.assertTrue(out.endswith(wrapped(4, 1, "abcXef") + "\x1b[0m"), repr(out))
            term.feed(out)
            self.assertEqual(link_spans(term), {1: [(4, 10, URL)]})
            self.assertEqual(mismatches(term, scr, PAL), [])
        self.each(check)

    def test_a_new_link_over_unchanged_cells_is_sent(self):
        def check(core):
            scr, term = screen(30, 3, core), Terminal(30, 3)
            scr.text(4, 1, "abcdef", "text", "winBg")
            term.feed(scr.render(PAL))
            scr.link(4, 1, 6, URL)
            out = scr.render(PAL)
            self.assertIn(wrapped(4, 1, "abcdef"), out)
            term.feed(out)
            self.assertEqual(link_spans(term), {1: [(4, 10, URL)]})
            self.assertEqual(mismatches(term, scr, PAL), [])
        self.each(check)


class TestRemoved(Both):
    def test_cells_drawn_over_lose_the_link(self):
        def check(core):
            scr, term = screen(30, 3, core), Terminal(30, 3)
            scr.text(4, 1, "abcdef", "text", "winBg")
            scr.link(4, 1, 6, URL)
            term.feed(scr.render(PAL))
            scr.text(6, 1, "XY", "danger", "winBg")         # over cells 6 and 7
            out = scr.render(PAL)
            self.assertEqual(scr.links, {1: [(4, 6, URL), (8, 10, URL)]})
            term.feed(out)
            self.assertEqual(link_spans(term), {1: [(4, 6, URL), (8, 10, URL)]})
            self.assertEqual(mismatches(term, scr, PAL), [])
            scr.fill(0, 1, 30, 1, " ", "text", "winBg")    # all of it
            out = scr.render(PAL)
            self.assertNotIn("\x1b]8", out)
            self.assertEqual(scr.links, {})
            term.feed(out)
            self.assertEqual(link_spans(term), {})
        self.each(check)

    def test_same_glyph_other_colour_is_drawn_over(self):
        scr = screen(30, 3)
        scr.text(4, 1, "abc", "text", "winBg")
        scr.link(4, 1, 3, URL)
        scr.text(5, 1, "b", "text", "winBg2")
        scr.render(PAL)
        self.assertEqual(scr.links, {1: [(4, 5, URL), (6, 7, URL)]})

    def test_clear_and_resize_drop_links(self):
        scr = screen(30, 3)
        scr.text(4, 1, "abc", "text", "winBg")
        scr.link(4, 1, 3, URL)
        scr.clear()
        self.assertEqual(scr.links, {})
        scr.text(4, 1, "abc", "text", "winBg")
        scr.link(4, 1, 3, URL)
        scr.resize(20, 2)
        self.assertEqual(scr.links, {})
        self.assertEqual(scr._links_shown, set())

    def test_a_link_gone_over_unchanged_cells_is_repainted_plain(self):
        def check(core):
            scr, term = screen(30, 3, core), Terminal(30, 3)
            scr.text(4, 1, "abcdef", "text", "winBg")
            scr.link(4, 1, 6, URL)
            term.feed(scr.render(PAL))
            scr.links = {}                   # the application took it away
            out = scr.render(PAL)
            self.assertNotIn("\x1b]8", out)
            self.assertIn("abcdef", out)
            term.feed(out)
            self.assertEqual(link_spans(term), {})
            self.assertEqual(mismatches(term, scr, PAL), [])
        self.each(check)


class TestFramesWithoutLinks(Both):
    def test_identical_bytes(self):
        # the same draws with link() never called give the same bytes as a
        # Screen that never heard of links, frame after frame
        def check(core):
            a, b = screen(40, 6, core), screen(40, 6, core)
            for k in range(4):
                for scr in (a, b):
                    scr.text(k, k, "frame %d" % k, "accent", "winBg")
                    scr.put(39 - k, 5, "*", "text", "winBg2")
                b.links = {}
                b._links_shown = set()
                self.assertEqual(a.render(PAL), b.render(PAL))
        self.each(check)


class TestMarkup(unittest.TestCase):
    def test_parse_links(self):
        spans, links = markup.parse_links(
            "go [link=https://a/]here[/link] or [accent][link=https://b/]there")
        self.assertEqual(markup.plain(spans), "go here or there")
        self.assertEqual(links, [("https://a/", 3, 7), ("https://b/", 11, 16)])
        self.assertEqual(markup.strip("[link=u]x[/link]"), "x")
        self.assertEqual(markup.parse_links("[link=u][/link]x")[1], [])      # no text
        self.assertEqual(markup.parse_links("[link=a]x[link=b]y[link=]z")[1],
                         [("a", 0, 1), ("b", 1, 2)])
        self.assertEqual(markup.parse_links("[[link=u]x")[1], [])           # escaped
        spans, regions = markup.parse_regions("[@r][link=u]x[/link][@]")
        self.assertEqual((markup.plain(spans), regions), ("x", [("r", 0, 1)]))


def app_with(*widgets, cols=60, rows=12):
    from console_ui.app import App
    from console_ui.transport import PipeTransport
    tp = PipeTransport(cols, rows)
    app = App(cols=cols, rows=rows, transport=tp)
    app.intro = None
    app.screen.hyperlinks = True
    app.screen.plain = False
    app.screen.wire = None
    app.screen.lean = True
    for w in widgets:
        app.add(w)
    return app, tp


def frame(app, tp):
    tp.clear()
    app.repaint()
    return tp.text()


class TestWidgets(unittest.TestCase):
    def each(self, fn):
        for core in CORES:
            with self.subTest(core=core):
                fn(core)

    def test_label_link(self):
        from console_ui.widgets import Label

        def check(core):
            lab = Label(3, 2, "Docs", link=URL)
            app, tp = app_with(lab)
            app.screen.use_core = core
            term = Terminal(60, 12)
            term.feed(frame(app, tp))
            self.assertEqual(app.screen.links, {2: [(3, 7, URL)]})
            self.assertEqual(link_spans(term), {2: [(3, 7, URL)]})
            self.assertEqual(mismatches(term, app.screen, app.palette), [])
            # an unchanged frame sends nothing; the cached label keeps its link
            self.assertEqual(frame(app, tp), "")
            self.assertEqual(app.screen.links, {2: [(3, 7, URL)]})
            lab.link = None
            out = frame(app, tp)
            self.assertNotIn("\x1b]8", out)
            term.feed(out)
            self.assertEqual(link_spans(term), {})
            self.assertEqual(app.screen.links, {})
        self.each(check)

    def test_label_markup_links(self):
        from console_ui.widgets import Label

        def check(core):
            lab = Label(1, 1, "see [link=https://a/]日本[/link] and "
                              "[link=https://b/][accent]b[/link]!", markup=True)
            app, tp = app_with(lab)
            app.screen.use_core = core
            term = Terminal(60, 12)
            term.feed(frame(app, tp))
            want = {1: [(5, 9, "https://a/"), (14, 15, "https://b/")]}
            self.assertEqual(app.screen.links, want)
            self.assertEqual(link_spans(term), want)
            self.assertEqual(mismatches(term, app.screen, app.palette), [])
        self.each(check)

    def test_label_spec(self):
        from console_ui.widgets import Label
        self.assertNotIn("link", Label(0, 0, "x").to_spec())
        d = Label(0, 0, "x", link=URL).to_spec()
        self.assertEqual(d["link"], URL)
        self.assertEqual(Label.from_spec(d).link, URL)

    def test_cached_label_under_a_dialog_loses_the_covered_cells(self):
        from console_ui.widgets import Label

        def check(core):
            lab = Label(3, 2, "Documentation", link=URL)
            app, tp = app_with(lab)
            app.screen.use_core = core
            term = Terminal(60, 12)
            term.feed(frame(app, tp))
            app.overlay = lambda scr: scr.fill(6, 1, 4, 3, " ", "text", "winBg2")
            out = frame(app, tp)
            term.feed(out)
            want = {2: [(3, 6, URL), (10, 16, URL)]}
            self.assertEqual(app.screen.links, want)
            self.assertEqual(link_spans(term), want)
            app.overlay = None
            term.feed(frame(app, tp))
            self.assertEqual(link_spans(term), {2: [(3, 16, URL)]})
            self.assertEqual(mismatches(term, app.screen, app.palette), [])
        self.each(check)

    def test_textview_tags(self):
        from console_ui.widgets_ext import TextView
        tv = TextView(0, 0, 30, 5, ["plain", "a [link=https://t/]link[/link] here"],
                      markup="tags")
        app, tp = app_with(tv)
        term = Terminal(60, 12)
        term.feed(frame(app, tp))
        self.assertEqual(app.screen.links, {2: [(3, 7, "https://t/")]})
        self.assertEqual(link_spans(term), {2: [(3, 7, "https://t/")]})
        plain = TextView(0, 0, 30, 5, ["no links"], markup="tags")
        app2, tp2 = app_with(plain)
        self.assertNotIn("\x1b]8", frame(app2, tp2))

    def test_markdown_links(self):
        from console_ui.widgets_ext import MarkdownView
        md = MarkdownView(0, 0, 40, 6, "# T\n\nsee [docs](https://d.org/x) or "
                                       "[up](#t) or [rel](notes.md)")
        app, tp = app_with(md)
        term = Terminal(60, 12)
        term.feed(frame(app, tp))
        links = app.screen.links
        self.assertEqual([sp[2] for row in links.values() for sp in row], ["https://d.org/x"])
        y = next(iter(links))
        x0, x1, _ = links[y][0]
        self.assertEqual("".join(app.screen.ch[y * 60 + x0:y * 60 + x1]), "docs")
        self.assertEqual(link_spans(term), links)


class TestInterpreter(unittest.TestCase):
    def test_strict(self):
        for bad in ("\x1b]8;;u\x07", "\x1b]8;;u",           # BEL, no ST
                    "\x1b]0;title\x1b\\",                    # not OSC 8
                    "\x1b]8;u\x1b\\",                        # one ';'
                    "\x1b]8;;\x1b\\",                        # close with none open
                    "\x1b]8;;a\x1b\\\x1b]8;;b\x1b\\",        # open while open
                    "\x1b]8;id;u\x1b\\",                     # param without '='
                    "\x1b]8;;aé\x1b\\",                 # not ASCII
                    "\x1b]8;;u\x1b\\\x1b[2X"):               # erase inside a link
            with self.subTest(bad=bad):
                with self.assertRaises(WireError):
                    Terminal(10, 2).feed(bad)

    def test_cells_take_the_open_link(self):
        t = Terminal(10, 2)
        t.feed("\x1b[1;2H\x1b]8;id=1;u\x1b\\ab\x1b]8;;\x1b\\c")
        self.assertEqual(link_spans(t), {0: [(1, 3, "u")]})
        t.feed("\x1b[1;3Hz")
        self.assertEqual(link_spans(t), {0: [(1, 2, "u")]})


if __name__ == "__main__":
    unittest.main()
