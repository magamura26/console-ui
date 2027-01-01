"""The check of ConNAV's language tables.

    python apps/connav/tests/lang_check.py [--quick] [--size 80x24] TABLE.json ...

from the top folder of the checkout, with the file engine in it. A table can be
anywhere; the name of the file is the language (``de.json``). One line for each
finding, then the count; exit 1 when there is one. A line that begins with
"note:" is no finding: it is what a translator may want to know.

Three parts, and ``test_lang_tables.py`` uses the same functions:

``structure``  the file against ``en.json``: keys, types, placeholders, ``&``,
    line breaks, blanks at the ends, and the words a user types (``TYPED``).
``letters``    two entries of one menu, or two things of one dialog, with the
    same marked letter: the second one cannot be reached by it. The groups are
    asked of the program (``menu_groups``, ``dialog_groups``). A large menu has
    more entries than letters: only what can be avoided is a finding. An
    accented letter is good in a menu, where it is typed alone, and not in a
    dialog, where it is typed with Alt: terminals of Linux send that in a way
    that reads as something else.
``places``     what does not fit at 80 columns. The menu bars and the menus are
    measured with the numbers that draw them, the key bar by its cells.
    Everything else is drawn twice, in English and with the table
    (``every_scene``): a text that can be read whole in English and not with the
    table is a finding, with the columns that were left for it.

Not covered: what no scene opens (messages, the questions of a job but the one
about a file that is there, what is asked about other machines and sites, the
shells), a text the English cuts too, and whether a text is right."""
import argparse
import contextlib
import json
import os
import re
import sys
import threading
import zipfile
from unittest import mock

if __name__ == "__main__":
    _HERE = os.path.dirname(os.path.abspath(__file__))
    sys.path[:0] = [_HERE, os.path.dirname(os.path.dirname(os.path.dirname(_HERE)))]

import connav_support  # noqa: F401  (finds the checkout)
from console_ui import dialogs, i18n
from console_ui.screen import display_width
from console_ui.testing import Frame
from console_ui.widgets import Widget, parse_hotkey

from apps.connav import app as connav_app
from apps.connav import text
from apps.connav.features import dnd
from apps.connav.ui.attrs_box import AttrsBox
from apps.connav.ui.keybar import LAYERS
from apps.connav.ui.pick import pick

import test_attributes_screens as attributes
from test_compare_screens import CompareCase

SIZE = (80, 24)
#: Columns of a key bar label at the most, on a screen of any width.
BAR = 6
#: Keys below a list whose names do not end with ``.hint``.
HINTS = ("attr.site.number", "attr.list.part")
#: Seconds one table may take, when this is a program.
LIMIT = 600

_PLACE = re.compile(r"\{[^{}]*\}")
#: The words a form compares with what the user types; those of one group differ.
TYPED = (("attr.now",), tuple("multi.case." + case for case in (
    "keep", "lower", "upper", "title", "first")))
#: What the program reads as it is in ``en.json``: ``[N]``, ``20k``, ``7d``.
_AS_IS = re.compile(r"\[[A-Z][0-9-]*\]|\b\d[\d.]*[kMGdh]\b")


# ---- the file ---------------------------------------------------------------------------
def read(path):
    """``(table, findings)`` of a file."""
    with open(path, "rb") as f:
        raw = f.read()
    found = []
    if raw.startswith(b"\xef\xbb\xbf"):
        found.append("the file starts with a byte order mark: save it without")
        raw = raw[3:]
    if b"\r" in raw:
        found.append("the file has carriage returns: line ends are \\n alone")
    twice = []

    def pairs(items):
        seen = {}
        for key, value in items:
            if key in seen:
                twice.append(key)
            seen[key] = value
        return seen
    try:
        table = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs)
    except ValueError as e:
        return {}, found + ["the file is no JSON in UTF-8, and ConNAV would not offer it: %s" % e]
    found += ["%s: is there twice" % key for key in twice]
    if not isinstance(table, dict):
        return {}, found + ["the file is no table of keys and texts"]
    return table, found


_ENGLISH_TABLE = text._table("en")


def english():
    return dict(_ENGLISH_TABLE)


