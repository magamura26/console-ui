"""
The field guide page: chapters cut at picture lines into Markdown pieces and
Image widgets in one ScrollView, links between chapters with Back and
Forward, anchors, the outline, find, and the pictures on disk.

Headless: nothing reaches a terminal.
"""
import os
import shutil
import sys
import tempfile
import types
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "tests"))

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

import demo  # noqa: E402
from console_ui import i18n  # noqa: E402
from console_ui.imagefmt import load  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from console_ui.widgets_image import Image  # noqa: E402
from demo.usecases import fieldguide as fg  # noqa: E402

SIZE = (100, 30)

TWO_PICTURES = """# Two pictures

Some text before.

![first](a.png)

Text between the pictures.

```
![not a picture](inside-code.png)
```

![second](b.png)

The [other chapter](other.md#far-down) and the [top](#two-pictures).
"""

OTHER = "# Other\n\n" + "\n\n".join("Filler paragraph %d." % i for i in range(40)) + \
    "\n\n## Far down\n\nThe end, with a [link out](https://example.org/x).\n"


def _frame(app):
    return Harness(app, size=(app.cols, app.rows)).frame()


def _build(cols=SIZE[0], rows=SIZE[1]):
    app = demo.build(cols, rows, static=True, page="fieldguide")
    _frame(app)
    return app


class _Base(unittest.TestCase):
    def setUp(self):
        i18n.reset()

    def tearDown(self):
        i18n.reset()


# --------------------------------------------------------------------------- #
class SplitTests(_Base):
    def test_two_pictures_give_three_text_pieces_and_two_pictures_in_order(self):
        parts = fg.split(TWO_PICTURES)
        self.assertEqual([p[0] for p in parts], ["md", "img", "md", "img", "md"])
        self.assertEqual([p[1:] for p in parts if p[0] == "img"],
                         [("first", "a.png"), ("second", "b.png")])
        # a picture line inside fenced code stays text
        self.assertIn("inside-code.png", parts[2][1])

    def test_a_picture_inside_a_sentence_is_not_cut_out(self):
        parts = fg.split("A line with ![an icon](i.png) in it.\n")
        self.assertEqual(parts, [("md", "A line with ![an icon](i.png) in it.")])

    def test_the_view_stacks_segments_and_images_in_order(self):
        app = _build()
        page = app.pm.current
        parts = [p if p[0] == "md" else ("img", p[1], None) for p in fg.split(TWO_PICTURES)]
        page.doc.load(parts, "Two pictures")
        kinds = [type(w).__name__ for w in page.doc.pieces
                 if isinstance(w, (fg.Segment, Image))]
        self.assertEqual(kinds, ["Segment", "Image", "Segment", "Image", "Segment"])
        self.assertEqual(len(page.doc.segments()), 3)
        self.assertEqual(len(page.doc.images()), 2)
        ys = [w.y for w in page.doc.pieces]
        self.assertEqual(ys, sorted(ys))                       # one under the other
        for a, b in zip(page.doc.pieces, page.doc.pieces[1:]):
            self.assertLessEqual(a.y + a.h, b.y)                # never overlapping
        # a text piece is exactly as tall as the renderer says
        from console_ui import markdown
        seg = page.doc.segments()[0]
        self.assertEqual(seg.h, len(markdown.render(seg.text, seg.w - 1).rows))


