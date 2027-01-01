"""The dialog for the attributes of entries: owner and group, the rights as boxes
and as a number, the flags of the file system, the times; on Windows its four
attributes in place of rights and flags.

``AttrsBox`` shows ``Facts``, what is true of the entries now, and keeps what
the user wants instead. A box has three states: on, off, and "[?]", as it is,
for entries that differ. Only what was touched is changed: ``options`` gives it
as the options of the job "attrs" (``core.attrs``). The module reads no file and
starts no job; that is ``features.attributes``.
"""
import datetime
import time

from console_ui import i18n
from console_ui.calendar_model import read_date
from console_ui.dialogs import _Win
from console_ui.screen import BOLD, display_width
from console_ui.themes import part
from console_ui.widgets import DatePicker, TextInput, draw_hot, parse_hotkey

from .. import text
from .fit import cut_middle

__all__ = ["AttrsBox", "Facts", "BitsBox", "TIMES", "WIN_ATTRIBUTES", "ls_form", "symbolic", "time_ns",
           "time_text"]

#: The attributes of Windows: (key, bit).
WIN_ATTRIBUTES = (("readonly", 0x1), ("hidden", 0x2), ("system", 0x4), ("archive", 0x20))
#: The rows of the times: (key, the option of the job, can it be set?).
TIMES = (("accessed", "atime_ns", True), ("modified", "mtime_ns", True),
         ("made", "ctime_ns", True), ("changed", None, False))
#: The rights: a row of the block each, with the bit above its three.
_ROWS = (("user", 6, 0o4000), ("group", 3, 0o2000), ("other", 0, 0o1000))
_BITS = 0o7777
IMMUTABLE, APPEND = 0x10, 0x20
#: Columns of the dialog.
WIDE = 74
_EPOCH = datetime.datetime(1970, 1, 1, tzinfo=datetime.timezone.utc)


class Facts:
    """What is true of the entries now; None where they differ or where nobody
    knows.

    ``count``, ``folders``, ``links``   how many there are; ``whole`` False:
                  not all were looked at, so there can be more of the last two
    ``linked``    the locations of the links
    ``info``      the line that says what the entry is
    ``owner``, ``group``   numbers; on Windows ``owner`` is the text of an
                  identifier and ``group`` None
    ``names``     ``{("user" or "group", number): name}``
    ``accounts``  ``{"user" or "group": (rows, are they all?)}``: what the files
                  of this machine say, ``(number, name)`` each; None on Windows
    ``give``, ``regroup``   may this process change the owner, and the group?
    ``rights``    ``{bit: True, False or None}``, or None without rights
    ``letter``    the first letter of the ``ls`` form
    ``attributes``  the same for the attributes of Windows
    ``flags``     ``{bit: ...}`` of the flags the file system knows, or None
    ``locked``    ``{bit: why}`` of the flags or the attributes that are not
                  changed here: the end of a key ``attr.locked.``
    ``sure``      False: which flags there are is a guess
    ``times``     ``{key: milliseconds since 1970 or None}``
    ``site``      True: the entries are on an SFTP site. Owner and group are
                  numbers of the server, and set by number
    ``called``    ``{("user" or "group", number): name}``, what the server
                  calls them: shown beside the number, and nothing else
    ``yours``     what the account that is logged in on the server may do
                  with every one of them (``ui.rights``), a text, or None
    ``mixed``     True, with ``site``: they are on two sites, or on a site and
                  elsewhere. Owner and group are not shown and not changed
    """

    def __init__(self, **known):
        self.count, self.folders, self.links = 1, 0, 0
        self.whole = True
        self.site = self.mixed = False
        self.linked = ()
        self.info = ""
        self.owner = self.group = None
        self.names, self.accounts = {}, None
        self.called, self.yours = {}, None
        self.give = self.regroup = False
        self.rights = self.attributes = self.flags = None
        self.letter = "-"
        self.locked, self.sure = {}, True
        self.times = {}
        for name, value in known.items():
            if name not in self.__dict__:
                raise TypeError(name)
            setattr(self, name, value)


# ---------------------------------------------------------------------------
# a mode and a time as text
# ---------------------------------------------------------------------------

def ls_form(mode, letter="-"):
    """``-rw-r-----``."""
    out = [letter]
    for shift, special, on in ((6, 0o4000, "s"), (3, 0o2000, "s"), (0, 0o1000, "t")):
        bits = mode >> shift
        out += ["r" if bits & 4 else "-", "w" if bits & 2 else "-"]
        if mode & special:
            out.append(on if bits & 1 else on.upper())
        else:
            out.append("x" if bits & 1 else "-")
    return "".join(out)


def symbolic(on, off):
    """Bits that are set and cleared, as chmod reads them: "u+rw g-w +t"."""
    out = []
    for who, shift, special in (("u", 6, 0o4000), ("g", 3, 0o2000), ("o", 0, 0)):
        for sign, bits in (("+", on), ("-", off)):
            said = "".join(c for c, bit in (("r", 4), ("w", 2), ("x", 1)) if bits >> shift & bit)
            if special and bits & special:
                said += "s"
            if said:
                out.append(who + sign + said)
    for sign, bits in (("+", on), ("-", off)):
        if bits & 0o1000:
            out.append(sign + "t")
    return " ".join(out)


