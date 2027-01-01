"""The About box of conmux (``app.about``, from the command palette) shows
the CONMUX logo beside the rows of ``common_ui.about_lines``. The client is
built without a server: About needs none. Headless."""
import os
import unittest
from unittest import mock

from tests import support  # noqa: F401  (puts the repository first on sys.path)
from tests.fake_server import isolate_env

import conmux  # noqa: E402
import console_ui  # noqa: E402
from console_ui import logo  # noqa: E402
from console_ui.screen import Screen  # noqa: E402
from console_ui.transport import PipeTransport  # noqa: E402

from conmux.client_app import ClientApp  # noqa: E402
from conmux.desk import DeskApp  # noqa: E402
from conmux.player_app import PlayerApp  # noqa: E402


def picture_at(scr, app, name):
    """Where the picture of logo ``name`` is on ``scr``, drawn with quarter
    blocks in its largest room, or None."""
    from console_ui.themes import part
    from console_ui.widgets_image import Image
    cols, rows = 50, 23
    want = Screen(cols, rows)
    Image(0, 0, cols, rows, source=logo.picture(name, 256), mode="quad",
          bg=part(app.palette, "dialog", "bg")).draw(want, app.palette, app, False)

    def row(s, x, y):
        i = s._i(x, y)
        return s.ch[i:i + cols], s.fg[i:i + cols], s.bg[i:i + cols]

    for y in range(scr.rows - rows + 1):
        for x in range(scr.cols - cols + 1):
            if all(row(scr, x, y + r) == row(want, 0, r) for r in range(rows)):
                return x, y
    return None


class AboutTests(unittest.TestCase):
    def test_every_conmux_app_names_the_conmux_logo(self):
        for cls in (ClientApp, DeskApp, PlayerApp):
            self.assertEqual((cls.LOGO, cls.LOGO_PICTURE), ("CONMUX", True), cls.__name__)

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
        with mock.patch.dict(os.environ, CONUI_GRAPHICS="cells"):
            app.about()
        self.assertEqual(len(shots), 1)
        scr = shots[0]
        self.assertIsNotNone(picture_at(scr, app, "CONMUX"))
        text = "\n".join("".join(scr.ch[scr._i(x, y)] for x in range(scr.cols))
                         for y in range(scr.rows))
        lines = app.about_lines()
        self.assertEqual(lines[:3], [
            "The Console UI Terminal Multiplexer", "ConMUX:      v%s" % conmux.__version__,
            "Console UI:  v%s" % console_ui.__version__])
        self.assertEqual(" ".join(line[13:] for line in lines[3:-1]), app.core_text())
        self.assertEqual(lines[-1], "(c) 2026 by dprezzz of DEF IT")
        for line in lines:
            self.assertIn(line, text)
        self.assertEqual(DeskApp.about_lines(app), lines)
        self.assertEqual(PlayerApp.about_lines(app), lines)

    def test_the_system_menu_of_the_client_is_first(self):
        isolate_env(self)
        app = ClientApp(transport=PipeTransport(120, 36), cfg={})
        app.build_menubar()
        label, items = app.menus()[0]
        self.assertEqual(label, app.SYSTEM_MENU_LABEL)
        items = [it for it in items if not it.get("sep")]
        self.assertEqual([it["action_id"] for it in items], [
            "app.help", "app.theme", "app.language", "app.fps", "app.uncapped", "app.about",
            "app.quit"])
        ran = []
        app.run_command = ran.append
        items[-1]["action"](app)
        self.assertEqual(ran, ["detach"])


if __name__ == "__main__":
    unittest.main()
