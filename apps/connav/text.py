"""Every text ConNAV shows, in one table: ``en.json`` beside this file.
``t(key, **kw)`` formats one entry. The file engine gives codes and data,
never sentences; ``error(code, ...)`` is where a code becomes a sentence.

A translation is another file of the same keys; ``load(name)`` reads one
over the English table, so a key it lacks stays English. ``language`` is the
one that is loaded, ``known(name)`` tells whether there is a file for one.

``shown(value)`` makes a text of somebody else safe to be drawn: a file name is
data of whoever made the file, and it must not move the cursor, clear the
screen, turn the reading direction around or cover the rows above it.

There are two such functions, and one rule which to take. Where the user goes
by the text, it is ``shown`` here: a name in a panel or a title, a path or the
text of a link in a question, a message. Nothing of it is lost: what cannot be
drawn reads as its escape, so two names that differ look different, and a field
can take the text back (``unshown``). Where the text is only a hint beside what
the user goes by, in one row, it is ``core.shown(text, cells)`` of the engine:
it puts a "?" for each such character and cuts the end off, and two names can
look the same."""
import json
import pkgutil
import re
import unicodedata

__all__ = ["TEXT", "t", "has", "error", "known", "load", "shown", "shown_command", "unshown"]

# What `shown` writes as an escape: the control characters of C0 and C1 and
# DEL; the line and paragraph separators; the characters that change the
# direction of text (marks, embeddings, overrides, isolates); surrogates,
# which stand alone in a str (a byte of a name that is no text); and what
# looks like a blank or like nothing and has no use in a name (soft hyphen,
# fillers, U+2800, zero width space, byte order mark, tags).
_UNSAFE = re.compile("[\x00-\x1f\x7f-\x9f\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180e"
                     "\u200b\u200e\u200f\u2028-\u202e\u2060-\u206f\u2800\u3164\ufeff"
                     "\uffa0\ufff9-\ufffb\ud800-\udfff\U0001d173-\U0001d17a\U000e0000-\U000e0fff]")
#: Marks (accents and the like) that may stand on one character: more of them
#: grow out of their row.
MARKS = 2
# What does have a use, as other blanks and in emoji: seen in a command.
_UNSEEN = re.compile("[\u00a0\u1680\u180b-\u180f\u2000-\u200f\u202f\u205f\u3000"
                     "\ufe00-\ufe0f]|(?<= ) {3,}")


def _escape(match):
    n = ord(match.group())
    return "\\x%02x" % n if n < 0x100 else "\\u%04x" % n if n < 0x10000 else "\\U%08x" % n


def _marks(value):
    """``value`` with an escape for every mark beyond ``MARKS`` on one
    character, and for one that has no character before it."""
    out, on = [], MARKS
    for c in value:
        if unicodedata.category(c)[0] == "M":
            on += 1
            if on > MARKS:
                c = "\\u%04x" % ord(c) if ord(c) < 0x10000 else "\\U%08x" % ord(c)
        elif c not in "\u200c\u200d":   # (joiners: what follows is still on that character)
            on = 0
        out.append(c)
    return "".join(out)


def shown(value, lines=False):
    """``value`` (any text, or ``str()`` of it) for a terminal that is not
    console_ui's screen. Every character that a terminal acts on instead
    of drawing reads as an escape: U+0000 to U+001F and U+007F to U+009F
    as ``\\xNN``; U+2028, U+2029, the direction controls, lone surrogates
    and what draws as a blank or as nothing and has no use in a name
    (``_UNSAFE``) as ``\\uNNNN``, and so does each mark on a character that has
    ``MARKS`` of them. With ``lines`` a line feed stays one (for a text of
    several lines that ConNAV wrote itself). Everything else is as it was;
    a backslash that was there stays single, so the result is for reading,
    not for parsing."""
    if not isinstance(value, str):
        value = str(value)
    if lines:
        return "\n".join(shown(part) for part in value.split("\n"))
    value = _UNSAFE.sub(_escape, value)
    return value if value.isascii() else _marks(value)


def shown_command(value):
    """``shown`` for a command somebody is to say yes to: every character
    that cannot be seen reads as an escape, and a run of more than three blanks as
    one with its count."""
    def seen(match):
        run = match.group()
        return t("text.blanks", count=len(run) + 1) if run[0] == " " else _escape(match)
    return _UNSEEN.sub(seen, shown(value))


_PACKAGE = __name__.rpartition(".")[0]


def unshown(typed, value):
    """What a form field means that began with ``shown(value)``: ``value``
    itself while the text was left as it was, else what was typed. A field
    never holds the raw text of a name, and a name is never read back from
    its escapes."""
    return value if typed == shown(value) else typed


def _table(name):
    """The table ``<name>.json`` of this package, {} when there is none.
    Read through the import system, so it works from a wheel too."""
    try:
        raw = pkgutil.get_data(_PACKAGE, name + ".json")
    except (OSError, ValueError):
        return {}
    if raw is None:
        return {}
    try:
        table = json.loads(raw.decode("utf-8"))
    except ValueError:
        return {}
    return table if isinstance(table, dict) else {}


TEXT = _table("en")
#: The language ``TEXT`` is in: "en", or what ``load`` found a table for.
language = "en"


def _named(name):
    """Can ``name`` be the name of a language ("de", "pt-br")?"""
    return isinstance(name, str) and name.replace("-", "").isalnum() and len(name) <= 16


def known(name):
    """Is there a table of the language ``name``?"""
    return name == "en" or _named(name) and bool(_table(name))


def load(name):
    """Put the table of the language ``name`` ("de": ``de.json``) over the
    English one. True when there was such a table."""
    global language
    if not _named(name):
        return False
    table = _table(name)
    fresh = _table("en")
    fresh.update(table)
    # (a worker may ask for a text meanwhile: no key is gone for a moment)
    TEXT.update(fresh)
    for key in set(TEXT) - set(fresh):
        del TEXT[key]
    language = name if table else "en"
    return bool(table)


def has(key):
    return key in TEXT


def _filled(line, kw):
    """``line`` with ``kw`` put in; ``line`` as it is when it does not take
    them (a translation with a placeholder of another name, a stray brace,
    an entry that is no text)."""
    try:
        return line.format(**kw)
    except Exception:  # noqa: BLE001  (whatever a format string can raise)
        return line


def t(_id, **kw):
    """The text ``_id``; with ``kw`` formatted (a list: every line). A text
    never stops the program: a key the table lacks reads as itself, and an
    entry that cannot take ``kw`` reads unformatted."""
    value = TEXT.get(_id, _id)
    if not kw:
        return value
    if isinstance(value, list):
        return [_filled(line, kw) for line in value]
    return _filled(value, kw)


def error(code, path=None, reason=None):
    """The sentence for an engine error, from its code, the path it is about
    and its ``reason`` (a junction of another machine is "unsupported" with a
    reason, and has a sentence of its own). The engine's ``detail`` is not
    part of it: that is English from the engine or the system, for a log or a
    line of details, and a caller that wants it has it beside the sentence
    (``error_detail``)."""
    if (code, reason) == ("unsupported", "junction"):
        code = "away-junction"
    key = "error.%s" % (code,)
    what = t(key) if key in TEXT else t("error.other", code=code)
    if path:
        what = t("error.with_path", what=what, path=path)
    return what