def date_form():
    """``(pattern, how it reads)`` of a date: the one of the panels, in the
    language of the user. One with more in it than numbers is not typed."""
    pattern = said = i18n.t("fmt.date")
    for number, letters in (("%Y", "YYYY"), ("%m", "MM"), ("%d", "DD")):
        if number not in said:
            return "%Y-%m-%d", "YYYY-MM-DD"
        said = said.replace(number, letters)
    return (pattern, said) if "%" not in said else ("%Y-%m-%d", "YYYY-MM-DD")


def _here(at):
    """``at`` in the zone of the user. Windows has no local time before 1970:
    the offset of the winter then."""
    try:
        return at.astimezone()
    except (OSError, ValueError):
        return at.astimezone(datetime.timezone(datetime.timedelta(seconds=-time.timezone)))


def time_text(ms):
    """``(date, clock)`` of a time in the zone of the user, two empty texts
    for None and for one the system cannot place."""
    if ms is None:
        return "", ""
    try:
        at = _here(_EPOCH + datetime.timedelta(milliseconds=ms))
        return at.strftime(date_form()[0]), "%s.%03d" % (at.strftime("%H:%M:%S"),
                                                         at.microsecond // 1000)
    except (OverflowError, OSError, ValueError):
        return "", ""


class NoHour(ValueError):
    """A time of the hour that is left out when the clock goes forward."""


def time_ns(date, clock):
    """The nanoseconds of what stands in the two fields; without a clock it is
    midnight. ``ValueError``, a ``NoHour`` for a time the zone does not have."""
    clock = clock.strip() or "00:00:00"
    day = read_date(date, date_form()[0])
    if day is None:
        raise ValueError(date)
    for form in ("%H:%M:%S.%f", "%H:%M:%S", "%H:%M"):
        try:
            at = datetime.datetime.combine(day, datetime.datetime.strptime(clock, form).time())
        except ValueError:
            continue
        try:
            # the offset of that hour: that of the zone at about the same time, then exact
            real = at.replace(tzinfo=datetime.timezone.utc)
            for _twice in range(2):
                real = at.replace(tzinfo=_here(real).tzinfo)
            if _here(real.astimezone(datetime.timezone.utc)).replace(tzinfo=None) != at:
                raise NoHour(clock)
            return (real - _EPOCH) // datetime.timedelta(microseconds=1) * 1000
        except (OverflowError, OSError):
            break
    raise ValueError(date)


# ---------------------------------------------------------------------------
# the dialog
# ---------------------------------------------------------------------------

class _Item:
    """Something the cursor can stand on. ``x`` and ``y`` count from the corner
    of the box."""
    __slots__ = ("id", "kind", "x", "y", "w", "label", "hot", "letter")

    def __init__(self, id, kind, x, y, w, label=""):  # noqa: A002
        self.id, self.kind, self.x, self.y, self.w = id, kind, x, y, w
        self.label, self.hot, self.letter = parse_hotkey(label)


class AttrsBox:
    """``what``: the name or the number of the entries. ``run()`` answers with
    "set", or None when it was left; "link" when the box for the links was
    changed, which needs other facts (``load``); "directory" when the box for
    that was changed; "flags", "attributes", "owner", "group" and "name" when a
    list or a question has to be shown. What was touched stays for the next
    ``run``.

    ``learned``: names that were asked for, as ``Facts.names``. ``waits``: None,
    "names" while somebody is asked for them, "account" while it is for the
    owner or group the user typed; there is nothing to set until that is known."""

    def __init__(self, app, what, facts):
        self.app, self.what = app, what
        self.follow = self.numbers = self.deep = self.x_form = self.directory = False
        self.learned, self.waits = {}, None
        self.touched = set()
        self.now = {}                   # id of a box -> True, False or None
        self.owner = self.group = None
        self.info = TextInput(0, 0)
        self.octal = TextInput(0, 0)
        self.fields = {("clock", key): TextInput(0, 0) for key, _o, _s in TIMES}
        for key, _option, _set in TIMES:
            # a day, or the word for the moment of the change
            self.fields["date", key] = DatePicker(0, 0, fmt=date_form()[0], parse=self._is_now)
        self.row = "modified"           # the time the three buttons are about
        self.at = None                  # the id under the cursor
        self.said = None                # what was wrong with the last key
        self.win = _Win()
        self.load(facts)

    # ---- what is true and what is wanted ---------------------------------------------
    def load(self, facts):
        """Show other facts; what was touched stays."""
        self.facts = facts
        self._fill(self.info, facts.info)
        self.info.caret = 0
        self._untouched()

    def _untouched(self):
        """What the user did not touch shows what it was."""
        facts = self.facts
        for kind, known in (("mode", facts.rights), ("attr", facts.attributes),
                            ("flag", facts.flags)):
            for bit in known or ():
                if (kind, bit) not in self.touched:
                    self.now[kind, bit] = self.was((kind, bit))
        for who in ("owner", "group"):
            if who not in self.touched:
                setattr(self, who, self.was(who))
        for key, _option, _set in TIMES:
            if key not in self.touched:
                self._time(key, time_text(self.was(key)))
        self._number()

    @staticmethod
    def _fill(field, said):
        if isinstance(field, DatePicker):
            field.text = said
        else:
            field.value, field.caret, field.sel_anchor = said, len(said), None

    @staticmethod
    def _is_now(said):
        return said.strip().casefold() == text.t("attr.now").casefold()

    def _said(self, key):
        """What stands in the two fields of a time."""
        return self.fields["date", key].text, self.fields["clock", key].value

    def _time(self, key, said):
        for kind, one in zip(("date", "clock"), said):
            self._fill(self.fields[kind, key], one)

    def was(self, id):  # noqa: A002
        """What a box, an owner, a group or a time was when the facts were
        read. None, "as it is", where the entries differ; and for all of them
        while the change is for what is in folders too, which nobody looked
        at."""
        facts = self.facts
        if self.deep:
            return None
        if id in ("owner", "group"):
            return getattr(facts, id)
        if isinstance(id, str):
            return facts.times.get(id)
        known = {"mode": facts.rights, "attr": facts.attributes, "flag": facts.flags}[id[0]]
        return (known or {}).get(id[1])

    def mode(self):
        """All rights as a number, or None when one of them is "as it is"."""
        if self.facts.rights is None:
            return None
        bits = [(bit, self.now["mode", bit]) for bit in self.facts.rights]
        return None if any(on is None for _b, on in bits) else sum(b for b, on in bits if on)

    def _number(self):
        """Write the field with the number anew, from the boxes."""
        mode = self.mode()
        self._fill(self.octal, "" if mode is None else "%04o" % mode)

    def _typed(self):
        """The number was edited: the boxes follow when it is one."""
        said = self.octal.value.strip()
        if len(said) in (3, 4) and not said.strip("01234567"):
            for bit in self.facts.rights:
                self._turn(("mode", bit), bool(int(said, 8) & bit))

    def _turn(self, id, value):  # noqa: A002
        self.now[id] = value
        if value is None:
            self.touched.discard(id)
        else:
            self.touched.add(id)

    def _toggle(self, id):  # noqa: A002
        """On, off, and "as it is" where that was so before."""
        now = self.now[id]
        if self.was(id) is None:
            self._turn(id, {None: True, True: False, False: None}[now])
        else:
            self._turn(id, not now)

    def _wanted(self, kind):
        """``(bits to set, bits to clear)``: what is not as it was."""
        on = off = 0
        for id in self.touched:  # noqa: A001
            if id[0] == kind and self.now[id] is not self.was(id):
                if self.now[id]:
                    on |= id[1]
                else:
                    off |= id[1]
        return on, off

    def time_of(self, key):
        """What is wanted of a time: None, "now" or nanoseconds."""
        said = tuple(one.strip() for one in self._said(key))
        if not any(said) or said == time_text(self.was(key)):
            return None
        if self._is_now(said[0]):
            return "now"
        try:
            return time_ns(*said)
        except NoHour:
            raise ValueError(text.t("attr.no_hour", date=said[0], clock=said[1]))
        except ValueError:
            raise ValueError(text.t(
                "attr.bad_time", name=parse_hotkey(text.t("attr.time." + key))[0],
                form=date_form()[1]))

    def options(self):
        """The options of the job for what was touched, {} for nothing.
        ``ValueError`` with a sentence for a field that says nothing of the
        kind."""
        out = {}
        if self.facts.rights is not None:
            said, mode = self.octal.value.strip(), self.mode()
            if said and (said.strip("01234567") or len(said) not in (3, 4)) or \
                    not said and mode is not None:
                raise ValueError(text.t("attr.bad_mode"))
            on, off = self._wanted("mode")
            if self.deep and self.x_form and on & 0o111:
                out["mode_x"] = on & 0o111
                on &= ~0o111
            if on:
                out["mode_set"] = on
            if off:
                out["mode_clear"] = off
        for who, option in (("owner", "uid"), ("group", "gid")):
            value = getattr(self, who)
            if value != self.was(who):
                out[option] = value
        for kind, name in (("attr", "attrs"), ("flag", "inode")):
            on, off = self._wanted(kind)
            if on:
                out[name + "_set"] = on
            if off:
                out[name + "_clear"] = off
        for key, option, can in TIMES:
            value = self.time_of(key) if can and key in self.facts.times else None
            if value is not None:
                out[option] = value
        if out and self.deep:
            out["recursive"] = True
        if out and self.follow:
            out["follow"] = True
        return out

    def changes(self, options):
        """``options`` as lines to read."""
        out, get = [], options.get
        on, off = get("mode_set", 0) | get("mode_x", 0), get("mode_clear", 0)
        whole = on if on | off == _BITS else None if self.deep or not on | off else self.mode()
        if whole is not None and not get("mode_x"):
            out.append(text.t("attr.does.mode", mode="%04o" % whole, form=ls_form(whole, "")))
        elif on | off:
            out.append(text.t("attr.does.rights", rights=symbolic(on, off)))
        if get("mode_x"):
            out.append(text.t("attr.does.x"))
        for option, who in (("uid", "owner"), ("gid", "group")):
            if option in options:
                out.append(text.t("attr.does." + who, name=self.account(who, get(option))))
        for which, kind in (("attrs", "attr"), ("inode", "flag")):
            for end in ("set", "clear"):
                bits = get("%s_%s" % (which, end), 0)
                if bits:
                    out.append(text.t("attr.does." + end, names=", ".join(
                        self.bit_name(kind, bit) for bit in _ones(bits))))
        for key, option, _can in TIMES:
            if option in options:
                value = options[option]
                out.append("%s: %s" % (
                    parse_hotkey(text.t("attr.time." + key))[0], text.t("attr.now")
                    if value == "now" else " ".join(time_text(value // 1000000))))
        return out

    @staticmethod
    def bit_name(kind, bit):
        """``kind``: "flag" of a file system, "attr" of Windows."""
        return text.t("attr.%s.%d" % (kind, bit))

    def letters(self):
        """The ``ls`` form of the boxes, with "?" where one is as it is."""
        known = self.facts.rights
        if known is None:
            return ""
        now = {bit: self.now["mode", bit] for bit in known}
        said = ls_form(sum(bit for bit, on in now.items() if on), self.facts.letter)
        out = [said[0]]
        for i, letter in enumerate(said[1:]):
            about = [now[0o400 >> i]] + ([now[0o4000 >> i // 3]] if i % 3 == 2 else [])
            out.append("?" if None in about else letter)
        return "".join(out)

    def account(self, who, value):
        """The owner or the group as it reads."""
        if value is None:
            return text.t("attr.as_it_is" if self.deep else "attr.differ")
        kind = {"owner": "user", "group": "group"}[who]
        if self.facts.site:             # the number is what counts there
            name = self.facts.called.get((kind, value))
            return str(value) if name is None else "%s  (%s)" % (value, text.shown(name))
        name = self.named(kind, value)
        if name is None:
            return str(value)
        name = text.shown(name)
        return "%s (%s)" % (value, name) if self.numbers else name

    def named(self, kind, value):
        """The name of a number, None when it is not known here."""
        return self.learned.get((kind, value), self.facts.names.get((kind, value)))

    # ---- the layout -----------------------------------------------------------------------
    def layout(self):
        """``(items, rules, words, height)``: what the cursor can stand on, the
        lines across with their titles, and the texts ``(x, y, text, role)``."""
        facts, items, rules, words = self.facts, [], [], []
        right = WIDE - 2

        def item(id, kind, x, y, label, w=None):  # noqa: A002
            wide = display_width(label.replace("&", ""))
            if w is None:
                w = wide + 4
            items.append(_Item(id, kind, x, y, w, label))
            return x + w

        def button(id, y, name, x=None):  # noqa: A002
            label = text.t("attr." + name)
            w = display_width(label.replace("&", "")) + 4
            return item(id, "button", right - w if x is None else x, y, label)

        words.append((None, 1, text.t("attr.for"), "fg"))
        words.append((None, 2, cut_middle(self.what, WIDE - 6), "fg"))
        rules.append((3, ""))
        y = 4
        words.append((2, y, text.t("attr.info"), "label"))
        item("info", "info", 12, y, "", WIDE - 14)
        items[-1].letter = parse_hotkey(text.t("attr.info"))[2]
        y += 1
        rules.append((y, text.t("attr.ownership")))
        if facts.attributes is not None:                # Windows
            y += 1
            words.append((2, y, text.t("attr.owner"), "label"))
            name = self.named("user", facts.owner)
            said = (text.shown(name) + "  " if name else "") + (facts.owner or "?")
            words.append((12, y, cut_middle(said, WIDE - 14 if name else 38), "fg"))
            if facts.owner and not name:
                button("name", y, "name")
        else:
            for who in ("owner", "group"):
                y += 1
                words.append((2, y, text.t("attr." + who), "label"))
                item(who, "combo", 12, y, "", WIDE - 14)
                items[-1].letter = parse_hotkey(text.t("attr." + who))[2]
            y += 1
            if facts.site:
                # nobody here knows the accounts of a server: the two boxes for
                # that are not there, and the row says why
                room = right - display_width(text.t("attr.own.original").replace("&", "")) - 8
                words.append((2, y, cut_middle(text.t("attr.mixed" if facts.mixed else "attr.site"),
                                               room), "muted"))
            else:
                x = item("numbers", "check", 2, y, text.t("attr.numbers"))
                x = item("directory", "check", x + 2, y, text.t("attr.directory"))
                if self.waits:
                    words.append((x + 1, y, text.t("attr.asking"), "accent"))
            button("own.original", y, "own.original")
        y += 1
        if facts.attributes is not None:
            rules.append((y, text.t("attr.attributes")))
            y += 1
            x = 2
            for key, bit in WIN_ATTRIBUTES:
                x = item(("attr", bit), "check", x, y, text.t("attr." + key)) + 2
            button("attr.original", y, "mode.original")
            y += 1
            button("attributes", y, "all_attributes", 2)
        else:
            rules.append((y, (text.t("attr.permissions") + "  " + self.letters()).rstrip()))
            for n, (who, shift, special) in enumerate(_ROWS):
                y += 1
                words.append((2, y, text.t("attr.row." + who), "label"))
                for i, (name, bit) in enumerate((("r", 4), ("w", 2), ("x", 1))):
                    item(("mode", bit << shift), "check", 14 + 7 * i, y,
                         text.t("attr." + name) if n == 0 else text.t("attr." + name).replace("&", ""))
                item(("mode", special), "check", 37, y, text.t("attr.special." + who))
                words += [(35, y, "\u2502", "border"), (50, y, "\u2502", "border")]
                if n == 0:
                    words.append((52, y, text.t("attr.octal"), "label"))
                elif n == 1:
                    first = facts.rights and [on for on in facts.rights.values()]
                    known = first and None not in first
                    words.append((52, y, "%04o" % sum(b for b, on in facts.rights.items() if on)
                                  if known else "----", "fg"))
                    item("octal", "field", 60, y, "", 8)
                    items[-1].letter = parse_hotkey(text.t("attr.octal"))[2]
                else:
                    button("mode.original", y, "mode.original", 52)
            y += 1
            # (a server says nothing of flags)
            rules.append((y, text.t("attr.flags" if facts.yours is None else "attr.yours")))
            y += 1
            if facts.yours is not None:
                words.append((2, y, cut_middle(facts.yours, WIDE - 4), "fg"))
            elif not facts.flags:
                words.append((2, y, text.t("attr.no_flags"), "muted"))
            else:
                x = 2
                for bit, name in ((IMMUTABLE, "immutable"), (APPEND, "append")):
                    if bit in facts.flags:
                        x = item(("flag", bit), "check", x, y, text.t("attr." + name)) + 2
                why = next((facts.locked[bit] for bit in (IMMUTABLE, APPEND)
                            if bit in facts.locked), None)
                if why is not None:
                    said = text.t("attr.locked." + why)
                    room = right - x - display_width(text.t("attr.all_flags").replace("&", "")) - 5
                    if display_width(said) <= room:
                        words.append((x, y, said, "muted"))
                    else:
                        # the boxes of some languages leave no room beside them: the
                        # reason joins the title of the line above, the box gets no taller
                        at, title = rules[-1]
                        rules[-1] = (at, "%s  (%s)" % (
                            title, cut_middle(said, WIDE - 8 - display_width(title))))
                button("flags", y, "all_flags")
        y += 1
        rules.append((y, ""))
        form = date_form()[1]
        wide = len(form) + 4            # the edge, the caret, the sign of the calendar
        words.append((56 - wide, y, " %s    %s " % (form, text.t("attr.clock")), "fg"))
        for key, _option, can in TIMES:
            if key not in facts.times:
                continue
            y += 1
            label, hot, letter = parse_hotkey(text.t("attr.time." + key))
            words.append((3, y, text.t("attr.time." + key), "label"))
            if key == self.row:
                words.append((1, y, "\u25ba", "accent"))
            if not can:
                words += [(at, y, said, "muted")
                          for at, said in zip((57 - wide, 57), time_text(facts.times[key]))]
                continue
            item(("date", key), "field", 56 - wide, y, "", wide)
            items[-1].letter = letter
            item(("clock", key), "field", 56, y, "", 15)
        y += 1
        x = 12
        for name in ("original", "now", "blank"):
            x = button("time." + name, y, "times." + name, x) + 2
        x, extra = 2, []
        if facts.folders or not facts.whole:
            extra += [("deep", "attr.deep")]
            if facts.attributes is None:
                extra += [("x_form", "attr.x_form")]
        if facts.links or self.follow or not facts.whole:
            extra += [("link", "attr.link")]
        if extra:
            y += 1
            for id, name in extra:  # noqa: A001
                x = item(id, "check", x, y, text.t(name)) + 1
        y += 1
        rules.append((y, None))         # its title is what will be changed
        y += 1
        labels = [text.t("attr.set"), i18n.t("dialog.cancel")]
        x = (WIDE - sum(display_width(b.replace("&", "")) + 4 for b in labels) - 2) // 2
        for id, label in zip(("set", "cancel"), labels):  # noqa: A001
            x = item(id, "button", x, y, label) + 2
        return items, rules, words, y + 2

    def locked(self, id):  # noqa: A002
        """Why the cursor cannot stand there, or None."""
        facts = self.facts
        if id in ("owner", "group"):
            return None if (facts.give if id == "owner" else facts.regroup) else "right"
        if id == "own.original":
            return None if facts.give or facts.regroup else "right"
        if id in ("octal", "mode.original") or isinstance(id, tuple) and id[0] == "mode":
            return None if facts.rights is not None else "none"
        if isinstance(id, tuple) and id[0] in ("flag", "attr"):
            return facts.locked.get(id[1])
        if id == "x_form":
            return None if self.deep else "deep"
        return None

    def stops(self, items):
        return [one for one in items if self.locked(one.id) is None]

    def state(self):
        """``(can it be set?, the line above the buttons)``."""
        if self.waits == "account":
            return False, text.t("attr.wait")
        try:
            options = self.options()
        except ValueError as e:
            return False, str(e)
        return bool(options), "; ".join(self.changes(options))

    # ---- the screen ------------------------------------------------------------------------
    def fits(self, scr):
        _i, _r, _w, high = self.layout()
        return scr.cols >= WIDE and scr.rows >= high

    def draw(self, scr):
        pal = self.app.palette
        look = {name: part(pal, "dialog", name) for name in (
            "fg", "bg", "border", "label", "muted", "accent", "titleFg", "titleBg", "selFg", "selBg")}
        items, rules, words, high = self.layout()
        bg, border = look["bg"], look["border"]
        x, y, w, h = self.win.rect(scr, WIDE, high)
        scr.shadow(x, y, w, h)
        scr.box(x, y, w, h, border, bg, "single")
        scr.fill(x + 1, y + 1, w - 2, h - 2, " ", look["fg"], bg)
        scr.text_center(x, y, w, " %s " % text.t("attr.title"), look["titleFg"], look["titleBg"],
                        BOLD, clip=w - 2)
        if not self.fits(scr):
            said = text.t("attr.small", wide=WIDE, high=high)
            for n in range(0, max(0, h - 2)):
                line = said[n * max(1, w - 4):(n + 1) * max(1, w - 4)]
                scr.text(x + 2, y + 1 + n, line, look["fg"], bg, clip=w - 4)
            return
        can, does = self.state()
        said = self.said or does
        for at, title in rules:
            scr.text(x, y + at, "\u251c" + "\u2500" * (w - 2) + "\u2524", border, bg)
            line = cut_middle(said, w - 8) if title is None else title
            if line:
                scr.text_center(x, y + at, w, " %s " % line,
                                "danger" if title is None and (self.said or not can) else look["fg"],
                                bg, clip=w - 2)
        for at, down, line, role in words:
            line, hot, _letter = parse_hotkey(line) if role == "label" else (line, -1, None)
            if at is None:
                at = (w - display_width(line)) // 2
            draw_hot(scr, x + at, y + down, line, hot, look[role], bg)
        here = self.current(items)
        for one in items:
            self._draw_item(scr, pal, look, x + one.x, y + one.y, one, one is here, can)

    def _draw_item(self, scr, pal, look, x, y, one, on, can):
        off = self.locked(one.id) is not None
        fg, bg = look["muted"] if off else look["fg"], look["bg"]
        if one.kind == "check":
            value = self.value(one.id)
            mark = "[%s] " % ("?" if value is None else "x" if value else " ")
            colours = (look["selFg"], look["selBg"]) if on else (fg, bg)
            scr.text(x, y, mark, colours[0], colours[1])
            draw_hot(scr, x + 4, y, one.label, -1 if off else one.hot, *colours)
        elif one.kind == "button":
            grey = one.id == "set" and not can
            fg = look["muted"] if grey else fg
            if on:
                fg, bg = look["selFg"], look["selBg"]
            ends = "{}" if one.id == "set" else "[]"
            scr.text(x, y, "%s %s %s" % (ends[0], one.label, ends[1]), fg, bg)
            draw_hot(scr, x + 2, y, one.label, -1 if off else one.hot, fg, bg)
        elif one.kind == "combo":
            colours = (look["selFg"], look["selBg"]) if on else (fg, bg)
            said = cut_middle(self.account(one.id, getattr(self, one.id)), one.w - 3)
            scr.fill(x, y, one.w - 2, 1, " ", *colours)
            scr.text(x + 1, y, said, *colours)
            scr.text(x + one.w - 1, y, "\u2193", fg, bg)
        else:
            field = self.field(one.id)
            field.x, field.y, field.w = x, y, one.w
            if off:
                scr.text(x + 1, y, field.value, fg, bg, clip=one.w - 2)
            else:
                field.draw(scr, pal, self.app, on)

    def field(self, id):  # noqa: A002
        return self.info if id == "info" else self.octal if id == "octal" else self.fields[id]

    def value(self, id):  # noqa: A002
        if id == "link":
            return not self.follow
        return getattr(self, id) if isinstance(id, str) else self.now.get(id)

    # ---- the cursor ------------------------------------------------------------------------
    def current(self, items):
        stops = self.stops(items)
        return next((one for one in stops if one.id == self.at), None) or next(
            one for one in stops if one.id != "info" and one.kind != "button")

    def go(self, one):
        if self.at != one.id and isinstance(self.at, tuple) and self.at[0] == "date":
            self.fields[self.at].commit()       # left: written as the panels write it
        self.at = one.id
        if isinstance(one.id, tuple) and one.id[0] in ("date", "clock"):
            self.row = one.id[1]

    def _step(self, items, by):
        stops = self.stops(items)
        self.go(stops[(stops.index(self.current(items)) + by) % len(stops)])

    def _up(self, items, sign):
        """The nearest one in the next row that has any."""
        here, stops = self.current(items), self.stops(items)
        rows = [one for one in stops if (one.y - here.y) * sign > 0]
        if rows:
            near = min(abs(one.y - here.y) for one in rows)
            self.go(min((one for one in rows if abs(one.y - here.y) == near),
                        key=lambda one: max(one.x - here.x, here.x - one.x - one.w + 1, 0)))

    # ---- the keys --------------------------------------------------------------------------
    def run(self):
        """See the class text."""
        self.said = None
        return self.app.modal(self.handle, self.draw)

    def press(self, one):
        """Space or a click on something, or its letter."""
        go_on, id = self.app._CONTINUE, one.id  # noqa: A001
        self.said = None
        if one.kind == "check":
            if isinstance(id, tuple):
                self._toggle(id)
                if id[0] == "mode":
                    self._number()
            elif id == "link":
                self.follow = not self.follow
                return "link"
            else:
                setattr(self, id, not getattr(self, id))
                if id == "deep":
                    self._untouched()
                elif id == "directory":
                    return id
            return go_on
        if one.kind == "combo":
            return id
        if one.kind != "button":
            return go_on
        if id == "cancel":
            return None
        if id == "set":
            return self.set()
        if id in ("flags", "attributes", "name"):
            return id
        if id == "own.original":
            self.touched -= {"owner", "group"}
            self._untouched()
        elif id in ("mode.original", "attr.original"):
            kind = id.partition(".")[0]
            self.touched = {i for i in self.touched if i[0] != kind}
            self._untouched()
        elif id == "time.original":
            self._time(self.row, time_text(self.was(self.row)))
        elif id == "time.now":
            self._time(self.row, (text.t("attr.now"), ""))
        elif id == "time.blank":
            self._time(self.row, ("", ""))
        self._timed()
        return go_on

    def _timed(self):
        """Which times are not as they were read?"""
        for key, _option, _can in TIMES:
            if self._said(key) == time_text(self.was(key)):
                self.touched.discard(key)
            else:
                self.touched.add(key)

    def set(self):
        can, said = self.state()
        if can:
            return "set"
        self.said = said or text.t("attr.nothing")
        return self.app._CONTINUE

    def choose(self, who, value):
        """Another owner or group."""
        setattr(self, who, value)
        self.touched.add(who)

    def turn_bits(self, kind, wanted):
        """What a ``BitsBox`` says: ``{bit: True, False or None}``."""
        for bit, value in wanted.items():
            self._turn((kind, bit), value)
            if value is self.was((kind, bit)):
                self.touched.discard((kind, bit))

    def _edit(self, one, change):
        """``change(field)``, for the field ``one``; the line about files takes
        no text."""
        field = self.field(one.id)
        change(field)
        self.said = None
        if one.id == "octal":
            self._typed()
        elif isinstance(one.id, tuple):
            self._timed()

    def handle(self, ev):
        app, go_on = self.app, self.app._CONTINUE
        items = self.layout()[0]
        if ev in ("ESCAPE", "CTRL_C", "CTRL_Q", "F10"):
            return None
        if not self.fits(app.screen):
            return go_on
        here = self.current(items)
        if isinstance(ev, tuple):
            if ev[0] == "PASTE":
                if here.kind == "field":
                    self._edit(here, lambda field: field.on_paste(str(ev[1]), app))
                return go_on
            return self._mouse(ev, items)
        if ev == "ENTER":
            return self.press(here) if here.kind == "button" else self.set()
        if ev == "TAB":
            self._step(items, 1)
        elif ev in ("BACKTAB", "SHIFT_TAB"):
            self._step(items, -1)
        elif ev == "UP" or ev == "DOWN" and here.kind != "combo":
            self._up(items, -1 if ev == "UP" else 1)
        elif len(ev) == 5 and ev.startswith("ALT_"):
            one = next((one for one in self.stops(items) if one.letter == ev[4].lower()), None)
            if one is not None:
                self.go(one)
                if one.kind in ("check", "button"):
                    return self.press(one)
        elif here.kind == "info":
            if ev in ("LEFT", "RIGHT", "HOME", "END", "CTRL_LEFT", "CTRL_RIGHT"):
                self.info.on_key(ev, app)
        elif here.kind == "field":
            self._edit(here, lambda field: field.on_key(ev, app))
        elif ev in ("LEFT", "RIGHT"):
            self._step(items, -1 if ev == "LEFT" else 1)
        elif here.kind == "combo":
            if ev in ("DOWN", " ", "ALT_DOWN", "CTRL_DOWN"):
                return here.id
            if len(ev) == 1 and ev.isprintable():
                self.first = ev         # the search begins with it
                return here.id
        elif ev == " ":
            return self.press(here)
        return go_on

    first = ""

    def _mouse(self, ev, items):
        app, go_on = self.app, self.app._CONTINUE
        x, y, w, h = self.win.rect(app.screen, WIDE, self.layout()[3])
        if self.win.handle(ev, (x, y, w, h)) or len(ev) < 3 or ev[0] != "MOUSE_DOWN" \
                or len(ev) > 3 and ev[3] not in (0, None):
            return go_on
        for one in self.stops(items):
            if y + one.y == ev[2] and x + one.x <= ev[1] < x + one.x + one.w:
                self.go(one)
                if one.kind in ("info", "field"):
                    field = self.field(one.id)
                    field.x, field.y, field.w = x + one.x, y + one.y, one.w
                    # on the sign of the calendar it picks a day
                    self._edit(one, lambda field: field.on_click(app, ev[1] - field.x, 0))
                    return go_on
                return self.press(one)
        return go_on


class BitsBox:
    """The list of all flags the file system knows, or of all attributes of
    Windows, over ``box``. ``run()``: ``{bit: True, False or None}``, or None
    when it was left."""

    BUTTONS = ("set", "cancel", "reset")

    def __init__(self, box, kind, rows):
        """``kind``: "flag" or "attr"; ``rows``: ``(bit, letter)``."""
        self.box, self.app, self.kind = box, box.app, kind
        self.rows = [row for row in rows if (kind, row[0]) in box.now]
        self.now = {bit: box.now[kind, bit] for bit, _letter in self.rows}
        self.sel = self.top = 0
        self.button = -1                # the one under the cursor, -1: the list

    def geometry(self, scr):
        said = [self.box.bit_name(self.kind, bit) + self._why(bit) for bit, _l in self.rows]
        w = min(max([display_width(line) for line in said] + [40]) + 14, max(20, scr.cols - 2))
        shown = max(1, min(len(self.rows), scr.rows - 6 - (not self.box.facts.sure)))
        h = shown + 5 + (not self.box.facts.sure)
        return max(0, (scr.cols - w) // 2), max(0, (scr.rows - h) // 2), w, h, shown

    def _why(self, bit):
        why = self.box.facts.locked.get(bit)
        return "" if why is None else "  (%s)" % text.t("attr.locked." + why)

    def spots(self, x, y, w, h):
        labels = [text.t("attr.set").replace("&", ""), i18n.t("dialog.cancel"),
                  text.t("attr.reset")]
        at, out = x + (w - sum(display_width(b) + 6 for b in labels) + 2) // 2, []
        for label in labels:
            wide = display_width(label) + 4
            out.append((at, at + wide, "[ %s ]" % label))
            at += wide + 2
        return out

    def draw(self, scr):
        self.box.draw(scr)
        pal = self.app.palette
        look = {name: part(pal, "dialog", name) for name in (
            "fg", "bg", "border", "muted", "titleFg", "titleBg", "selFg", "selBg")}
        x, y, w, h, shown = self.geometry(scr)
        bg = look["bg"]
        scr.shadow(x, y, w, h)
        scr.box(x, y, w, h, look["border"], bg, "single")
        scr.fill(x + 1, y + 1, w - 2, h - 2, " ", look["fg"], bg)
        scr.text_center(x, y, w, " %s " % text.t("attr.list." + self.kind), look["titleFg"],
                        look["titleBg"], BOLD, clip=w - 4)
        scr.text_center(x, y + 1, w, cut_middle(self.box.what, w - 4), look["fg"], bg, clip=w - 4)
        self.top = max(self.sel - shown + 1, min(self.top, self.sel, len(self.rows) - shown), 0)
        for n, (bit, letter) in enumerate(self.rows[self.top:self.top + shown]):
            on = self.top + n == self.sel and self.button < 0
            fg = look["selFg"] if on else look["muted"] if bit in self.box.facts.locked else look["fg"]
            back, value = look["selBg"] if on else bg, self.now[bit]
            scr.fill(x + 1, y + 2 + n, w - 2, 1, " ", fg, back)
            scr.text(x + 2, y + 2 + n, "[%s] %s %s%s" % (
                "?" if value is None else "x" if value else " ",
                "(%s)" % letter if letter else "   ", self.box.bit_name(self.kind, bit),
                self._why(bit)),
                fg, back, clip=w - 4, ellipsis=True)
        for more, row, mark in ((self.top > 0, 0, "\u25b2"),
                                (self.top + shown < len(self.rows), shown - 1, "\u25bc")):
            if more:
                scr.put(x + w - 1, y + 2 + row, mark, look["border"], bg)
        if not self.box.facts.sure:
            scr.text(x + 2, y + 2 + shown, text.t("attr.flags.guess"), look["muted"], bg,
                     clip=w - 4, ellipsis=True)
        for n, (x0, _x1, label) in enumerate(self.spots(x, y, w, h)):
            on = n == self.button
            scr.text(x0, y + h - 2, label, look["selFg"] if on else look["fg"],
                     look["selBg"] if on else bg)

    def press(self, button):
        if button == 0:
            return dict(self.now)
        if button == 1:
            return None
        self.now = {bit: self.box.was((self.kind, bit)) for bit in self.now}
        return self.app._CONTINUE

    def toggle(self):
        bit = self.rows[self.sel][0]
        if bit not in self.box.facts.locked:
            steps = {None: True, True: False, False: None} \
                if self.box.was((self.kind, bit)) is None else {True: False, False: True}
            self.now[bit] = steps[self.now[bit]]

    def run(self):
        return self.app.modal(self.handle, self.draw)

    def handle(self, ev):
        go_on = self.app._CONTINUE
        x, y, w, h, shown = self.geometry(self.app.screen)
        if isinstance(ev, tuple):
            if ev[0] in ("MOUSE_WHEEL_UP", "MOUSE_WHEEL_DOWN"):
                self._move(-1 if ev[0] == "MOUSE_WHEEL_UP" else 1)
            elif ev[0] == "MOUSE_DOWN":
                for n, (x0, x1, _label) in enumerate(self.spots(x, y, w, h)):
                    if ev[2] == y + h - 2 and x0 <= ev[1] < x1:
                        return self.press(n)
                row = self.top + ev[2] - y - 2
                if x < ev[1] < x + w - 1 and 0 <= ev[2] - y - 2 < shown:
                    self.sel, self.button = row, -1
                    self.toggle()
            return go_on
        if ev in ("ESCAPE", "CTRL_C", "CTRL_Q", "F10"):
            return None
        if ev == "ENTER":
            return self.press(max(0, self.button))
        if ev in ("TAB", "RIGHT", "BACKTAB", "SHIFT_TAB", "LEFT"):
            by = 1 if ev in ("TAB", "RIGHT") else -1
            self.button = (self.button + 1 + by) % (len(self.BUTTONS) + 1) - 1
        elif ev in ("UP", "DOWN", "PGUP", "PGDN", "HOME", "END"):
            self.button = -1
            self._move({"UP": -1, "DOWN": 1, "PGUP": -shown, "PGDN": shown,
                        "HOME": -len(self.rows), "END": len(self.rows)}[ev])
        elif ev == " ":
            if self.button >= 0:
                return self.press(self.button)
            self.toggle()
        else:                           # the letter of a flag
            found = [n for n, (_bit, letter) in enumerate(self.rows) if letter == ev]
            if found:
                self.sel, self.button = found[0], -1
                self.toggle()
        return go_on

    def _move(self, by):
        self.sel = max(0, min(self.sel + by, len(self.rows) - 1))


def _ones(bits):
    return [1 << n for n in range(32) if bits >> n & 1]