def structure(table):
    """The findings of the table against the English one."""
    en, found = english(), []
    for key in en:
        if key not in table:
            found.append("%s: is missing, ConNAV shows the English: %s" % (key, _short(en[key])))
    for key, value in table.items():
        if key not in en:
            found.append("%s: en.json has no such key, nothing ever shows it" % key)
            continue
        want = en[key]
        if type(value) is not type(want):
            found.append("%s: is a %s, en.json has a %s" % (
                key, type(value).__name__, type(want).__name__))
            continue
        mine = value if isinstance(value, list) else [value]
        theirs = want if isinstance(want, list) else [want]
        if len(mine) != len(theirs):
            found.append("%s: %d lines, en.json has %d" % (key, len(mine), len(theirs)))
            continue
        for said, was in zip(mine, theirs):
            found += ["%s: %s: %s" % (key, _short(said), why) for why in _line(said, was)]
    for group in TYPED:
        said = {}
        for key in group:
            word = table.get(key)
            if not isinstance(word, str):
                continue
            if word != word.strip() or not word:
                found.append("%s: %s: the user types this, it has no blank at its ends" % (
                    key, _short(word)))
            other = said.setdefault(word.strip().casefold(), key)
            if other != key:
                found.append("%s: %s: the user types this, and it is the word of %s" % (
                    key, _short(word), other))
    heads = [table.get("leftover.short." + name) for name in ("part", "old", "new")]
    if all(isinstance(one, str) for one in heads) and len(set(map(display_width, heads))) > 1:
        found.append("leftover.short.part, .old, .new: %s: they are the heads of one list, make "
                     "them equally wide with blanks at the end" % ", ".join(map(_short, heads)))
    now, why = table.get("attr.now"), table.get("attr.bad_time")
    if isinstance(now, str) and isinstance(why, str) and now.casefold() not in why.casefold():
        found.append("attr.bad_time: %s: does not name the word of attr.now, %s" % (
            _short(why), _short(now)))
    if [k for k in table if k in en] != [k for k in en if k in table]:
        found.append("the keys are not in the order of en.json")
    return found


def _line(said, was):
    if not isinstance(said, str):
        return ["is no text"]
    out = []
    if was.strip() and not said.strip():
        return ["is empty"]
    a, b = sorted(_PLACE.findall(said)), sorted(_PLACE.findall(was))
    if a != b:
        out.append("has the placeholders %s, the English has %s" % (
            " ".join(a) or "(none)", " ".join(b) or "(none)"))
    lost = set(_AS_IS.findall(was)) - set(_AS_IS.findall(said))
    if lost:
        out.append("has to say %s, as the program reads it" % " ".join(sorted(lost)))
    if said.count("&") != was.count("&"):
        out.append("has %d \"&\", the English has %d" % (said.count("&"), was.count("&")))
    elif re.search(r"&\w", was) and not re.search(r"&\w", said):
        out.append("\"&\" stands before no letter")
    if said.count("\n") != was.count("\n"):
        out.append("has %d line breaks, the English has %d" % (said.count("\n"), was.count("\n")))
    if was[:1] == " " and said[:1] != " " or was[-1:] == " " and said[-1:] != " ":
        out.append("the blank at the end or the start of the English is gone")
    return out


def _short(said, most=60):
    said = str(said).replace("\n", "\\n")
    return "\"%s\"" % (said if len(said) <= most else said[:most - 1] + "\u2026")


# ---- the program in a language -------------------------------------------------------------
@contextlib.contextmanager
def speaking(code, table):
    """ConNAV shows ``table`` as its language ``code``, and the library is in
    it. The library stays English when it has no table of that name."""
    was, real = i18n.lang, text._table
    known = code in dict(i18n.available())
    use = code if known else "en"
    table = dict(english(), **table)
    with mock.patch.object(text, "_table", lambda name: dict(table) if name == use else (
            real(name))):
        i18n.set(use)
        text.load(use)
        try:
            yield
        finally:
            i18n.set("en")
    text.load("en")
    if was != "en":
        i18n.set(was)
        text.load(was)


@contextlib.contextmanager
def heard():
    """``{key: [text as it was given out, ...]}`` of all that is asked for."""
    got, last, filled = {}, [None], text._filled

    def keep(key, said):
        if isinstance(said, str) and said not in got.setdefault(key, []):
            got[key].append(said)

    class Heard(dict):
        def get(self, key, other=None):
            value = dict.get(self, key, other)
            last[0] = key
            for said in value if isinstance(value, list) else [value]:
                if isinstance(said, str) and "{" not in said:
                    keep(key, said)
            return value

    def fill(line, kw):
        said = filled(line, kw)
        keep(last[0], said)
        return said

    with mock.patch.object(text, "TEXT", Heard(text.TEXT)), mock.patch.object(text, "_filled", fill):
        yield got


class Stage(CompareCase):
    """The folders, the engine and the state files of the screen tests."""

    def runTest(self):
        pass

    def drop(self, app):
        """Two files are dropped on the right panel."""
        app.dnd.on_pane(app.dnd.begin(app.panels.pane_at(0), ["one.txt", "two.txt"]),
                        app.panels.pane_at(1), None, 5, 5, 0)

    def up(self):
        """A screen on two folders of files, the cursor on a text file."""
        self.data(b"some text\nand more text\n", "a", "one.txt")
        self.data(b"zip", "a", "no.zip")
        s = self.screen()
        s.play(s.to("one.txt"))
        return s


