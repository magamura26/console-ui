"""
Paint-identity guard for the list-like widgets.

The draw paths of Table/DataTable/ListBox/... were restructured for speed
(fewer redundant paints, rows composed as runs). These tests pin the exact
cell contents (ch/fg/bg/at of every cell of a 140x70 Screen) for a set of
widget states to SHA-1 digests recorded from the implementation *before* the
restructuring, so any change to what ends up on screen is caught.

Regenerate the digests only when the on-screen result is meant to change:

    CONUI_GOLDEN_DUMP=1 python3 tests/test_conui_paint_identity.py

prints the ``GOLDEN`` table for the current implementation.
"""
import hashlib
import os
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui.screen import Screen  # noqa: E402
from console_ui.themes import THEMES  # noqa: E402
from console_ui import widgets as W  # noqa: E402
from console_ui import widgets_data as WD  # noqa: E402
from console_ui import widgets_ext as WE  # noqa: E402
from console_ui import widgets_input as WI  # noqa: E402
from console_ui import forms as F  # noqa: E402

PAL = dict(THEMES["syard"])     # the roles only: the digests predate the theme parts
COLS, ROWS = 140, 70


class FakeApp:
    def __init__(self, zebra=True):
        self.zebra = zebra

    def focused(self):
        return None


def cells_hash(scr):
    h = hashlib.sha1()
    for lst in (scr.ch, scr.fg, scr.bg, scr.at):
        h.update(repr(lst).encode("utf-8"))
    return h.hexdigest()


def _cols(n=8, cw=15):
    return [{"title": "Column %d" % i, "w": cw,
             "align": "right" if i % 3 == 0 else None,
             "role": ("accent" if i == 1 else None)} if i == 1 else
            {"title": "Column %d" % i, "w": cw,
             "align": "right" if i % 3 == 0 else None}
            for i in range(n)]


def _rows(n=200, ncols=8):
    return [[("row%03d-c%d" % (r, c)) if c % 2 else r * 100 + c
             for c in range(ncols)] for r in range(n)]


def _wide_rows(n=40, ncols=8):
    out = []
    for r in range(n):
        row = []
        for c in range(ncols):
            if c == 0:
                row.append("日本語テキスト%d" % r)
            elif c == 1:
                row.append("a very long cell value that must be clipped %d" % r)
            elif c == 2:
                row.append(None)
            elif c == 3:
                row.append("é%d" % r)
            else:
                row.append(r * 10 + c)
        out.append(row)
    return out


def _lines(n=200):
    return [("para %d " % i) + "lorem ipsum dolor sit amet " * (1 + i % 9)
            for i in range(n)]


class _Node:
    def __init__(self, name, children=()):
        self.name = name
        self.children = list(children)

    def __str__(self):
        return self.name


def _tree_roots():
    return [_Node("root%d" % i, [_Node("child%d_%d" % (i, j),
                                       [_Node("leaf%d_%d_%d" % (i, j, k))
                                        for k in range(3)])
                                 for j in range(4)]) for i in range(12)]


# Every scenario returns (widget, focused, app). Draw happens on a fresh
# Screen(140, 70) so the digest covers the untouched cells too.
def _table(**kw):
    rows = kw.pop("rows", None)
    t = W.Table(2, 2, kw.pop("cols", _cols()), _rows() if rows is None else rows,
                w=kw.pop("w", 136), h=kw.pop("h", 64), **kw)
    return t


def _dt(**kw):
    rows = kw.pop("rows", None)
    return W.DataTable(2, 2, kw.pop("cols", _cols()),
                       _rows() if rows is None else rows,
                       w=kw.pop("w", 136), h=kw.pop("h", 64), **kw)


def s_table_basic():
    return _table(), True, FakeApp()


def s_table_sel_scrolled():
    t = _table()
    t.sel = 90
    return t, True, FakeApp()


def s_table_unfocused_nozebra():
    t = _table()
    t.sel = 3
    return t, False, FakeApp(zebra=False)


def s_table_sorted_desc():
    t = _table()
    t.sort_by(2)
    t.sort_by(2)
    t.sel = 7
    return t, True, FakeApp()


def s_table_empty():
    return _table(rows=[]), True, FakeApp()


def s_table_short():
    return _table(rows=_rows(5)), True, FakeApp()


