import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from console_ui.screen import Screen, BOLD
from console_ui.widgets_ext import HighlightListBox, SearchInput


class FakeApp:
    pass


# ---------------------------------------------------------------------------
# HighlightListBox
# ---------------------------------------------------------------------------
def test_enter_fires_on_activate_with_current_index():
    activated = []
    lb = HighlightListBox(0, 0, ["a", "b", "c"], sel=1, on_activate=lambda i, app: activated.append(i))
    app = FakeApp()
    r = lb.on_key("ENTER", app)
    assert r is True
    assert activated == [1]
    assert lb.sel == 1  # ENTER does not move selection


def test_updown_still_fire_on_select_only_when_changed():
    selected = []
    lb = HighlightListBox(0, 0, ["a", "b", "c"], sel=0, on_select=lambda i, app: selected.append(i))
    app = FakeApp()
    lb.on_key("DOWN", app)
    assert lb.sel == 1
    assert selected == [1]
    # HOME when already at top: selection unchanged -> on_select should not fire again
    lb.sel = 0
    selected.clear()
    lb.on_key("HOME", app)
    assert lb.sel == 0
    assert selected == []


def test_highlighted_substring_cells_use_hotkey_bold():
    lb = HighlightListBox(0, 0, ["hello world"], w=26, h=6, highlight=["world"])
    scr = Screen(40, 20)
    app = FakeApp()
    lb.draw(scr, {}, app, False)
    # row content starts at x+2 (leading blank col at x+1); "world" begins at
    # offset 6 within "hello world"
    y = 1
    start_x = 2 + 6
    for k in range(5):
        x = start_x + k
        idx = y * scr.cols + x
        assert scr.fg[idx] == "hotkey", (k, scr.fg[idx])
        assert scr.at[idx] & BOLD


def test_highlight_is_case_insensitive():
    lb = HighlightListBox(0, 0, ["Hello WORLD"], w=26, h=6, highlight=["world"])
    scr = Screen(40, 20)
    app = FakeApp()
    lb.draw(scr, {}, app, False)
    y = 1
    start_x = 2 + 6
    for k in range(5):
        x = start_x + k
        idx = y * scr.cols + x
        assert scr.fg[idx] == "hotkey"


def test_render_callback_produces_expected_roles_per_segment():
    def render(item):
        return [("[bot]", "accent"), (" " + item, "text")]

    lb = HighlightListBox(0, 0, ["Title One"], w=40, h=6, render=render)
    scr = Screen(60, 20)
    app = FakeApp()
    lb.draw(scr, {}, app, False)
    y = 1
    # "[bot]" segment starts at x+2, role "accent"
    for k in range(len("[bot]")):
        x = 2 + k
        idx = y * scr.cols + x
        assert scr.fg[idx] == "accent"
    # second segment " Title One" starts right after, role "text"
    off = 2 + len("[bot]")
    for k in range(len(" Title One")):
        x = off + k
        idx = y * scr.cols + x
        assert scr.fg[idx] == "text"


def test_render_none_falls_back_to_str_item():
    lb = HighlightListBox(0, 0, [42, 7], w=26, h=6)
    scr = Screen(40, 20)
    app = FakeApp()
    lb.draw(scr, {}, app, False)
    y = 1
    idx = y * scr.cols + 2
    assert scr.ch[idx] == "4"
    assert scr.ch[idx + 1] == "2"


# ---------------------------------------------------------------------------
# SearchInput
# ---------------------------------------------------------------------------
def test_typing_fires_on_change_with_new_value():
    changes = []
    si = SearchInput(0, 0, on_change=lambda v, app: changes.append(v))
    app = FakeApp()
    r = si.on_key("a", app)
    assert r is True
    assert si.value == "a"
    assert changes == ["a"]


def test_left_does_not_fire_on_change():
    changes = []
    si = SearchInput(0, 0, value="ab", on_change=lambda v, app: changes.append(v))
    si.caret = 2
    app = FakeApp()
    si.on_key("LEFT", app)
    assert changes == []


def test_enter_fires_on_submit_with_current_value_and_returns_true():
    submits = []
    si = SearchInput(0, 0, value="query", on_submit=lambda v, app: submits.append(v))
    app = FakeApp()
    r = si.on_key("ENTER", app)
    assert r is True
    assert submits == ["query"]


def test_enter_does_not_fire_on_change():
    changes = []
    si = SearchInput(0, 0, value="query", on_change=lambda v, app: changes.append(v),
                      on_submit=lambda v, app: None)
    app = FakeApp()
    si.on_key("ENTER", app)
    assert changes == []