@contextlib.contextmanager
def stage(size=SIZE):
    case = Stage()
    case.SIZE = size
    try:
        case.setUp()
        yield case
    finally:
        case.doCleanups()


# ---- marked letters -------------------------------------------------------------------------
def bars():
    """``{name of the class: names of its menus}`` for every window that has
    menus of its own, and of the panels."""
    out, todo = {"ConnavApp": connav_app.ConnavApp.MENUS}, [Widget]
    while todo:
        for cls in todo.pop().__subclasses__():
            todo.append(cls)
            if cls.__module__.startswith("apps.connav.") and vars(cls).get("MENUS"):
                out[cls.__name__] = cls.MENUS
    return out


def menu_groups(app):
    """``{name of the menu: {id: label}}``: what every menu can have at one
    time, asked of ``items_of`` with the panels and in desk mode."""
    names = dict.fromkeys(name for bar in bars().values() for name in bar)
    names["window"] = None
    out, never = {}, set(app.commands)
    for on in (False, True):
        with mock.patch.object(app.desk_mode, "on", on):
            never -= {cmd.id for cmd in app.commands.values() if cmd.listed(app)}
            for name in names:
                items = {it["action_id"]: _label(it) for it in app.items_of(name)
                         if it.get("action_id")}
                if items and items not in out.values():
                    out["%s%s" % (name, " (desk mode)" if on else "")] = items
    # a command of the other system: its menu once more, as it is there
    for aid in sorted(never):
        cmd = app.commands[aid]
        menu = cmd.menu.partition("/")[0]
        for name in (menu + " (desk mode)", menu):
            if name in out:
                out[name][aid] = app.actions.get(aid).menu_label()
                break
    out["\u2261"] = {it["action_id"]: it["label"] for it in app.system_menu_items()
                     if it.get("action_id")}
    return out


def _label(item):
    """The label as it is in the table: without the place of the mark."""
    return item["label"].lstrip("\u221a ")


def dialog_groups(case, app):
    """``{name of the dialog: {key: label}}``: the attributes for Linux and
    for Windows, and the menu after a drop."""
    out = {}
    folder = {"folders": True, "links": True}
    for name, facts in (("attributes, Linux", attributes.linux(**folder)),
                        ("attributes, Windows", attributes.windows(**folder)),
                        ("attributes, Windows, no name", attributes.windows(names={}))):
        with heard() as got:
            box = AttrsBox(app, "one.txt", facts)
            items = box.layout()[0]
        # a control has the text itself, or stands beside the one of its name
        labels = {one.label for one in items}
        beside = {"attr." + one.id for one in items if isinstance(one.id, str)} | {
            "attr.time." + one.id[1] for one in items if isinstance(one.id, tuple)
            and one.id[0] == "date"}
        out[name] = {key: said for key, all_ in got.items() for said in all_[:1]
                     if parse_hotkey(said)[2] and (
                         key in beside or parse_hotkey(said)[0] in labels)}
    caught = []
    with mock.patch.object(dnd, "popup_menu", lambda app, x, y, items: caught.append(items)):
        case.drop(app)
    out["drop"] = {it["label"]: it["label"] for items in caught for it in items
                   if it and it.get("label")}
    return out


def clashes(labels, fixed=()):
    """``[(id, the id that has the letter, letter, {id: new label})]`` of one
    group: the first entry with a letter gets it, and for each later one what
    to change. That is a letter of its own that is free, or one of another
    entry that has a free one itself. A large menu has more entries than there
    are letters: where neither helps two may share one, and that is no
    finding. ``fixed``: ids of the library, whose letter stays."""
    marked = {aid: parse_hotkey(label) for aid, label in labels.items()
              if parse_hotkey(label)[2]}
    holder, late, out = {}, [], []
    for aid in sorted(marked, key=lambda aid: aid not in fixed):
        letter = marked[aid][2]
        if letter in holder:
            late.append((aid, holder[letter], letter))
        else:
            holder[letter] = aid

    def free(aid):
        return next((letter for letter in _letters(marked[aid][0]) if letter not in holder), None)

    for aid, other, letter in late:
        if aid in fixed:
            continue
        mine, change = free(aid), {}
        if mine is None:
            for want in _letters(marked[aid][0]):
                owner = holder[want]
                its = None if owner in fixed or owner == aid else free(owner)
                if its is not None:
                    holder[its] = owner
                    change[owner] = _marking(marked[owner][0], its)
                    mine = want
                    break
        if mine is not None:
            holder[mine] = aid
            change[aid] = _marking(marked[aid][0], mine)
            out.append((aid, other, letter, change))
    return out


