"""
The kanban page: a mouse drag from column one to column two moves the card
and updates both counts, a drop outside the board puts the card back, the
keys select and move cards, Enter / n / Delete go through ``input_box`` and
``confirm``, a double click edits, and the WIP limit colours the count.

Headless: nothing reaches a terminal. Mouse events go through
``app._dispatch`` as the terminal would deliver them; ``input_box`` and
``confirm`` are replaced on the app, so no modal loop runs.
"""
import os
import sys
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
import demo_pagecheck as check  # noqa: E402
from console_ui import i18n  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from demo.usecases import kanban  # noqa: E402

SIZE = (100, 30)


def _build(cols=SIZE[0], rows=SIZE[1]):
    app = demo.build(cols, rows, static=True, page="kanban")
    page = app.pm.current
    _frame(app)                                     # lay the board out
    return app, page


def _frame(app):
    return Harness(app, size=(app.cols, app.rows)).frame()


def _card_xy(board, c, i, dx=4, dy=1):
    """Screen cell inside card ``i`` of column ``c``."""
    x, _cw = board.spans()[c]
    return board.x + x + dx, board.y + kanban.HEAD_H + (i - board.tops()[c]) * kanban.CARD_H + dy


def _ids(page, c):
    return [card["id"] for card in page.state["columns"][c]["cards"]]


def _drag(app, start, path):
    app._dispatch(("MOUSE_DOWN", start[0], start[1], 0))
    for x, y in path:
        app._dispatch(("MOUSE_DRAG", x, y))
    app._dispatch(("MOUSE_UP", path[-1][0], path[-1][1]))


class _Base(unittest.TestCase):
    def setUp(self):
        i18n.reset()
        self._env = os.environ.pop("CONUI_LANG", None)

    def tearDown(self):
        i18n.reset()
        if self._env is not None:
            os.environ["CONUI_LANG"] = self._env


# --------------------------------------------------------------------------- #
class MouseTests(_Base):
    def test_a_drag_from_column_one_to_two_moves_the_card_and_both_counts(self):
        app, page = _build()
        board = page.board
        first = _ids(page, 0)[0]
        n0, n1 = len(_ids(page, 0)), len(_ids(page, 1))
        start = _card_xy(board, 0, 0)
        mid = _card_xy(board, 0, 0, dx=20, dy=3)
        end = _card_xy(board, 1, 1, dy=0)
        app._dispatch(("MOUSE_DOWN", start[0], start[1], 0))
        app._dispatch(("MOUSE_DRAG", mid[0], mid[1]))
        app._dispatch(("MOUSE_DRAG", end[0], end[1]))
        frame = _frame(app)                          # the ghost is on screen
        self.assertIsNotNone(frame.find(i18n.t("demo.kanban.ghost")))
        self.assertIsNotNone(board.drag)
        app._dispatch(("MOUSE_UP", end[0], end[1]))
        self.assertIsNone(board.drag)
        self.assertNotIn(first, _ids(page, 0))
        self.assertIn(first, _ids(page, 1))
        self.assertEqual(len(_ids(page, 0)), n0 - 1)
        self.assertEqual(len(_ids(page, 1)), n1 + 1)
        self.assertEqual(board.sel[0], 1)
        frame = _frame(app)
        self.assertEqual(board.badges[0].text_, str(n0 - 1))
        self.assertEqual(board.badges[1].text_, "%d/3" % (n1 + 1))
        self.assertIsNotNone(frame.find("%d/3" % (n1 + 1)))
        self.assertEqual(board.badges[1].role, "danger")  # over the WIP limit of 3

    def test_a_drop_outside_the_board_puts_the_card_back(self):
        app, page = _build()
        board = page.board
        before = [list(_ids(page, c)) for c in range(4)]
        start = _card_xy(board, 0, 1)
        _drag(app, start, [(start[0] + 30, start[1] + 2), (start[0] + 30, 0)])
        self.assertEqual([_ids(page, c) for c in range(4)], before)
        self.assertIsNone(board.drag)
        _drag(app, start, [(start[0] + 30, start[1] + 2), (start[0] + 10, app.rows - 1)])
        self.assertEqual([_ids(page, c) for c in range(4)], before)
        self.assertIn(i18n.t("demo.kanban.note.back"), page.state["note"])

    def test_a_drag_inside_a_column_reorders_it(self):
        app, page = _build()
        board = page.board
        ids = _ids(page, 0)
        start = _card_xy(board, 0, 0)
        end = _card_xy(board, 0, 3, dy=0)
        _drag(app, start, [(start[0], start[1] + 4), end])
        self.assertEqual(_ids(page, 0), ids[1:3] + [ids[0]] + ids[3:])

    def test_a_click_selects_without_moving(self):
        app, page = _build()
        board = page.board
        before = [list(_ids(page, c)) for c in range(4)]
        x, y = _card_xy(board, 2, 1)
        app._dispatch(("MOUSE_DOWN", x, y, 0))
        app._dispatch(("MOUSE_UP", x, y))
        self.assertEqual(board.sel, (2, 1))
        self.assertEqual([_ids(page, c) for c in range(4)], before)

    def test_a_double_click_edits_the_title(self):
        app, page = _build()
        board = page.board
        asked = []
        app.input_box = lambda title, prompt, value="", masked=False: (
            asked.append(value) or "Renamed by a double click")
        x, y = _card_xy(board, 3, 0)
        for _ in range(2):
            app._dispatch(("MOUSE_DOWN", x, y, 0))
            app._dispatch(("MOUSE_UP", x, y))
        self.assertEqual(len(asked), 1)
        self.assertEqual(page.state["columns"][3]["cards"][0]["title"],
                         "Renamed by a double click")


