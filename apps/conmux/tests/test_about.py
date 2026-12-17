"""The About box of conmux (``app.about``, from the command palette) shows
the CONMUX logo beside the library's version line. The client is built
without a server: About needs none. Headless."""
import unittest

from tests import support  # noqa: F401  (puts the repository first on sys.path)
from tests.fake_server import isolate_env

import console_ui  # noqa: E402
from console_ui import logo  # noqa: E402
from console_ui.screen import Screen  # noqa: E402
from console_ui.transport import PipeTransport  # noqa: E402

from conmux.client_app import ClientApp  # noqa: E402
from conmux.desk import DeskApp  # noqa: E402
from conmux.player_app import PlayerApp  # noqa: E402


def logo_at(scr, name, size):
    want = logo.cells(name, size)

    def cell(x, y):
        i = scr._i(x, y)
        return scr.ch[i], scr.fg[i], scr.bg[i]

    for y in range(scr.rows - len(want) + 1):
        for x in range(scr.cols - size + 1):
            if all(cell(x + c, y + r) == want[r][c]
                   for r in range(len(want)) for c in range(size)):
                return x, y
    return None


class AboutTests(unittest.TestCase):
    def test_every_conmux_app_names_the_conmux_logo(self):
        for cls in (ClientApp, DeskApp, PlayerApp):
            self.assertEqual(cls.LOGO, "CONMUX", cls.__name__)

    def test_the_about_box_shows_the_conmux_logo(self):
        isolate_env(self)
        pipe = PipeTransport(120, 36)
        app = ClientApp(transport=pipe, cfg={})
        shots = []

        def repaint():
            scr = Screen(app.cols, app.rows)
            scr.clear()
            app.overlay(scr)
            shots.append(scr)
            if len(shots) == 1:
                pipe.feed("ENTER")          # the box is up: close it
            else:
                pipe.close()                # still open: EOF ends the modal

        app.repaint = repaint
        app.about()
        self.assertEqual(len(shots), 1)
        scr = shots[0]
        self.assertIsNotNone(logo_at(scr, "CONMUX", 32))
        text = "\n".join("".join(scr.ch[scr._i(x, y)] for x in range(scr.cols))
                         for y in range(scr.rows))
        self.assertIn("console_ui v%s" % console_ui.__version__, text)


if __name__ == "__main__":
    unittest.main()