def _letters(label):
    """The letters any keyboard types, the starts of the words first."""
    low = label.lower()
    plain = [c for c in low if c.isascii() and c.isalnum()]
    starts = [w[0] for w in re.findall(r"[^\W_]+", low) if w[0] in plain]
    return list(dict.fromkeys(starts + plain))


def _marking(label, letter):
    """``label`` with ``&`` before ``letter``, at the start of a word if there
    is one."""
    low = label.lower()
    if len(low) != len(label):
        low = label
    at = re.search(r"(?<![^\W_])" + re.escape(letter), low)
    at = at.start() if at else low.find(letter)
    return label[:at] + "&" + label[at:]


def letters(groups, own=None):
    """The findings of ``groups``; ``own``: the ids that have texts here."""
    out, seen = [], set()
    for name, labels in groups.items():
        fixed = [aid for aid in labels if own is not None and aid not in own]
        for aid, other, letter, change in clashes(labels, fixed):
            if (aid, other) not in seen:
                seen.add((aid, other))
                out.append("%s: %s: the letter \"%s\" is that of %s %s, both in \"%s\"; free: %s" % (
                    _key(aid), _short(labels[aid]), letter, _key(other), _short(labels[other]),
                    name, " and ".join("%s %s" % (_key(one), _short(said))
                                       for one, said in change.items())))
    return out


def _key(aid):
    return "act." + aid if "act." + aid in text.TEXT else aid


def with_alt(groups):
    """The marks of dialogs that Alt cannot give everywhere."""
    out = {}
    for name, labels in groups.items():
        for key, said in labels.items():
            letter = parse_hotkey(said)[2]
            if name != "drop" and not (letter.isascii() and letter.isalnum()):
                out.setdefault(key, "%s: %s: Alt+%s does not arrive from every terminal, mark one of "
                               "a-z in \"%s\"" % (_key(key), _short(said), letter, name))
    return list(out.values())


# ---- places: menus and the key bar --------------------------------------------------------------
def menus(app, cols=80):
    """Menu bars and menus that are wider than the screen (``App._menu_spans``
    and ``App._menu_loop``: a menu has four columns around the label, and three
    before a key)."""
    out, seen = [], set()
    for owner, names in bars().items():
        if owner != "ConnavApp" and "window" not in names:
            names = tuple(names) + ("window",)          # as in desk mode
        end = _spans(app, names)[-1][1]
        if end > cols:
            out.append("menu.*: the menu bar of %s is %d columns wide, the screen has %d: %s" % (
                owner, end, cols, " ".join(text.t("menu." + name) for name in names)))
        for name in names:
            for on in (False, True):
                with mock.patch.object(app.desk_mode, "on", on):
                    items = [it for it in app.items_of(name) if not it.get("sep")]
                for it in items:
                    said, key = parse_hotkey(it["label"])[0], _key(it.get("action_id") or "")
                    mark = len(it["label"]) - len(_label(it))
                    hint = display_width(it.get("hint") or "")
                    room = cols - 4 - (hint + 3 if hint else 0)
                    if display_width(said) > room and key not in seen:
                        seen.add(key)
                        out.append("%s: %s: %d columns, the menu \"%s\" has %d for it" % (
                            key, _short(_label(it)), display_width(said) - mark,
                            text.t("menu." + name), room - mark))
    return out


def _spans(app, names):
    """Where the titles stand, as ``App`` puts them."""
    with mock.patch.object(app, "menu_names", lambda: names):
        return app._menu_spans(app.menus())


