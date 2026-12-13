"""make_key_traces.py: golden key traces.

    python tests/golden/make_key_traces.py            rewrite tests/golden/keys_*.json
    python tests/golden/make_key_traces.py --check    compare, exit 1 on a difference

One file per widget kind. Each holds two traces of the fixed key list
``KEYS``:

``seq``     one app (the widget, then a Button so TAB has somewhere to go),
            every key sent through ``App._dispatch`` in order (when a
            key moved the focus off the widget and its children, the focus
            is put back before the next key); after each key: ``focus_idx``, the class of the focused widget, whether the
            app still runs, how many events a modal opened by the key read,
            what a sink received, and the widget's public state.
``single``  a fresh widget per key, the key handed to ``on_key(key, app)``
            directly: the return value (consumed or not) and the state.

The traces were recorded on the dispatch code as it was before the action
tables (commit of phase A1) and are the oracle for A2 and M1 to M4: a key
that worked before must do the same with the default keymap.
``tests/test_conui_key_traces.py`` replays them.

A modal opened by a key (a Select's dropdown, a DatePicker's calendar) does
not read the terminal here: it is fed ``MODAL_KEYS`` and then ESCAPE until
it returns.
"""
import datetime
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(HERE)))

from console_ui import i18n  # noqa: E402
from console_ui.app import App  # noqa: E402
from console_ui.transport import PipeTransport  # noqa: E402
from console_ui import widgets as W  # noqa: E402
from console_ui import widgets_input as WI  # noqa: E402
from console_ui import widgets_ext as WE  # noqa: E402
from console_ui import widgets_data as WD  # noqa: E402
from console_ui import widgets_layout as WL  # noqa: E402
from console_ui import widgets_term as WT  # noqa: E402
from console_ui import forms as F  # noqa: E402

KEYS = ["DOWN", "UP", "PGDN", "PGUP", "HOME", "END", "LEFT", "RIGHT", "ENTER",
        " ", "a", "BACKSPACE", "DELETE", "TAB", "BACKTAB", "ESCAPE", "F2",
        "CTRL_A", "CTRL_Z", "CTRL_Y", "SHIFT_RIGHT", "CTRL_RIGHT", "+", "-"]
MODAL_KEYS = ["DOWN", "ENTER"]
COLS, ROWS = 100, 40


class _Source(WT.GridSource):
    def __init__(self, cols, rows):
        self.cols, self.rows = cols, rows
        w = cols
        self._row = (list("x" * w), ["#c0c0c0"] * w, ["#000000"] * w, [0] * w)

    def row(self, y):
        return self._row


def _cols(n=4, w=8):
    return [{"title": "C%d" % i, "w": w} for i in range(n)]


def _rows(n=30, ncols=4):
    return [["r%dc%d" % (r, c) for c in range(ncols)] for r in range(n)]


def _items(n=30):
    return ["item %d" % i for i in range(n)]


def _tree():
    kids = {"root": ["a", "b", "c"], "a": ["a1", "a2"], "b": [], "c": ["c1"],
            "a1": [], "a2": [], "c1": []}
    return WD.Tree(2, 2, 30, 10, roots=["root"], children=lambda n: kids[n])