def s_table_wide_and_long():
    t = _table(rows=_wide_rows())
    t.sel = 2
    return t, True, FakeApp()


def s_table_border_header():
    t = _table(header="border")
    t.sort_by(0)
    return t, True, FakeApp()


def s_table_rule_footer():
    t = _table(footer="200 rows")
    t.frame = "rule"
    return t, True, FakeApp()


def s_table_none_footer_callable():
    t = _table(footer=lambda tb: "%d rows" % len(tb.rows))
    t.frame = "none"
    t.sel = 70
    return t, False, FakeApp()


def s_table_none_border_header():
    t = _table(header="border")
    t.frame = "none"
    return t, True, FakeApp()


def s_table_nosep():
    t = _table(separators=False)
    t.sel = 1
    return t, True, FakeApp()


def s_table_overflow_cols():
    # Columns wider than the widget: a plain Table bleeds past its frame.
    return _table(cols=_cols(8, 30), w=60, h=20), True, FakeApp()


def s_table_small():
    return _table(w=30, h=6, rows=_rows(3, 3), cols=_cols(3, 6)), True, FakeApp()


def s_dt_basic():
    return _dt(), True, FakeApp()


def s_dt_coloff():
    d = _dt(w=70)
    d.col_off = 2
    d.sel = 10
    return d, True, FakeApp()


def s_dt_narrow_clipped():
    d = _dt(w=50, h=20)
    d.sel = 25
    return d, False, FakeApp()


def s_dt_empty():
    return _dt(rows=[]), True, FakeApp()


def s_dt_wide_rows_rule():
    d = _dt(rows=_wide_rows(), header="border", footer="x")
    d.frame = "rule"
    return d, True, FakeApp()


def s_listbox_basic():
    return W.ListBox(2, 2, ["item %d" % i for i in range(50)], w=40, h=20), True, FakeApp()


def s_listbox_scrolled():
    lb = W.ListBox(2, 2, ["item %d" % i for i in range(300)], w=60, h=66)
    lb.sel = 150
    return lb, False, FakeApp()


def s_listbox_empty():
    return W.ListBox(2, 2, [], w=30, h=8), True, FakeApp()


def s_listbox_short_wide():
    items = ["日本語のアイテム %d" % i for i in range(3)] + ["x" * 80, "é"]
    return W.ListBox(2, 2, items, w=30, h=12), True, FakeApp()


def s_listbox_rule():
    lb = W.ListBox(2, 2, ["item %d" % i for i in range(30)], w=30, h=10)
    lb.frame = "rule"
    lb.sel = 20
    return lb, True, FakeApp()


def s_listbox_none():
    lb = W.ListBox(2, 2, ["item %d" % i for i in range(5)], w=30, h=10)
    lb.frame = "none"
    return lb, False, FakeApp()


def s_hlist_basic():
    hl = WE.HighlightListBox(2, 2, ["alpha beta %d" % i for i in range(40)],
                             w=40, h=20, highlight=["beta"])
    hl.sel = 5
    return hl, True, FakeApp()


def s_hlist_render():
    def render(item):
        return [("[tag] ", "accent"), (str(item), "text")]
    hl = WE.HighlightListBox(2, 2, ["x%d" % i for i in range(10)], w=24, h=8,
                             render=render, highlight=["x1"])
    return hl, True, FakeApp()


def s_checklist_basic():
    cl = WI.CheckList(2, 2, ["opt %d" % i for i in range(30)], checked={1, 3, 5},
                      w=30, h=12)
    cl.sel = 20
    return cl, True, FakeApp()


def s_checklist_empty():
    return WI.CheckList(2, 2, [], w=20, h=5), True, FakeApp()


def s_tree_expanded():
    tr = WD.Tree(2, 2, 50, 60, _tree_roots())
    for r in tr.roots:
        tr.expand_all(r)
    tr.sel = 33
    return tr, True, FakeApp()


def s_tree_collapsed_short():
    return WD.Tree(2, 2, 30, 20, _tree_roots()[:3]), False, FakeApp()


def s_tree_empty():
    return WD.Tree(2, 2, 30, 6, []), True, FakeApp()


def s_propgrid_basic():
    items = [("key%d" % i, i, "int") for i in range(20)]
    items += [("flag", True, "bool"), ("mode", "b", "enum:a|b|c"), ("name", "zed", "text")]
    pg = WD.PropertyGrid(2, 2, 40, 10, items)
    pg.sel = 15
    return pg, True, FakeApp()