def key_bar(app, cols=80):
    """``(findings, notes)``: labels of the key bar that are wider than
    ``BAR``, and what is left of the others in the cell they stand in
    (``KeyBar.spans``): twelve keys share the line, and there the English is
    cut too. Two keys that read the same there (alike, or one cut to the
    beginning of the other) are a note as well."""
    out, notes = [], []
    for key, said in text.TEXT.items():
        if key.startswith("bar.") and display_width(said) > BAR:
            out.append("%s: %s: %d columns, a label has %d" % (
                key, _short(said), display_width(said), BAR))
    app.cols = cols
    for n in range(len(LAYERS)):
        app.hotkeys.sticky = n
        spans = app.hotkeys.spans(cols)
        for (x0, x1, key, said), aid in zip(spans, app.hotkeys.action_ids):
            room = x1 - x0 - display_width(key) - 1
            if text.has("bar.%s" % aid) and display_width(said) > room:
                notes.append("note: bar.%s: %s is \"%s\" at %sF%s of a screen of %d columns" % (
                    aid, _short(said), said[:room], LAYERS[n][1].replace("_", "+").title(), key,
                    cols))
        shown = []
        for (x0, x1, key, said), aid in zip(spans[1:], app.hotkeys.action_ids[1:]):
            seen = said[:max(0, x1 - x0 - display_width(key) - 1)].strip()
            for key0, aid0, said0, seen0 in shown if aid and seen else ():
                if aid != aid0 and (seen == seen0 or seen != said and seen0.startswith(seen)
                                    or seen0 != said0 and seen.startswith(seen0)):
                    notes.append("note: bar.%s and bar.%s read the same, \"%s\" and \"%s\", at %sF%s "
                                 "and F%s of a screen of %d columns" % (
                                     aid0, aid, seen0, seen,
                                     LAYERS[n][1].replace("_", "+").title(), key0, key, cols))
            if aid and seen:
                shown.append((key, aid, said, seen))
    app.hotkeys.sticky = 0
    return out, notes


def one_line(app, cols=80):
    """The lines of keys below a list, which are not wrapped, and the heads of
    the columns of a panel."""
    out = []
    with mock.patch.object(app, "modal", lambda handle, draw: draw(app.screen)):
        pick(app, "", ["x"], hint="#" * 200)
    room = max(row.count("#") + row.count("\u2026") for row in _rows(app))
    for key, said in text.TEXT.items():
        if (key.endswith(".hint") or key in HINTS) and display_width(said) > room:
            out.append("%s: %s: %d columns, the line below a list has %d" % (
                key, _short(said, 76), display_width(said), room))
    en = english()
    for column, title in [one[:2] for one in app.pane.source.columns()]:
        width = app.pane.list._field_w(column)
        key = next((key for key in en if key.startswith("col.") and text.TEXT[key] == title), None)
        if key and display_width(title) > max(width, display_width(en[key])):
            out.append("%s: %s: %d columns, the column has %d" % (
                key, _short(title), display_width(title), width))
    return out


def _rows(app):
    return Frame.from_screen(app.screen).text().split("\n")


def help_lines(app, cols=80):
    """Lines of the help that are wider than its box (``dialogs.help_popup``)."""
    room = dialogs._Win().rect(mock.Mock(cols=cols, rows=24), 10 * cols, 10)[2] - 4
    return ["%s: %s: with its keys %d columns, a line of the help has %d" % (
        _key(aid) if aid else "help.*", _short(line, 76), display_width(line), room)
        for aid, line in app.help_rows() if display_width(line) > room]


# ---- places: what is drawn ------------------------------------------------------------------------
#: Commands that no scene runs: they start a program.
NEVER = {"desk.conmux"}
#: Commands without the three dots of a dialog that show something with texts.
SHOWS = {"pane.info", "pane.quick", "pane.tree", "desk.list", "file.verify", "file.properties"}


def _command(aid, *before, keys=()):
    def scene(case):
        s = case.up()
        if before:
            s.play(*before)

        def run(s):
            cmd = s.app.commands[aid]
            pane = s.app.front if isinstance(cmd.scope, type) else s.app.pane
            if cmd.enabled(s.app, pane):
                cmd.run(s.app, pane)
        return s, (run, s.shot) + tuple(keys)
    return scene


def _keys(*keys):
    def scene(case):
        s = case.up()
        return s, tuple(s.shot if key == "@shot" else key for key in keys)
    return scene


def _attributes(facts):
    def scene(case):
        s = case.up()
        box = AttrsBox(s.app, "one.txt", facts)
        return s, (lambda s: s.app.when_free(box.run), s.shot)
    return scene


def _compared(*keys):
    def scene(case):
        case.every_state()
        s, _win = case.compared()
        del s.shots[:]
        return s, (s.shot,) + tuple(s.shot if key == "@shot" else key for key in keys)
    return scene


def _found(*keys):
    return _keys("ALT_F7", "ENTER", "@shot", *keys)


def _drop(case):
    s = case.up()
    return s, (lambda s: case.drop(s.app), s.shot)


def _packed(case):
    with zipfile.ZipFile(case.path("a", "some.zip"), "w") as z:
        z.writestr("one.txt", "text")
    s = case.up()
    s.play(s.to("some.zip"))
    return s, ("SHIFT_F2", s.shot)