# --------------------------------------------------------------------------- #
class ReaderTests(_Base):
    def test_first_frame_shows_the_welcome_chapter_with_a_picture(self):
        app = _build()
        page = app.pm.current
        frame = _frame(app)
        self.assertEqual(page.state["doc"], "index.md")
        self.assertIsNotNone(frame.find("Welcome to Vesper Hollow"))
        self.assertIsNotNone(frame.find("Vesper Hollow from the lower car park"))
        self.assertEqual(len(page.doc.images()), 1)
        self.assertFalse(page.doc.images()[0].error)
        self.assertIs(app.focused(), page.doc)
        self.assertEqual(_frame(app).dump(colors=True), frame.dump(colors=True))   # static

    def test_every_chapter_opens_and_its_pictures_load(self):
        app = _build()
        page = app.pm.current
        for name in fg.ORDER:
            with self.subTest(chapter=name):
                page.show(name)
                self.assertEqual(page.state["doc"], name)
                for pic in page.doc.images():
                    self.assertEqual(pic.error, "")
                    self.assertIsNotNone(pic.bitmap)
                _frame(app)

    def test_a_cross_document_link_changes_the_chapter_and_back_returns(self):
        app = _build()
        page = app.pm.current
        page.doc.scroll_row(5)
        before = page.doc.top
        self.assertTrue(page.follow("instrument.md#before-you-slew", app))
        self.assertEqual(page.state["doc"], "instrument.md")
        row = page.doc.anchor_row("before-you-slew")
        self.assertIsNotNone(row)
        self.assertEqual(page.doc.top, min(row, page.doc.max_scroll()))
        frame = _frame(app)
        self.assertIsNotNone(frame.find("The Tern 180 refractor"))
        self.assertFalse(page.back_btn.disabled)
        self.assertTrue(page.fwd_btn.disabled)
        # Back returns to the chapter and the place we left
        app._dispatch("BACKSPACE")
        self.assertEqual(page.state["doc"], "index.md")
        self.assertEqual(page.doc.top, before)
        self.assertFalse(page.fwd_btn.disabled)
        # and Forward goes there again
        self.assertTrue(page.forward(app))
        self.assertEqual(page.state["doc"], "instrument.md")

    def test_keyboard_link_marking_and_enter_follow_a_link(self):
        app = _build()
        page = app.pm.current
        for _ in range(4):
            app._dispatch("]")
        url = page.doc.marked_link()
        self.assertIsNotNone(url)
        self.assertTrue(url.endswith(".md"))
        app._dispatch("ENTER")
        self.assertEqual(page.state["doc"], url)
        self.assertEqual(len(page.history[0]), 1)

    def test_an_anchor_in_the_same_chapter_scrolls_there(self):
        app = _build()
        page = app.pm.current
        self.assertTrue(page.follow("#getting-here", app))
        self.assertEqual(page.state["doc"], "index.md")
        self.assertGreater(page.doc.top, 0)
        self.assertEqual(page.doc.top, min(page.doc.anchor_row("getting-here"),
                                           page.doc.max_scroll()))

    def test_an_outside_address_is_a_toast_not_a_chapter(self):
        app = _build()
        page = app.pm.current
        self.assertFalse(page.follow("https://example.org/vesper-hollow/book", app))
        self.assertEqual(page.state["doc"], "index.md")
        self.assertTrue(any("example.org" in t[0] for t in app._toasts))

    def test_a_click_on_a_link_follows_it(self):
        app = _build(140, 40)
        page = app.pm.current
        seg, rid, row = page.doc.links[0]
        page.doc.scroll_row(row, context=0)
        frame = _frame(app)
        from console_ui import markdown, markup
        doc = markdown.render(seg.text, seg.w - 1)
        local = row - seg.y
        text = markup.plain(doc.rows[local])
        start = [a for r, a, _b in doc.regions[local] if r == rid][0]
        x = page.doc.x + 1 + seg.x + len(text[:start])
        y = page.doc.y + 1 + row - page.doc.top
        self.assertEqual(frame.cell(x, y)[0], text[start])
        app._dispatch(("MOUSE_DOWN", x, y, 0))
        app._dispatch(("MOUSE_UP", x, y, 0))
        self.assertEqual(page.state["doc"], seg.links[int(rid)].partition("#")[0])

    def test_the_outline_lists_the_headings_and_scrolls_to_one(self):
        app = _build()
        page = app.pm.current
        texts = [n.text for n in fg._walk(page.tree.roots)]
        self.assertEqual(texts[0], "Welcome to Vesper Hollow")
        self.assertIn("Getting here", texts)
        node = [n for n in fg._walk(page.tree.roots) if n.text == "Getting here"][0]
        page._headed(node, app)
        self.assertEqual(page.doc.top, min(node.row, page.doc.max_scroll()))
        _frame(app)
        # the outline follows the scroll while it does not have the focus
        sel = page.tree.rows()[page.tree.sel][0]
        self.assertEqual(sel.text, "Getting here")

    def test_find_highlights_and_jumps_between_hits(self):
        app = _build()
        page = app.pm.current
        page._typed("dome", app)
        hits = list(page.doc.hits)
        self.assertGreater(len(hits), 2)
        self.assertEqual(page.doc.top, max(0, min(hits[0] - 2, page.doc.max_scroll())))
        app._dispatch("n")
        self.assertEqual(page.doc.hit, 1)
        frame = _frame(app)
        self.assertIsNotNone(frame.find(i18n.t("demo.fieldguide.count", n=2, total=len(hits))))
        for seg in page.doc.segments():
            self.assertIsNotNone(seg.highlight)
        page._typed("zzzz", app)
        self.assertEqual(page.doc.hits, [])
        self.assertIsNotNone(_frame(app).find(i18n.t("demo.fieldguide.nomatch")))

    def test_state_survives_a_remount(self):
        app = _build()
        page = app.pm.current
        page.open("skychart.md")
        page.doc.scroll_row(12, context=0)
        top = page.doc.top
        page.leave(app)
        app.pm.refresh()
        _frame(app)
        self.assertEqual(page.state["doc"], "skychart.md")
        self.assertEqual(page.doc.top, top)
        self.assertFalse(page.back_btn.disabled)

    def test_a_missing_folder_says_so(self):
        empty = tempfile.mkdtemp()
        try:
            old = fg.FieldGuidePage.folder
            fg.FieldGuidePage.folder = os.path.join(empty, "nowhere")
            try:
                app = _build()
                frame = _frame(app)
            finally:
                fg.FieldGuidePage.folder = old
            self.assertIsNotNone(frame.find("The field guide is missing"))
        finally:
            shutil.rmtree(empty)