def s_propgrid_editing():
    pg = WD.PropertyGrid(2, 2, 40, 10, [("name", "value", "text"), ("n", 3, "int")])
    pg.activate(FakeApp())
    pg._caret = 2
    return pg, True, FakeApp()


def s_propgrid_empty():
    return WD.PropertyGrid(2, 2, 40, 6, []), True, FakeApp()


def s_textview_wrap_highlight():
    tv = WE.TextView(2, 2, 100, 60, lines=_lines(), title="Doc", highlight=["ipsum"])
    tv.top = 40
    return tv, True, FakeApp()


def s_textview_nowrap_hscroll():
    tv = WE.TextView(2, 2, 60, 20, lines=_lines(50), wrap=False)
    tv.hscroll = 16
    return tv, False, FakeApp()


def s_textview_empty_rule():
    tv = WE.TextView(2, 2, 40, 8, lines=[], title="t")
    tv.frame = "rule"
    return tv, True, FakeApp()


def s_textview_wide():
    tv = WE.TextView(2, 2, 30, 8, lines=["日本語 テキスト " * 4, "é " * 20])
    return tv, True, FakeApp()


def s_statuslog_many():
    sl = F.StatusLog(2, 2, 100, 40)
    for i in range(200):
        sl.append(("info", "ok", "warn", "error")[i % 4],
                  ("line %d " % i) + "lorem ipsum dolor sit amet " * (i % 7))
    return sl, False, FakeApp()


def s_statuslog_empty():
    return F.StatusLog(2, 2, 40, 8), False, FakeApp()


def s_statuslog_rule_scrolled():
    sl = F.StatusLog(2, 2, 60, 12, focusable=True)
    sl.frame = "rule"
    for i in range(30):
        sl.append("info", "日本語 %d " % i + "word " * 20)
    sl.top = 5
    return sl, True, FakeApp()


def s_textarea_wrap():
    ta = WI.TextArea(2, 2, 100, 60, text="\n".join(_lines(100)))
    ta.row, ta.col = 50, 10
    return ta, True, FakeApp()


def s_textarea_nowrap():
    ta = WI.TextArea(2, 2, 60, 20, text="\n".join(_lines(50)), wrap=False)
    ta.row, ta.col = 10, 80
    return ta, True, FakeApp()


def s_hexview_basic():
    return WD.HexView(2, 2, 90, 66, bytes(range(256)) * 20), True, FakeApp()


def s_hexview_scrolled_narrow():
    hv = WD.HexView(2, 2, 30, 10, bytes(range(256)))
    hv.top = 7
    return hv, False, FakeApp()


def s_hexview_empty():
    return WD.HexView(2, 2, 60, 6, b""), True, FakeApp()


# ---- one-row field widgets (shared chrome refactor guard) ------------------
def s_field_textinput():
    ti = W.TextInput(2, 2, 20, value="hello world, this is long text")
    ti.caret = 5
    return ti, True, FakeApp()


def s_field_textinput_label_unfocused():
    return W.TextInput(2, 2, 24, value="v", placeholder="ph", label="Host"), False, FakeApp()


def s_field_textinput_placeholder():
    return W.TextInput(2, 2, 12, value="", placeholder="type here please"), False, FakeApp()


def s_field_password():
    return WI.PasswordInput(2, 2, 14, value="secret"), True, FakeApp()


def s_field_masked():
    mi = WI.MaskedInput(2, 2, mask="999.999.999.999", value="192.168.0.1")
    mi.caret = 4
    return mi, True, FakeApp()


def s_field_masked_unfocused():
    return WI.MaskedInput(2, 2, mask="AA-99", value="ab"), False, FakeApp()


def s_field_combobox():
    cb = WI.ComboBox(2, 2, 16, options=["alpha", "beta"], value="alphabet soup is long")
    cb.caret = 3
    return cb, True, FakeApp()


def s_field_combobox_unfocused():
    return WI.ComboBox(2, 2, 16, options=["alpha"], value="al"), False, FakeApp()


def s_field_spinbox():
    return WI.SpinBox(2, 2, 10, value=42), True, FakeApp()


def s_field_spinbox_unfocused():
    return WI.SpinBox(2, 2, 10, value=-7, fmt="{:>5}"), False, FakeApp()


