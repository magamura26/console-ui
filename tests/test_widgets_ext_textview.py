import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from console_ui.screen import Screen, BOLD
from console_ui import widgets_ext as wx
from console_ui.widgets_ext import TextView, Spinner
from console_ui import forms


class FakeApp:
    pass


def make_lines(n):
    return [f"line {i}" for i in range(n)]


def test_pgdn_moves_top_by_h_minus_2():
    tv = TextView(0, 0, 30, 12, lines=make_lines(100), wrap=False)
    app = FakeApp()
    tv.on_key("PGDN", app)
    assert tv.top == 10


def test_end_shows_last_line():
    tv = TextView(0, 0, 30, 12, lines=make_lines(100), wrap=False)
    app = FakeApp()
    tv.on_key("END", app)
    rows = tv._rows()
    v = tv._vis()
    assert tv.top == max(0, len(rows) - v)
    last_visible_idx = tv.top + v - 1
    assert last_visible_idx == len(rows) - 1


def test_find_next_moves_top():
    lines = make_lines(50)
    lines[30] = "needle here"
    tv = TextView(0, 0, 30, 12, lines=lines, wrap=False)
    app = FakeApp()
    before = tv.top
    tv.find_next("needle")
    assert tv.top != before
    rows = tv._rows()
    assert "needle" in rows[tv.top][1]


def test_wrapped_row_cache_reused():
    lines = ["a long line that will wrap across multiple visual rows for sure"] * 5
    tv = TextView(0, 0, 20, 10, lines=lines, wrap=True)
    scr = Screen(40, 20)
    app = FakeApp()

    calls = {"n": 0}
    orig_wrap = forms._wrap

    def counting_wrap(s, width):
        calls["n"] += 1
        return orig_wrap(s, width)

    forms._wrap = counting_wrap
    try:
        tv.draw(scr, {}, app, False)
        first_count = calls["n"]
        tv.draw(scr, {}, app, False)
        second_count = calls["n"]
        assert second_count == first_count
    finally:
        forms._wrap = orig_wrap


def test_highlight_renders_hotkey_bold():
    tv = TextView(0, 0, 20, 5, lines=["hello world"], wrap=False, highlight=["world"])
    scr = Screen(40, 20)
    app = FakeApp()
    tv.draw(scr, {}, app, False)
    # content starts at (x+1, y+1) = (1,1); "hello world" -> "world" begins at col 1+6=7
    y = 1
    start_x = 1 + 6
    for k in range(5):
        x = start_x + k
        idx = y * scr.cols + x
        assert scr.fg[idx] == "hotkey", (k, scr.fg[idx])
        assert scr.at[idx] & BOLD


def test_spinner_tick_cycles_frames():
    sp = Spinner(0, 0, "loading")
    frames = set()
    for _ in range(len(wx.Spinner._FRAMES) + 2):
        frames.add(sp._frame)
        sp.tick()
    assert frames == set(range(len(wx.Spinner._FRAMES)))


def test_spinner_inactive_draw_leaves_buffer_unchanged():
    scr = Screen(20, 5)
    app = FakeApp()
    sp = Spinner(2, 2, "loading")
    sp.active = False
    before_ch, before_fg, before_bg, before_at = (
        list(scr.ch), list(scr.fg), list(scr.bg), list(scr.at)
    )
    sp.draw(scr, {}, app, False)
    assert scr.ch == before_ch
    assert scr.fg == before_fg
    assert scr.bg == before_bg
    assert scr.at == before_at
