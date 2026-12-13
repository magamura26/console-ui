"""The data contract between ``console_ui.vt`` and
``console_ui.cellcodec``: both were built at the same time from one table of
literals. They must agree, and an emulator's rows must pass through the
codec into a mirror unchanged."""
import os
import subprocess
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from console_ui import cellcodec, vt  # noqa: E402

NAMES = ("COLOR_DEFAULT COLOR_INDEX COLOR_RGB COLOR_TAG BOLD UNDERLINE ITALIC "
         "REVERSE DIM BLINK STRIKE HIDDEN UNDERLINE2 UNDERCURL OVERLINE "
         "SCREEN_ATTRS DEFAULT_STYLE MAX_COLS MAX_CELLS MAX_STYLES MAX_LINKS "
         "MAX_URL").split()


class Contract(unittest.TestCase):
    def test_constants_agree(self):
        for name in NAMES:
            self.assertEqual(getattr(vt, name), getattr(cellcodec, name), name)
        self.assertEqual(vt.MAX_ROWS, cellcodec.MAX_HEIGHT)

    def test_rows_travel_through_the_codec(self):
        t = vt.Vt(40, 6)
        t.feed(b"plain \x1b[1;31mbold red\x1b[0m \x1b[38;2;1;2;3mrgb\x1b[0m\r\n"
               b"\x1b]8;;http://example.org/\x1b\\link\x1b]8;;\x1b\\ "
               b"\xe6\xbc\xa2\xe5\xad\x97 wide\r\n")
        x, y, visible, shape = t.cursor()
        frame = cellcodec.encode_frame(
            rows=[(yy, row) for yy, row in t.rows_since(-1)],
            epoch=t.epoch, gen=t.gen, top=t.top, full=True, size=(40, 6),
            cursor=(x, y, visible, shape),
            styles=t.styles_since(1), links=t.links_since(1))
        m = cellcodec.Mirror()
        m.apply(frame)
        self.assertEqual((m.cols, m.height, m.top, m.gen), (40, 6, t.top, t.gen))
        self.assertEqual(list(m.styles), list(t.styles))
        self.assertEqual(list(m.links), list(t.links))
        for yy, row in t.rows_since(-1):
            self.assertEqual(m.rows[yy][0], row[0][:40], yy)
            self.assertEqual(list(m.rows[yy][1]), list(row[1][:40]), yy)

    def test_headless_import(self):
        code = ("import sys, console_ui.vt, console_ui.cellcodec, console_ui.keyenc, "
                "console_ui.ptyproc\n"
                "bad = [m for m in ('app', 'widgets', 'menus', 'forms', 'themes', 'i18n', "
                "'transport', 'keyboard') if 'console_ui.' + m in sys.modules]\n"
                "print(','.join(bad))")
        out = subprocess.run([sys.executable, "-c", code], cwd=REPO,
                             stdout=subprocess.PIPE, universal_newlines=True, check=True)
        self.assertEqual(out.stdout.strip(), "")


if __name__ == "__main__":
    unittest.main()