#: kind -> factory(log) building a fresh widget. ``log`` is a list a sink or
#: a callback appends to.
FACTORIES = {
    "Button": lambda log: W.Button(2, 2, "&Go", on_activate=lambda a: log.append("activate")),
    "Checkbox": lambda log: W.Checkbox(2, 2, "Check"),
    "RadioGroup": lambda log: W.RadioGroup(2, 2, ["one", "two", "three"]),
    "Toggle": lambda log: W.Toggle(2, 2),
    "TextInput": lambda log: W.TextInput(2, 2, w=22, value="hello world"),
    "Select": lambda log: W.Select(2, 2, ["red", "green", "blue", "black"]),
    "DatePicker": lambda log: W.DatePicker(2, 2, date=datetime.date(2026, 3, 15)),
    "ListBox": lambda log: W.ListBox(2, 2, _items(), w=26, h=6),
    "Slider": lambda log: W.Slider(2, 2, value=50),
    "Table": lambda log: W.Table(2, 2, _cols(), _rows(), w=44, h=8),
    "DataTable": lambda log: W.DataTable(2, 2, _cols(), _rows(), w=44, h=8),
    "DataTableCell": lambda log: W.DataTable(2, 2, _cols(), _rows(), w=44, h=8, select="cell"),
    "CheckTable": lambda log: W.CheckTable(2, 2, _cols(), _rows(), w=44, h=8),
    "TextArea": lambda log: WI.TextArea(2, 2, w=40, h=8, text="one two\nthree four\nfive"),
    "MaskedInput": lambda log: WI.MaskedInput(2, 2, mask="999.999.999.999", value="10.0.0.1"),
    "SpinBox": lambda log: WI.SpinBox(2, 2, value=5, lo=0, hi=10),
    "CheckList": lambda log: WI.CheckList(2, 2, _items(12), checked={1}, h=6),
    "TimePicker": lambda log: WI.TimePicker(2, 2, value=datetime.time(10, 30, 0)),
    "PasswordInput": lambda log: WI.PasswordInput(2, 2, value="secret"),
    "ComboBox": lambda log: WI.ComboBox(2, 2, options=["alpha", "beta", "gamma"], value="al"),
    "TextView": lambda log: WE.TextView(2, 2, 40, 8, lines=["line %d of the text" % i for i in range(40)]),
    "HighlightListBox": lambda log: WE.HighlightListBox(2, 2, _items(), w=26, h=6),
    "SearchInput": lambda log: WE.SearchInput(2, 2, value="find me",
                                              on_submit=lambda v, a: log.append("submit:" + v)),
    "Tree": lambda log: _tree(),
    "PropertyGrid": lambda log: WD.PropertyGrid(2, 2, 40, 6, items=[
        ("name", "splunk", "text"), ("enabled", True, "bool"),
        ("mode", "fast", "enum:fast|smart|verbose"), ("port", 8089, "int")]),
    "HexView": lambda log: WD.HexView(2, 2, 78, 8, data=bytes(range(256)) * 2),
    "Tabs": lambda log: WL.Tabs(2, 2, 50, 10, pages=[
        ("One", [W.TextInput(4, 4, w=20, value="p1")]),
        ("Two", [W.Checkbox(4, 4, "p2")]), ("Three", [])]),
    "Segmented": lambda log: WL.Segmented(2, 2, ["day", "week", "month"]),
    "Collapsible": lambda log: WL.Collapsible(2, 2, 40, "More", children=[
        W.Checkbox(4, 3, "inner")]),
    "ScrollView": lambda log: WL.ScrollView(2, 2, 40, 6, children=[
        W.Checkbox(1, i * 2, "row %d" % i) for i in range(8)]),
    "SplitPane": lambda log: WL.SplitPane(2, 2, 60, 10, first=W.ListBox(0, 0, _items(), w=20, h=6),
                                          second=W.TextInput(0, 0, w=20, value="right")),
    "Flex": lambda log: WL.Flex(2, 2, 60, 10, orientation="h", children=[
        W.ListBox(0, 0, _items(), w=20, h=6), W.TextInput(0, 0, w=20, value="flex"),
        W.Checkbox(0, 0, "c")]),
    "Grid": lambda log: WL.Grid(2, 2, 60, 10, rows=[1, 1], columns=[20, 20], children=[
        W.TextInput(0, 0, w=10, value="a"), W.Checkbox(0, 0, "b"),
        W.Toggle(0, 0), W.Button(0, 0, "ok")]),
    "TerminalView": lambda log: WT.TerminalView(
        2, 2, 40, 8, source=_Source(40, 8),
        sink=lambda ev: (log.append("sink:%s" % (ev,)), True)[1]),
    "FieldRowText": lambda log: F.FieldRow(2, 2, "a.b", "Host", {"kind": "text"}, "abc"),
    "FieldRowBool": lambda log: F.FieldRow(2, 2, "a.c", "TLS", {"kind": "bool"}, "false"),
    "FieldRowEnum": lambda log: F.FieldRow(2, 2, "a.d", "Mode", {"kind": "enum",
                                           "choices": ("fast", "slow", "off")}, "fast"),
    "FieldRowInt": lambda log: F.FieldRow(2, 2, "a.e", "Port", {"kind": "int"}, "80"),
    "StatusLog": lambda log: _log(F.StatusLog(2, 2, 40, 6, focusable=True)),
    "LogPanel": lambda log: _log(F.LogPanel(2, 2, 40, 6)),
    "MarkdownView": lambda log: WE.MarkdownView(2, 2, 40, 8, text="\n\n".join(
        "# Head %d\n\npara %d with [a link](http://x/%d)" % (i, i, i) for i in range(12))),
}


def _log(w):
    for i in range(30):
        w.lines.append(("text", "log line %d" % i))
    return w


def _plain(v, depth=0):
    """``v`` as JSON-able data; objects become ``"<ClassName>"``."""
    if v is None or isinstance(v, (bool, int, str)):
        return v
    if isinstance(v, float):
        return round(v, 6)
    if isinstance(v, (datetime.date, datetime.time, datetime.datetime)):
        return v.isoformat()
    if isinstance(v, (bytes, bytearray)):
        return "<bytes %d>" % len(v)
    if depth >= 3:
        return "<%s>" % type(v).__name__
    if isinstance(v, (list, tuple)):
        if len(v) > 40:
            return "<%s %d>" % (type(v).__name__, len(v))
        return [_plain(x, depth + 1) for x in v]
    if isinstance(v, (set, frozenset)):
        return sorted((_plain(x, depth + 1) for x in v), key=repr)
    if isinstance(v, dict):
        if len(v) > 40:
            return "<dict %d>" % len(v)
        return {str(k): _plain(x, depth + 1) for k, x in sorted(v.items(), key=lambda kv: repr(kv[0]))}
    return "<%s>" % type(v).__name__