def _netbox(case):
    """The import of a session file: what it has, the passwords, a name that is
    there twice, and the closing message with every line it can have."""
    made = "<HostName>192.0.2.7</HostName><UserName>me</UserName>"
    locked = "<Password>A35D00</Password>"
    case.data(("<NetBox version='2.1'><Sessions>" + "".join(
        "<Session name='%s'>%s</Session>" % one for one in (
            ("box", made + locked + "<ProxyHost>x</ProxyHost>"), ("box", made),
            ("web", made + "<FSProtocol>WebDAV</FSProtocol>"), ("none", ""),
            ("old", made + "<FSProtocol>FTP</FSProtocol><Ftps>1</Ftps><PortNumber>0</PortNumber>")))
        + "</Sessions></NetBox>").encode(), "a", "made.netbox")
    s = case.up()
    s.app.file_dialog = lambda *_args, **_kw: case.path("a", "made.netbox")
    return s, (lambda s: s.app.commands["sftp.sites"].run(s.app, s.left), "F2", "i", s.shot,
               "LEFT", "ENTER", s.shot, "RIGHT", "ENTER", s.shot, "ENTER", s.shot, "ENTER")


def _temp(*keys):
    """On a temp panel with one entry."""
    return _keys("CTRL_S", "1", lambda s: s.left.go("tmp:1"), *keys + ("@shot",))


def _wide(scene):
    scene.size = (130, 30)
    return scene


def _leftovers(*keys):
    def scene(case):
        for name in ("old", "part", "new"):
            case.data(b"half", "a", "keep.txt~0123456789abcdef.connav-" + name)
        s = case.up()
        return s, (lambda s: s.app.commands["jobs.leftovers"].run(s.app, s.left), s.shot) + tuple(
            s.shot if key == "@shot" else key for key in keys)
    return scene


def _leave(stuck):
    """Quit, while a job is held before its first chunk."""
    def scene(case):
        s = case.up()
        case.slow(s)
        s.play("F5", "ENTER")
        s.app.board.background()
        if stuck:
            s.app.board.entries[0].stopping = True
        return s, (lambda s: s.app.board.may_leave(s.app), s.shot, "ENTER")
    return scene


def _progress(case):
    """The box of a copy that still counts."""
    s = case.up()
    case.slow(s)

    def works(s):
        meter = s.app.board.box.meter
        meter.feed(meter.job._replace(state="running"))
        s.app.invalidate()
    return s, ("F5", "ENTER", s.when(lambda: s.app.board.box is not None), works, s.shot)


def _exists(kind):
    def scene(case):
        case.data(b"other", "b", "one.txt")
        s = case.up()
        return s, (kind, "ENTER", s.shot)
    return scene


def _preferences(case):
    """The pages of Preferences after the first one, which the command of the
    menu shows."""
    s = case.up()
    steps = [lambda s: s.app.commands["options.preferences"].run(s.app, s.app.pane)]
    for _page in range(4):
        steps += ["CTRL_PGDN", s.shot]
    return s, tuple(steps)


def scenes():
    """``{name: fn(case) -> (screen, events)}``."""
    out = {
        "panels": _keys("@shot"),
        "view 1": _keys("CTRL_1", "@shot"), "view 2": _keys("CTRL_2", "@shot"),
        "view 4": _keys("CTRL_4", "@shot"), "view 5": _keys("CTRL_5", "@shot"),
        "desk": _keys("ALT_F9", "@shot"),
        "jobs": _keys("F5", "ENTER", "SHIFT_F12", "@shot"),
        "log of a job": _keys("F5", "ENTER", "SHIFT_F12", "l", "@shot"),
        "copy: the file is there": _exists("F5"),
        "move: the file is there": _exists("F6"),
        "extract": _packed,
        "temp panel": _temp(),
        "temp panel: delete": _temp("F8"),
        "temp panel: write": _temp(lambda s: s.app.commands["temp.write"].run(s.app, s.left)),
        "temp panel: clear": _temp(lambda s: s.app.commands["temp.clear"].run(s.app, s.left)),
        "progress of a job": _progress,
        "quit: a job works": _leave(False),
        "quit: a job does not end": _leave(True),
        "left-over files": _leftovers(),
        "left-over files: remove": _leftovers("DELETE", "@shot"),
        "left-over files: put back": _leftovers("F6", "@shot"),
        "find: marked files": _keys("INSERT", "INSERT", "ALT_F7", "@shot"),
        "compare, 130 columns": _wide(_compared()),
        "drop": _drop,
        "attributes, Linux": _attributes(attributes.linux(folders=True, links=True)),
        "attributes, Windows": _attributes(attributes.windows(folders=True, links=True)),
        "attributes, no name": _attributes(attributes.windows()),
        "find: more": _keys("ALT_F7", *["BACKTAB"] * 2, "ENTER", "@shot"),
        "find: results": _found(),
        "find: log": _found("l", "@shot"),
        # the five pages: the one of FTP can be opened when that is the protocol
        "sessions: a new one": _command("sftp.sites", keys=(
            "INSERT", "@shot", "CTRL_PGDN", "@shot", "CTRL_PGDN", "@shot", "CTRL_PGDN", "@shot",
            "CTRL_PGDN", "TAB", "ENTER", "DOWN", "DOWN", "ENTER", "@shot",
            "CTRL_PGDN", "CTRL_PGDN", "CTRL_PGDN", "@shot", "ENTER", "DOWN", "ENTER", "@shot")),
        "sessions: the menu": _command("sftp.sites", keys=("F2", "@shot")),
        "sessions: the import": _netbox,
        "colours: a new group": _command("options.colours", keys=("INSERT", "@shot")),
        "associations: a new one": _command("options.associations", keys=("INSERT", "@shot")),
        "user menu: a new entry": _command("usermenu.show", keys=("INSERT", "@shot")),
        "hotlist: a new entry": _command("hotlist.show", keys=("INSERT", "@shot")),
        "compare": _compared(),
        "compare: copy": _compared("F5", "@shot"),
        "compare: delete": _compared("F8", "@shot"),
        "compare: synchronise": _compared("F2", "@shot", "ENTER", "@shot"),
        "compare: difference": _compared("DOWN", "DOWN", "ENTER", "@shot"),
        "viewer": _keys("F3", "@shot"),
        "editor": _keys("F4", "x", "@shot", "ESCAPE", "@shot"),
        "editor: save as": _keys("F4", "x", "CTRL_SHIFT_S", "@shot"),
        "preferences: the other pages": _preferences,
    }
    return out


