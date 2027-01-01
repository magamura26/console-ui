"""
searchbox.py - ask what to look for, and say at once what is wrong with it.

``search_box(app, title, prompt)`` is ``App.input_box`` for the searches that
take ``re:pattern``: ``FileViewer`` and ``EditorView`` ask with it. While the
text begins with ``re:`` the pattern is checked at every key. An error stands
below the field in the language of the screen, with the character it is at,
and a mark points at that character; Enter on such a pattern does not close
the box. F1 shows a few patterns with what they find.

    from console_ui.searchbox import regex_error, search_box
    text = search_box(app, "Search", "Text, hex:de ad or re:pattern")
    regex_error("(a")           # ("a ( without its )", 0)

``replace_box(app, title, prompt, regex)`` asks for the text that replaces what
``regex`` finds, and treats a wrong one (``\\3`` with two groups) the same way.

``PatternCheck`` and ``ReplacementCheck`` are the same for a program that draws
the field itself.

The pattern is compiled, never matched, so the check costs nothing on a large
file. One of more than ``CHECKED`` characters is not looked at: the search
answers for it.
"""
import re
import warnings

from . import i18n
from .dialogs import _Win, _frame, _hint
from .screen import display_width
from .themes import part
from .widgets import TextInput, col_of

__all__ = ["CHECKED", "PatternCheck", "ReplacementCheck", "regex_error",
           "replace_box", "replacement_error", "search_box"]

#: Characters of the longest pattern that is checked while it is typed.
CHECKED = 1000

# How the messages of ``re`` begin (3.9 to 3.14), and the text for each. One
# that is not here is shown as Python says it.
_SAID = (
    ("missing ), unterminated subpattern", "open"),
    ("missing ), unterminated comment", "open"),
    ("unbalanced parenthesis", "close"),
    ("unterminated character set", "set"),
    ("bad character range", "range"),
    ("nothing to repeat", "repeat"),
    ("multiple repeat", "twice"),
    ("min repeat greater", "order"),
    ("bad escape (end", "end"),
    ("bad escape", "escape"),
    ("incomplete escape", "escape"),
    ("octal escape", "escape"),
    ("undefined character name", "escape"),
    ("invalid group reference", "group"),
    ("bad group number", "group"),
    ("unknown group name", "group"),
    ("cannot refer to", "group"),
    ("bad character in group name", "name"),
    ("missing group name", "name"),
    ("missing >", "name"),
    ("missing ), unterminated name", "name"),
    ("redefinition of group", "name"),
    ("global flags not at the start", "flags"),
    ("unknown extension", "extension"),
    ("unexpected end of pattern", "extension"),
    ("bad inline flags", "extension"),
    ("unknown flag", "extension"),
    ("missing flag", "extension"),
    ("missing -", "extension"),
    ("missing :", "extension"),
    ("look-behind requires", "behind"),
)

# The same for a replacement text.
_SAID_NEW = (
    ("bad escape", "editor.replace.bad.escape"),
    ("octal escape", "editor.replace.bad.escape"),
    ("invalid group reference", "viewer.regex.group"),
    ("missing <", "editor.replace.bad.name"),
    ("missing >", "editor.replace.bad.name"),
    ("missing group name", "editor.replace.bad.name"),
    ("bad character in group name", "editor.replace.bad.name"),
)


def _at(text, pos, encoding):
    """The index of the character of ``text`` that holds the byte ``pos``."""
    at = size = 0
    for ch in text:
        size += len(ch.encode(encoding))
        if size > pos:
            break
        at += 1
    return at


def regex_error(pattern, encoding="utf-8"):
    """What is wrong with the regular expression ``pattern``: None, or
    ``(text, at)``. ``text`` is in the language in use; ``at`` is the index of
    the character it is about, None when ``re`` names no place. As the search
    does it, the pattern is compiled as the bytes it has in ``encoding``."""
    try:
        data = pattern.encode(encoding)
    except UnicodeEncodeError as e:
        return i18n.t("viewer.regex.char", encoding=encoding), e.start
    try:
        with warnings.catch_warnings():         # of what a later Python may read otherwise
            warnings.simplefilter("ignore")
            re.compile(data, re.MULTILINE)
    except re.error as e:
        key = next((key for said, key in _SAID if e.msg.startswith(said)), None)
        text = i18n.t("viewer.regex." + key) if key else e.msg
        return text, None if e.pos is None else _at(pattern, e.pos, encoding)
    except (OverflowError, RecursionError):
        return i18n.t("viewer.regex.large"), None
    return None


def replacement_error(repl, regex, encoding="utf-8"):
    """What is wrong with ``repl`` as the text that replaces a match of
    ``regex`` (a compiled bytes pattern), where ``\\1`` and ``\\g<name>`` stand
    for its groups: None, or ``(text, at)`` as ``regex_error`` has it."""
    try:
        data = repl.encode(encoding)
    except UnicodeEncodeError as e:
        return i18n.t("viewer.regex.char", encoding=encoding), e.start
    try:
        regex.sub(data, b"", count=1)           # read before anything is looked for
    except re.error as e:
        key = next((key for said, key in _SAID_NEW if e.msg.startswith(said)), None)
        return (i18n.t(key) if key else e.msg,
                None if e.pos is None else _at(repl, e.pos, encoding))
    except (IndexError, ValueError):            # no group of that name; a number too long
        return i18n.t("viewer.regex.group"), None
    return None