# --------------------------------------------------------------------------- #
class PictureTests(_Base):
    def test_the_pictures_on_disk_are_the_ones_the_code_draws(self):
        drawn = fg.draw_pictures()
        self.assertEqual(len(drawn), 6)
        for name, bm in drawn.items():
            with self.subTest(picture=name):
                path = os.path.join(fg.ASSETS, name)
                self.assertTrue(os.path.isfile(path))
                disk = load(path)
                self.assertEqual((disk.w, disk.h), (bm.w, bm.h))
                self.assertEqual(disk.data, bm.data)

    def test_one_picture_has_transparency(self):
        moon = load(os.path.join(fg.ASSETS, "moon.png"))
        self.assertFalse(moon.opaque())
        self.assertEqual(moon.pixel(0, 0)[3], 0)

    def test_every_picture_a_chapter_names_exists(self):
        lib, names = fg.load_library(fg.ASSETS)
        self.assertEqual(names, list(fg.ORDER))
        for name in names:
            for part in fg.split(lib[name][1]):
                if part[0] == "img":
                    self.assertTrue(os.path.isfile(os.path.join(fg.ASSETS, part[2])), part)

    def test_chapter_links_point_at_chapters_and_headings_that_exist(self):
        from console_ui import markdown
        lib, names = fg.load_library(fg.ASSETS)
        slugs = {n: {markdown.slug(h[1]) for h in markdown.render(lib[n][1], 80).headings}
                 for n in names}
        for name in names:
            for url in markdown.render(lib[name][1], 80).links:
                if fg._SCHEME.match(url) or url.endswith(".png"):
                    continue
                path, _, anchor = url.partition("#")
                target = path or name
                with self.subTest(chapter=name, link=url):
                    self.assertIn(target, lib)
                    if anchor:
                        self.assertIn(anchor, slugs[target])


if __name__ == "__main__":
    unittest.main()