#: Attributes that are not key-driven state (callbacks and identity).
_SKIP = ("tooltip", "help", "name")


def state_of(w, deep=True):
    """The public state of ``w``: its public instance attributes, ``value``
    when it is a property, and (one level) its visible children."""
    out = {}
    for k, v in sorted(vars(w).items()):
        if k.startswith("_") or k in _SKIP or callable(v):
            continue
        out[k] = _plain(v)
    for prop in ("value", "text"):
        if prop not in out and isinstance(getattr(type(w), prop, None), property):
            try:
                out[prop] = _plain(getattr(w, prop))
            except Exception:  # noqa: BLE001
                pass
    if deep:
        kids = App._children_of(w)
        if kids:
            out["<children>"] = [[type(c).__name__, state_of(c, False)] for c in kids]
    return out


def _inside(w, target):
    """True when ``target`` is ``w`` or one of its (nested) children."""
    for c in App._children_of(w):
        if c is target or _inside(c, target):
            return True
    return False


def make_app(log):
    app = App(cols=COLS, rows=ROWS, transport=PipeTransport(cols=COLS, rows=ROWS))
    app.intro = None
    app._running = True
    fed = [0]

    def scripted(handle):
        for ev in MODAL_KEYS + ["ESCAPE"] * 6:
            fed[0] += 1
            res = handle(ev)
            if res is not app._CONTINUE:
                return res
        return None

    app._modal_loop = scripted
    app.copy = lambda text: log.append("copy:%s" % (text,))
    app.bell = lambda: log.append("bell")
    app._fed = fed
    return app


def trace(kind):
    i18n.set("en")
    make = FACTORIES[kind]
    # -- seq: one app, keys in order through _dispatch
    log = []
    app = make_app(log)
    w = app.add(make(log))
    app.add(W.Button(2, ROWS - 4, "Other"))
    app.repaint()
    seq = []
    for key in KEYS:
        del log[:]
        app._fed[0] = 0
        app._dispatch(key)
        app.repaint()
        foc = app.focused()
        step = {"key": key, "focus_idx": app.focus_idx,
                "focused": type(foc).__name__ if foc is not None else None,
                "running": bool(app._running), "modal_events": app._fed[0],
                "log": list(log), "state": state_of(w)}
        if foc is not None and foc is not w:
            step["focused_state"] = state_of(foc, False)
        seq.append(step)
        app._running = True
        if foc is not w and not _inside(w, foc):
            app._focus_widget(w)        # the next key goes to the widget again
    # -- single: a fresh widget per key, on_key called directly
    single = []
    for key in KEYS:
        log = []
        app = make_app(log)
        w = app.add(make(log))
        app.add(W.Button(2, ROWS - 4, "Other"))
        app.repaint()
        ret = w.on_key(key, app)
        app.repaint()
        single.append({"key": key, "consumed": bool(ret), "focus_idx": app.focus_idx,
                       "modal_events": app._fed[0], "log": list(log),
                       "state": state_of(w)})
    return {"kind": kind, "keys": KEYS, "modal_keys": MODAL_KEYS, "seq": seq,
            "single": single}


def path_of(kind):
    return os.path.join(HERE, "keys_%s.json" % kind)


def dump(data):
    """One step per line, so a difference reads as one changed line."""
    one = lambda v: json.dumps(v, ensure_ascii=True, sort_keys=True)  # noqa: E731
    out = ["{", ' "kind": %s,' % one(data["kind"]), ' "keys": %s,' % one(data["keys"]),
           ' "modal_keys": %s,' % one(data["modal_keys"])]
    for name in ("seq", "single"):
        out.append(' "%s": [' % name)
        steps = data[name]
        for i, step in enumerate(steps):
            out.append("  %s%s" % (one(step), "," if i + 1 < len(steps) else ""))
        out.append(" ]%s" % ("," if name == "seq" else ""))
    out.append("}")
    return "\n".join(out) + "\n"


def main(argv):
    check = "--check" in argv
    bad = 0
    for kind in sorted(FACTORIES):
        text = dump(trace(kind))
        p = path_of(kind)
        if check:
            with open(p, encoding="utf-8") as f:
                if f.read() != text:
                    print("DIFFERENT", kind)
                    bad += 1
        else:
            with open(p, "w", encoding="utf-8", newline="\n") as f:
                f.write(text)
            print("wrote", os.path.basename(p))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