class PatternCheck(object):
    """The check of what stands in ``field`` (a ``TextInput``), and the two
    rows below it: a mark under the character that is wrong, and the message."""

    PREFIX = "re:"                      # what a text begins with that is checked
    NOTE = "viewer.search.examples.key"  # what stands there while nothing is wrong

    def __init__(self, field, encoding="utf-8"):
        self.field = field
        self.encoding = encoding
        self._known = None              # the question answered last, and its answer

    @property
    def active(self):
        """Is it a pattern?"""
        return self.field.value.startswith(self.PREFIX)

    def _look(self, text):
        return regex_error(text, self.encoding)

    def error(self):
        """``(text, at)`` as ``regex_error`` has it, or None."""
        value = self.field.value
        if not self.active or len(value) > CHECKED + len(self.PREFIX):
            return None
        asked = value, self.encoding, i18n.t("viewer.regex.at")
        if self._known is None or self._known[0] != asked:
            self._known = asked, self._look(value[len(self.PREFIX):])
        return self._known[1]

    def message(self):
        """The error in words, with the number of its character (from 1,
        without the ``re:``), or ``""``."""
        wrong = self.error()
        if wrong is None:
            return ""
        text, at = wrong
        return text if at is None else i18n.t("viewer.regex.at", error=text, n=at + 1)

    def draw(self, scr, x, y, w, muted, bg):
        """The rows ``y`` and ``y + 1``. A place that has scrolled out of the
        field is shown by an arrow at its edge."""
        field, wrong = self.field, self.error()
        if wrong is None:
            if self.active and self.NOTE:
                scr.text(x, y + 1, i18n.t(self.NOTE), muted, bg, clip=w, ellipsis=True)
            return
        inner = field._inner()
        if wrong[1] is not None and inner > 0:
            col = (col_of(field.value, wrong[1] + len(self.PREFIX))
                   - field._start(field.value, inner))
            glyph = "◂" if col < 0 else "▸" if col >= inner else "▲"
            scr.put(field._field_x() + 1 + max(0, min(inner - 1, col)), y, glyph, "danger", bg)
        scr.text(x, y + 1, self.message(), "danger", bg, clip=w, ellipsis=True)

    @staticmethod
    def examples(app):
        """The patterns behind F1."""
        app.message_box("info", i18n.t("viewer.search.examples.title"),
                        i18n.t("viewer.search.examples").split("\n"))


class ReplacementCheck(PatternCheck):
    """The check of a field that holds the replacement for ``regex`` (a
    compiled bytes pattern)."""

    PREFIX = ""
    NOTE = None

    def __init__(self, field, regex, encoding="utf-8"):
        super().__init__(field, encoding)
        self.regex = regex

    def _look(self, text):
        return replacement_error(text, self.regex, self.encoding)


def search_box(app, title, prompt, value="", encoding="utf-8"):
    """Modal one-line prompt for a search. Returns the string, or None if
    cancelled. Keys and mouse are those of ``App.input_box``, with F1 for the
    examples; a ``re:`` pattern that is wrong does not leave the box.
    ``encoding`` is the one of the text that is searched."""
    ti = TextInput(0, 0, w=10, value=str(value))
    return _box(app, title, prompt, ti, PatternCheck(ti, encoding),
                i18n.t("viewer.search.hint"), help=True)


def replace_box(app, title, prompt, regex, value="", encoding="utf-8"):
    """Modal one-line prompt for the text that replaces what ``regex`` (a
    compiled bytes pattern) finds. Returns the string, ``""`` too, or None if
    cancelled; a text that names a group ``regex`` does not have, or has an
    unknown escape, does not leave the box."""
    ti = TextInput(0, 0, w=10, value=str(value))
    return _box(app, title, prompt, ti, ReplacementCheck(ti, regex, encoding),
                i18n.t("dialog.input.hint"))


def _box(app, title, prompt, ti, check, hint, help=False):
    win = _Win()

    def geom(scr):
        return win.rect(scr, max(display_width(str(title)) + 8,
                                 display_width(str(prompt)) + 6,
                                 display_width(hint) + 6, 64), 7)

    def place(scr):
        x, y, w, h = geom(scr)
        ti.x, ti.y, ti.w = x + 2, y + 2, max(4, w - 4)
        return x, y, w, h

    def draw(scr):
        x, y, w, h = place(scr)
        pal = app.palette
        bg, dim = part(pal, "dialog", "bg"), part(pal, "dialog", "dim")
        _frame(scr, x, y, w, h, title, pal=pal)
        scr.fill(x + 1, y + 1, w - 2, h - 2, " ", part(pal, "dialog", "fg"), bg)
        scr.text(x + 2, y + 1, str(prompt), dim, bg, 0, clip=w - 4, ellipsis=True)
        ti.draw(scr, pal, app, True)
        check.draw(scr, x + 2, y + 3, w - 4, dim, bg)
        _hint(scr, x, y + h - 2, w, hint, pal=pal)

    def handle(ev):
        if isinstance(ev, tuple):
            if win.handle(ev, geom(app.screen)):
                return app._CONTINUE
            if ev[0] == "MOUSE_DOWN":
                place(app.screen)
                if ev[2] == ti.y and ti.x <= ev[1] < ti.x + ti.w:
                    ti.on_click(app, ev[1] - ti.x, 0)
            elif ev[0] == "PASTE":
                ti.on_paste(ev[1], app)
            return app._CONTINUE
        if ev == "ENTER":
            return ti.value if check.error() is None else app._CONTINUE
        if ev in ("ESCAPE", "CTRL_Q", "CTRL_C"):
            return None
        if ev == "F1" and help:
            check.examples(app)
        else:
            ti.on_key(ev, app)
        return app._CONTINUE

    return app.modal(handle, draw)