def every_scene(app):
    """``scenes()``, and one for each command of the panels that opens a
    dialog: its English label ends with the three dots."""
    out, en = scenes(), english()
    for cmd in app.commands.values():
        if isinstance(cmd.scope, type) and cmd.scope is not connav_app.CommanderPanels:
            continue
        if cmd.id not in NEVER and (cmd.id in SHOWS or en["act." + cmd.id].endswith("\u2026")):
            before = ("ALT_F9",) if cmd.id == "layout.save" else ()
            out["act." + cmd.id] = _command(cmd.id, *before)
    return out


def drawn(name, scene, code, table, size=SIZE):
    """``[(rows, {key: [text]})]``: every shot of a scene in a language."""
    out, size = [], getattr(scene, "size", size)
    with speaking(code, table), stage(size) as case, heard() as got:
        s, events = scene(case)

        def shot(s=s):
            s.shot()
            out.append((_area(s), {key: list(said) for key, said in got.items()}))
        steps = []
        for e in events:                # a shot has the texts of the last step before it
            steps += [shot] if e == s.shot else [lambda _s: got.clear(), e]
        s.play(*steps)
    return out


def _area(s):
    """The rows of the dialog or menu on top, else those of the screen."""
    rows = s.shots[-1].text().split("\n")
    if s.app.overlay is None:
        return rows
    for y in range(len(rows) - 1, -1, -1):
        x = rows[y].rfind("\u250c")
        if x >= 0 and "\u2510" in rows[y][x:]:
            right = rows[y].index("\u2510", x)
            low = next((n for n in range(y + 1, len(rows)) if rows[n][x:x + 1] == "\u2514"),
                       len(rows) - 1)
            return [row[x:right + 1] for row in rows[y:low + 1]]
    return rows


_FRAME = re.compile("[\\s\u2500-\u25ff]+")


def _bare(said):
    return _FRAME.sub("", said)


def _seen(said, rows, joined):
    """Can ``said`` be read whole: in one row, or broken over some?"""
    for one in {said, said.replace("&", "", 1)}:
        bare = _bare(one)
        if not bare or bare in joined or any(bare in _bare(row) for row in rows):
            return True
    return False


def _left(said, rows):
    """``(columns, text)``: the longest start of ``said`` that can be read."""
    said = said.replace("&", "", 1).strip()
    for n in range(len(said), 2, -1):
        for row in rows:
            at = row.find(said[:n])
            if at >= 0:
                cut = row[at + n:at + n + 1] == "\u2026"
                return display_width(said[:n]) + cut, said[:n] + ("\u2026" if cut else "")
    return 0, ""