# --------------------------------------------------------------------------- #
class KeyTests(_Base):
    def test_arrows_select_and_shift_arrows_move(self):
        app, page = _build()
        board = page.board
        self.assertIs(app.focused(), board)
        self.assertEqual(board.sel, (1, 0))
        app._dispatch("LEFT")
        app._dispatch("DOWN")
        self.assertEqual(board.sel, (0, 1))
        card = board.selected()["id"]
        app._dispatch("SHIFT_RIGHT")
        self.assertEqual(board.sel[0], 1)
        self.assertIn(card, _ids(page, 1))
        app._dispatch(">")
        self.assertIn(card, _ids(page, 2))
        app._dispatch("SHIFT_UP")
        self.assertEqual(_ids(page, 2)[0], card)
        app._dispatch("]")
        self.assertEqual(_ids(page, 2)[1], card)
        app._dispatch("<")
        self.assertIn(card, _ids(page, 1))

    def test_enter_n_and_delete_use_the_dialogs(self):
        app, page = _build()
        board = page.board
        app.input_box = lambda title, prompt, value="", masked=False: "Ship the release"
        app._dispatch("ENTER")
        self.assertEqual(board.selected()["title"], "Ship the release")
        app.input_box = lambda title, prompt, value="", masked=False: "A brand new card"
        n = len(_ids(page, 1))
        app._dispatch("n")
        self.assertEqual(len(_ids(page, 1)), n + 1)
        self.assertEqual(board.selected()["title"], "A brand new card")
        app.input_box = lambda title, prompt, value="", masked=False: None    # cancelled
        app._dispatch("n")
        self.assertEqual(len(_ids(page, 1)), n + 1)
        app.confirm = lambda title, text, **kw: False
        app._dispatch("DELETE")
        self.assertEqual(len(_ids(page, 1)), n + 1)
        app.confirm = lambda title, text, **kw: True
        app._dispatch("DELETE")
        self.assertEqual(len(_ids(page, 1)), n)
        self.assertNotIn("A brand new card", [c["title"] for c in page.state["columns"][1]["cards"]])

    def test_the_wip_limit_colours_the_count(self):
        app, page = _build()
        board = page.board
        _frame(app)
        self.assertEqual(board.badges[1].role, "warning")       # 3 of 3
        self.assertEqual(board.badges[2].role, "warning")       # 2 of 2
        app._dispatch("RIGHT")                                   # to Review
        app._dispatch("SHIFT_RIGHT")                             # one to Done
        _frame(app)
        self.assertEqual(board.badges[2].role, "textMuted")      # 1 of 2
        for _ in range(3):                                       # Done -> Backlog
            app._dispatch("LEFT")
        self.assertEqual(board.sel[0], 0)
        app._dispatch("SHIFT_RIGHT")                             # Backlog -> In progress
        _frame(app)
        self.assertEqual(board.badges[1].role, "danger")         # 4 of 3


# --------------------------------------------------------------------------- #
class StateTests(_Base):
    def test_the_board_survives_a_remount(self):
        app, page = _build()
        app._dispatch("SHIFT_RIGHT")
        cols = [list(_ids(page, c)) for c in range(4)]
        sel = page.board.sel
        app.pm.refresh()
        _frame(app)
        self.assertEqual([_ids(page, c) for c in range(4)], cols)
        self.assertEqual(page.board.sel, sel)

    def test_it_fits_at_every_size(self):
        for size in ((140, 40), (100, 30), (80, 24)):
            with self.subTest(size=size):
                app, page = _build(*size)
                self.assertEqual(check.bounds_problems(app), [])


if __name__ == "__main__":
    unittest.main()