def s_field_timepicker():
    import datetime
    tp = WI.TimePicker(2, 2, value=datetime.time(13, 45, 7), seconds=True)
    tp.seg = 1
    return tp, True, FakeApp()


def s_field_timepicker_unfocused():
    return WI.TimePicker(2, 2), False, FakeApp()


def s_field_select():
    return W.Select(2, 2, ["one", "two"], 1, w=12), True, FakeApp()


def s_field_select_unfocused():
    return W.Select(2, 2, ["one", "two"], 0, w=8), False, FakeApp()


def s_field_datepicker():
    import datetime
    return W.DatePicker(2, 2, 14, date=datetime.date(2026, 10, 5)), True, FakeApp()


def s_field_datepicker_empty():
    return W.DatePicker(2, 2, 14), False, FakeApp()


def s_field_searchinput():
    return WE.SearchInput(2, 2, 18, value="abc"), True, FakeApp()


def s_field_tiny():
    return W.TextInput(2, 2, 2, value="xy"), True, FakeApp()


SCENARIOS = {name[2:]: fn for name, fn in sorted(globals().items())
             if name.startswith("s_") and callable(fn)}

# sha1 of (ch, fg, bg, at) of a fresh 140x70 Screen after one draw().
GOLDEN = {
    'checklist_basic': 'ae26b77aac409091c2e356545ddf831839297a34',
    'checklist_empty': '67cfef87dbdf852e2234ada06ea009d743c2f71d',
    'dt_basic': '366eac1a483652a8c376211f0c7a14d9b6a8c504',
    'dt_coloff': '48d26d9bdbbd571c5d58b5ee5f63e324cb311b45',
    'dt_empty': '26176e0a992fa65199a02b722ca9c53b6230e29f',
    'dt_narrow_clipped': '18bb941229b083a2a9dcf222b466a813eda438c3',
    'dt_wide_rows_rule': 'c7b1e373da4ed4384703377644086eeb5013b6ce',
    'field_combobox': '07bd56d6299e60224df1f60f949aae82e4012d2e',
    'field_combobox_unfocused': 'dddf32bc4fa655769e9d4519158d54cf5604cc56',
    'field_datepicker': '6973caa3882e11d15d086f90f884ae30df04219a',
    'field_datepicker_empty': '493bbea884e3a310b0689fdeff02ce846a8445d9',
    'field_masked': '31ee7df0132418d1548f1ca452c56dadf7357bb0',
    'field_masked_unfocused': 'f2d2f3c1d2949b13c6ce0d230914d3c2660a5e57',
    'field_password': '2d23def8e24ac77501ee1dbdf6931cace2700f75',
    'field_searchinput': '0de613b5b56e13ebdd0f860c7cd897a069449a2d',
    'field_select': '817a38ce2b169d49fd8b3d53cb2bc4e42e8c91a4',
    'field_select_unfocused': '4409a88ba111f36c652407de9d3e157cfd6a18e7',
    'field_spinbox': 'a56c24c75722144f5a750e46239a6922cf972c09',
    'field_spinbox_unfocused': 'df629c4c5c1dd3931f675b8254c1230adbcecdc4',
    'field_textinput': '8b6ec60c00308bb07019dec9c52d999d6939bfd4',
    'field_textinput_label_unfocused': 'd54888b1cecbe2bcd9a300b7d2bfc396e1e73044',
    'field_textinput_placeholder': 'd8ee2e800e9e967ce5ab153117f95f911c3fc146',
    'field_timepicker': '7661fe3a395771fc04387f657996264a648f0d12',
    'field_timepicker_unfocused': '195388e68311274f5bc29946b9b24c9be66287e1',
    'field_tiny': '6fa90256836694483a6df246ea685ff5b4bb0d0b',
    'hexview_basic': 'fda4c8907aa2cadd31023e6b0f209208dd77e171',
    'hexview_empty': '4093ebcd426cfec7b822361122b17163961c9020',
    'hexview_scrolled_narrow': '4deef3c3c551d65a6bfa59f5fc34449dca02925c',
    'hlist_basic': '77328207570f3fc00e009a3f3a4fb135b6820619',
    'hlist_render': 'b1b27ba92a0ec6b970c54f00afcc8cb041e2e49c',
    'listbox_basic': 'f48cc115d123e1d498d94234a5aacf15554a53e5',
    'listbox_empty': '6f8d5b38c2059677eadfbb17f02215e0ee65c586',
    'listbox_none': '84da0754ac552035799dea8856dc5e042585a25e',
    'listbox_rule': '7412a56ec85dfce9be21691a4a7383ac6561d911',
    'listbox_scrolled': '0580a05a74f94d88d41ea5fc37afcc7e7e9f20bb',
    'listbox_short_wide': 'dd89f04ec24c47c6c7a87e2b5d45d74107454a47',
    'propgrid_basic': 'cffedb77bde5baa084b8b194c1b9a53154801ea5',
    'propgrid_editing': '32aaf82f37e1591d9f4a617d4c2610769d514bd1',
    'propgrid_empty': '88989d7b2a6cf642dfd5b6f81bcf4f5f880938dc',
    'statuslog_empty': '0c3f12b762906a2d7b706a34d32f545b75e6a59e',
    'statuslog_many': '12b2b4c172fa6d83862cfa5ac529b35a946cd735',
    'statuslog_rule_scrolled': '003c4084b4ca06d34ad9087f094615cf496391f5',
    'table_basic': '366eac1a483652a8c376211f0c7a14d9b6a8c504',
    'table_border_header': '2739cc4022c67508a248c73b522ab84bd7bf504c',
    'table_empty': '26176e0a992fa65199a02b722ca9c53b6230e29f',
    'table_none_border_header': '3552487f3fa7d0258e70425512e158bd87c470d9',
    'table_none_footer_callable': 'db0ce5235dbdd90b47d0775864f64e7c02905eed',
    'table_nosep': '6bf92d4600ba7c87172d802c7361b92c0bb6e05c',
    'table_overflow_cols': '340c94eb08d3b31180f30c157c0c747e194e90a4',
    'table_rule_footer': '41aca7cbd52fae8195c4e88f4e29991a3453202e',
    'table_sel_scrolled': 'fb08880f5b8ce348ac8109e2bfed26c31a949652',
    'table_short': 'a23a58079e18c13b31c032b59960183e104103b9',
    'table_small': 'b3ac270d11a5039f6e893d6bae504081503c8a9a',
    'table_sorted_desc': '8882d6bb72d60d2d434602749f0ed5c5f7aae60b',
    'table_unfocused_nozebra': 'fcdf74c77431ff633e37822db56ad0e8e9e3e960',
    'table_wide_and_long': '58cf2f7224be0c984c0635784b8af2b67fc778da',
    'textarea_nowrap': '503334bc3dc1d59bf1213457033b4e9f0ac106c4',
    'textarea_wrap': '4d12669aab36bfd68d29e8387e69888b771c7dcb',
    'textview_empty_rule': '1243c40307a92a44c83aec2a85305171aed0e397',
    'textview_nowrap_hscroll': 'dee3664735d33cdcce4cc52ec7b8728d2d8c937c',
    'textview_wide': '9a53aaa1cf40b16ef6732233b001230e2f129b64',
    'textview_wrap_highlight': 'bcf95eb886bb94fd149c685801fe3eaf8c295fcd',
    'tree_collapsed_short': 'd2395b4b6e153064f4814e35e720ef52dd791cf1',
    'tree_empty': 'a6f6e4829f1d1d9f8132f5910d1ccbc7c165e232',
    'tree_expanded': 'cb14ed6327eb2aeb1224bab8f3e59429c01eef4d',
}


def paint(name):
    widget, focused, app = SCENARIOS[name]()
    scr = Screen(COLS, ROWS)
    widget.draw(scr, PAL, app, focused)
    return scr


class TestPaintIdentity(unittest.TestCase):
    def test_every_scenario_has_a_digest(self):
        self.assertEqual(sorted(SCENARIOS), sorted(GOLDEN))

    def test_cells_identical(self):
        for name in sorted(SCENARIOS):
            with self.subTest(name):
                self.assertEqual(cells_hash(paint(name)), GOLDEN.get(name), name)


if __name__ == "__main__":
    if os.environ.get("CONUI_GOLDEN_DUMP"):
        print("GOLDEN = {")
        for name in sorted(SCENARIOS):
            print('    %r: %r,' % (name, cells_hash(paint(name))))
        print("}")
    else:
        unittest.main()