def compare(name, en, mine):
    """The findings of one scene: ``drawn`` in English and in the language."""
    out = []
    for (rows, said), (rows2, said2) in zip(en, mine):
        joined, joined2 = _bare("".join(rows)), _bare("".join(rows2))
        there = {key: {_bare(one.replace("&", "", 1)) for one in all_} for key, all_ in said.items()}
        for key, all_ in said.items():
            if key.startswith(("menu.", "bar.", "act.")):
                continue                # measured by the numbers, above
            if not any(len(_bare(one)) > 1 and _seen(one, rows, joined) for one in all_):
                continue
            theirs = said2.get(key)
            if not theirs or any(_seen(one, rows2, joined2) for one in theirs):
                continue
            columns, left = _left(theirs[0], rows2)
            if not left.endswith("\u2026") and any(
                    mine in other for name_, others in there.items() if name_ != key
                    for mine in there[key] for other in others):
                continue                # the English was read in another text
            wide = display_width(theirs[0].replace("&", "", 1))
            was = display_width(all_[0].replace("&", "", 1))
            out.append((key, "%s: %s: %d columns, %s in \"%s\" (the English has %d)" % (
                key, _short(theirs[0]), wide,
                "its place has %d and shows \"%s\"" % (columns, left) if columns
                else "it is not on the screen, the dialog is too full", name, was)))
    return out


_ENGLISH = {}


def places(code, table, size=SIZE, only=None):
    """The findings of all scenes, one for each key."""
    with speaking("en", english()), stage(size) as case:
        todo = every_scene(case.up().app)
    out = {}
    for name, scene in todo.items():
        if only is not None and name not in only:
            continue
        if (name, size) not in _ENGLISH:
            _ENGLISH[name, size] = drawn(name, scene, "en", english(), size)
        try:
            mine = drawn(name, scene, code, table, size)
        except Exception as e:  # noqa: BLE001  (a text can break what the program does with it)
            out[name] = "the table breaks \"%s\": %s: %s" % (name, type(e).__name__, e)
            continue
        for key, said in compare(name, _ENGLISH[name, size], mine):
            out.setdefault(key, said)
    return list(out.values())


# ---- all of it ------------------------------------------------------------------------------------
def quick(code, table):
    """``(findings, notes)`` of the letters, the menus, the key bar and the
    lines of one row; no scene is drawn."""
    with speaking(code, table), stage() as case:
        s = case.up()
        found = letters(menu_groups(s.app), {
            aid for aid in s.app.commands if "act." + aid in text.TEXT})
        dialogs_ = dialog_groups(case, s.app)
        found += letters(dialogs_) + with_alt(dialogs_)
        found += menus(s.app) + one_line(s.app) + help_lines(s.app)
        wide, notes = key_bar(s.app)
        s.play("F3")
        found += wide + help_lines(s.app)
        notes += key_bar(s.app)[1]
        s.play("ESCAPE", "ALT_F7", "ENTER")
        notes += key_bar(s.app)[1]
    with speaking(code, table), stage() as case:        # the bars of the other windows
        case.every_state()
        s, _win = case.compared()
        notes += key_bar(s.app)[1]
        s.play("DOWN", "DOWN", "ENTER")
        notes += key_bar(s.app)[1]
    return list(dict.fromkeys(found)), list(dict.fromkeys(notes))


def check(path, fast=False, size=SIZE, only=None):
    """``(findings, notes)`` of the table in the file ``path``. ``only``: the
    names of the scenes to draw."""
    code = os.path.splitext(os.path.basename(path))[0]
    table, found = read(path)
    if code not in dict(i18n.available()):
        found.append("console_ui has no table for the language \"%s\": ConNAV would not offer it "
                     "(the name of the file is the language)" % code)
    if not table:
        return found, []
    found += structure(table)
    # what is no text cannot be drawn: that is told above
    en = english()
    table = {k: v for k, v in table.items() if k in en and type(v) is type(en[k])}
    more, notes = quick(code, table)
    found += more
    if not fast:
        told = {line.partition(": ")[0] for line in found}
        found += [line for line in places(code, table, size, only)
                  if line.partition(": ")[0] not in told]
    return found, notes


def main(argv=None):
    parser = argparse.ArgumentParser(description="Check language tables of ConNAV.")
    parser.add_argument("tables", nargs="+", metavar="TABLE.json")
    parser.add_argument("--quick", action="store_true",
                        help="the file, the letters, the menus and the key bar; draw no dialog")
    parser.add_argument("--size", default="80x24", help="the screen for the dialogs (80x24)")
    args = parser.parse_args(argv)
    size = tuple(int(n) for n in args.size.split("x"))
    # a dialog that waits for ever must not keep the caller
    clock = threading.Timer(LIMIT * len(args.tables), lambda: (
        print("given up after %d seconds" % (LIMIT * len(args.tables)), flush=True), os._exit(3)))
    clock.daemon = True
    clock.start()
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    bad = 0
    for path in args.tables:
        found, notes = check(path, args.quick, size)
        for line in found + notes:
            print(line)
        print("%s: %d findings" % (path, len(found)))
        bad += bool(found)
    clock.cancel()
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
