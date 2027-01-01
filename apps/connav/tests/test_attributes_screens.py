"""Ctrl+A: the dialog for the attributes (``ui.attrs_box``) and its command
(``features.attributes``). The dialog is tried with facts of both systems on
both, since it only shows them; what is read and what the job does, on the
system the tests run on."""
import datetime
import os
import stat
import threading
import time
from unittest import mock

from connav_support import WINDOWS
from screen_support import ScreenCase, core, unittest

from apps.connav import text
from apps.connav.core import attrs, jobs, places
from apps.connav.features import attributes
from apps.connav.ui import attrs_box
from apps.connav.ui.attrs_box import AttrsBox, BitsBox, Facts, ls_form, time_ns, time_text
from console_ui import i18n

YES = ("LEFT", "ENTER")
MS = 1700000000123


def rights(mode, unknown=0):
    return {1 << n: None if unknown >> n & 1 else bool(mode >> n & 1) for n in range(12)}


def linux(mode=0o644, unknown=0, **more):
    known = dict(
        info="Text", owner=1000, group=1000, give=True, regroup=True, rights=rights(mode, unknown),
        names={("user", 1000): "somebody", ("group", 1000): "somebody", ("user", 0): "root"},
        flags={bit: False for bit, _l, _n in attrs.inode_table()},
        times=dict.fromkeys(("accessed", "modified", "changed"), MS))
    known.update(more)
    return Facts(**known)


def windows(**more):
    known = dict(info="Text", owner="S-1-5-21-1-2-3-1001",
                 attributes={bit: bit == 0x20 for bit in attributes._CHANGED + (0x800, 0x400)},
                 locked={0x800: "packed", 0x400: "what"},
                 times=dict.fromkeys(("accessed", "modified", "made", "changed"), MS))
    known.update(more)
    return Facts(**known)


class BoxCase(ScreenCase):
    def box(self, facts, what="one.txt", **screen):
        self.s = self.screen(**screen)
        return AttrsBox(self.s.app, what, facts)

    def tell(self, box, *ids):
        """Go to each of ``ids`` and press Space there."""
        for one_id in ids:
            item = next(one for one in box.layout()[0] if one.id == one_id)
            self.assertIsNone(box.locked(one_id), one_id)
            box.go(item)
            got = box.handle(" ") if item.kind != "button" else box.handle("ENTER")
        return got

    def fill(self, box, one_id, said):
        """Replace what stands in a field, key by key."""
        box.go(next(one for one in box.layout()[0] if one.id == one_id))
        for key in ["END"] + ["BACKSPACE"] * 20 + list(said):
            box.handle(key)

    def shown(self, box, *keys):
        """What is on the screen after ``keys``."""
        del self.s.shots[:]
        self.s.play(lambda s: s.app.when_free(box.run), *keys + (self.s.shot, "ESCAPE"))
        self.assertIsNone(self.s.app.overlay)
        return self.s.shots[-1]


class Views(BoxCase):
    """The number, the boxes and the letters are one value."""

    def test_all_modes(self):
        box = self.box(linux())
        for mode in range(0o10000):
            box.octal.value = "%04o" % mode
            box._typed()
            self.assertEqual(box.mode(), mode)
            self.assertEqual({bit: box.now["mode", bit] for bit in rights(0)}, rights(mode))
            self.assertEqual(box.letters(), ls_form(mode))
            box._number()
            self.assertEqual(box.octal.value, "%04o" % mode)

    def test_the_letters_are_those_of_the_system(self):
        for mode in range(0o10000):
            self.assertEqual("-" + ls_form(mode, ""), stat.filemode(stat.S_IFREG | mode))

    def test_every_change_shows_at_once(self):
        box = self.box(linux(0o644))
        self.tell(box, ("mode", 0o100))
        self.assertEqual((box.octal.value, box.letters()), ("0744", "-rwxr--r--"))
        self.fill(box, "octal", "4711")
        self.assertEqual(box.letters(), "-rws--x--x")
        self.assertIs(box.value(("mode", 0o4000)), True)
        self.fill(box, "octal", "640")
        self.assertEqual(box.letters(), "-rw-r-----")
        shot = self.shown(box)
        self.assertTrue(shot.find("-rw-r-----"))
        self.assertTrue(shot.find("0644"))              # what it is on the disk
        self.assertTrue(shot.find(text.t("attr.does.mode", mode="0640", form="rw-r-----")))

    def test_a_number_that_is_none(self):
        box = self.box(linux())
        for said in ("9", "64", "7777777", "", "0o7", "+44", "889"):
            with self.subTest(said):
                self.fill(box, "octal", said)
                self.assertRaises(ValueError, box.options)
                self.assertEqual(box.state(), (False, text.t("attr.bad_mode")))
                self.assertIs(box.handle("ENTER"), self.s.app._CONTINUE)
        found = self.shown(box).find(text.t("attr.bad_mode"))
        self.assertTrue(found)
        for said, mode in (("600", 0o600), ("0600", 0o600), ("2750", 0o2750)):
            self.fill(box, "octal", said)
            self.assertEqual(box.mode(), mode)
            self.assertEqual(box.handle("ENTER"), "set")

    def test_the_error_is_red(self):
        box = self.box(linux())
        with mock.patch.object(box, "options", side_effect=ValueError("wrong here")):
            drawn = []
            self.s.play()
            scr, real = self.s.app.screen, type(self.s.app.screen).text_center

            def text_center(screen, x, y, w, said, fg, *args, **kw):
                drawn.append((said.strip(), fg))
                return real(screen, x, y, w, said, fg, *args, **kw)
            with mock.patch.object(type(scr), "text_center", text_center):
                box.draw(scr)
        self.assertIn(("wrong here", "danger"), drawn)

    def test_a_link_has_none(self):
        box = self.box(linux(rights=None, letter="l", links=1))
        self.assertEqual(box.options(), {})
        self.assertEqual(box.letters(), "")
        self.assertIsNotNone(box.locked("octal"))
        shot = self.shown(box, "ALT_g", "ALT_c")
        self.assertTrue(shot.find("----"))


class Changes(BoxCase):
    """What was touched is what is changed."""

    def test_nothing(self):
        for facts in (linux(), windows(), linux(0, 0o777, owner=None, group=None, count=2)):
            box = self.box(facts)
            self.assertEqual(box.options(), {})
            self.assertEqual(box.state(), (False, ""))
            self.assertIs(box.handle("ENTER"), self.s.app._CONTINUE)
            self.assertEqual(box.said, text.t("attr.nothing"))

    def test_there_and_back_is_nothing(self):
        box = self.box(linux())
        self.tell(box, ("mode", 0o100), ("mode", 0o100), ("flag", 0x10), ("flag", 0x10))
        box.choose("owner", 5)
        box.choose("owner", 1000)
        self.fill(box, "octal", "0600")
        self.fill(box, "octal", "0644")
        self.assertEqual(box.options(), {})

    def test_only_the_bits_that_were_touched(self):
        box = self.box(linux(0o644))
        self.tell(box, ("mode", 0o100), ("mode", 0o040))
        self.assertEqual(box.options(), {"mode_set": 0o100, "mode_clear": 0o040})
        self.assertEqual(box.changes(box.options()),
                         [text.t("attr.does.mode", mode="0704", form="rwx---r--")])

    def test_entries_that_differ(self):
        """0644, 0755 and 0600: five bits differ, and only the one the user
        sets is changed."""
        box = self.box(linux(0o600, 0o155, count=3, owner=None, names={}), "3")
        self.assertEqual(box.octal.value, "")
        self.assertEqual(box.letters(), "-rw??-??-?")
        self.assertEqual(box.options(), {})
        self.tell(box, ("mode", 0o040))
        self.assertEqual(box.options(), {"mode_set": 0o040})
        self.assertEqual(box.changes(box.options()), [text.t("attr.does.rights", rights="g+r")])
        self.tell(box, ("mode", 0o040))
        self.assertEqual(box.options(), {"mode_clear": 0o040})
        self.tell(box, ("mode", 0o040))         # and back to "as it is"
        self.assertEqual(box.options(), {})
        shot = self.shown(box)
        self.assertEqual(shot.text().count("[?]"), 5)
        self.assertTrue(shot.find(text.t("attr.differ")))
        # a number says all twelve
        self.fill(box, "octal", "640")
        self.assertEqual(box.options(), {"mode_set": 0o040, "mode_clear": 0o115})
        self.assertEqual(box.changes(box.options()),
                         [text.t("attr.does.mode", mode="0640", form="rw-r-----")])

    def test_masks_over_every_pair_of_modes(self):
        """What the masks do to each entry is what the boxes say."""
        box = self.box(linux())
        for one, two in ((0o644, 0o755), (0o7777, 0), (0o4711, 0o600), (0o1777, 0o2750)):
            for press in range(12):
                for times in (1, 2):
                    box.touched.clear()
                    box.load(linux(one, one ^ two, count=2))
                    bit = 1 << press
                    self.tell(box, *[("mode", bit)] * times)
                    got = box.options()
                    for mode in (one, two):
                        new = mode & ~got.get("mode_clear", 0) | got.get("mode_set", 0)
                        wanted = box.now["mode", bit]
                        self.assertEqual(new & ~bit, mode & ~bit)
                        self.assertEqual(bool(new & bit),
                                         bool(mode & bit) if wanted is None else wanted)

    def test_what_is_in_folders_is_not_known(self):
        """With "in folders too" every box is as it is until it is set, also
        one the folder itself has."""
        box = self.box(linux(0o755, folders=1, letter="d"))
        self.assertIsNotNone(box.locked("x_form"))
        self.tell(box, "deep")
        self.assertEqual({box.now["mode", bit] for bit in rights(0)}, {None})
        self.assertEqual((box.options(), box.octal.value, box.letters()), ({}, "", "d" + "?" * 9))
        self.assertEqual([field.value for field in box.fields.values()], [""] * 8)
        shot = self.shown(box)
        self.assertEqual(shot.text().count("[?]"), 14)
        self.assertTrue(shot.find(text.t("attr.as_it_is")))
        self.tell(box, ("mode", 0o400))
        self.assertEqual(box.options(), {"mode_set": 0o400, "recursive": True})
        box.choose("group", 1000)               # that of the folder: for all of it
        self.assertEqual(box.options()["gid"], 1000)
        self.tell(box, "deep")                  # not deep: the folder has both already
        self.assertEqual(box.options(), {})
        self.assertEqual(box.letters(), "drwxr-xr-x")

    def test_x_only_where_one_is(self):
        box = self.box(linux(0o600, folders=1, letter="d"))
        self.tell(box, "deep", "x_form")
        self.fill(box, "octal", "0755")
        self.assertEqual(box.options(), {
            "mode_x": 0o111, "mode_set": 0o644, "mode_clear": 0o7022, "recursive": True})
        self.assertIn(text.t("attr.does.x"), box.changes(box.options()))
        self.tell(box, "deep")                  # without folders the box counts for nothing
        self.assertEqual(box.options(), {"mode_set": 0o155})

    def test_owner_and_group(self):
        box = self.box(linux())
        box.choose("owner", 0)
        self.assertEqual(box.options(), {"uid": 0})
        self.assertEqual(box.changes(box.options()), [text.t("attr.does.owner", name="root")])
        self.assertTrue(self.shown(box).find(" root "))
        self.tell(box, "numbers")
        self.assertTrue(self.shown(box).find("0 (root)"))
        self.assertTrue(self.shown(box).find("1000 (somebody)"))
        self.tell(box, "own.original")
        self.assertEqual((box.options(), box.owner), ({}, 1000))
        # not root: the owner is only shown
        box = self.box(linux(give=False))
        self.assertIsNotNone(box.locked("owner"))
        self.assertIsNone(box.locked("group"))
        box = self.box(linux(give=False, regroup=False))
        self.assertIsNotNone(box.locked("group"))
        self.assertIsNotNone(box.locked("own.original"))
        self.assertTrue(self.shown(box).find("somebody"))

    def test_the_originals_are_for_their_block(self):
        box = self.box(linux())
        self.tell(box, ("mode", 0o100), ("flag", 0x10))
        box.choose("owner", 0)
        self.tell(box, "mode.original")
        self.assertEqual(box.options(), {"uid": 0, "inode_set": 0x10})
        self.assertEqual(box.octal.value, "0644")

    def test_flags(self):
        box = self.box(linux(locked={0x20: "right", 0x80000: "system"}))
        self.tell(box, ("flag", 0x10))
        self.assertIsNotNone(box.locked(("flag", 0x20)))
        self.assertTrue(self.shown(box).find(text.t("attr.locked.right")))
        self.assertEqual(self.tell(box, "flags"), "flags")
        table = [row[:2] for row in attrs.inode_table()]
        listed = BitsBox(box, "flag", table)
        self.assertEqual(len(listed.rows), len(table))
        for key in ("HOME", " ", "a", "e", "i", "c"):        # "a" and "e" are locked
            listed.handle(key)
        wanted = listed.handle("ENTER")
        self.assertEqual({bit for bit, on in wanted.items() if on}, {0x1, 0x4})
        box.turn_bits("flag", wanted)
        self.assertEqual(box.options(), {"inode_set": 0x5})
        box.deep = True             # the bits nobody turned are still as they are
        box._untouched()
        self.assertEqual(box.options(), {"inode_set": 0x5, "recursive": True})
        box.deep = False
        self.assertIsNone(listed.handle("ESCAPE"))
        listed.press(2)                                     # Reset
        self.assertFalse(any(listed.now.values()))

    def test_the_reason_ends_before_the_button(self):
        """In the dialog, whatever the reason and its length: beside the boxes
        when it fits there whole, else in the title of the line above."""
        for why in ("right", "system"):
            with mock.patch.dict(text.TEXT, {"attr.locked.system": "x" * 80}):
                box = self.box(linux(locked={0x10: why, 0x20: why}))
                items, rules, words, _high = box.layout()
                button = next(one for one in items if one.id == "flags")
                said = [word for word in words if word[1] == button.y and word[0] is not None]
                title = dict(rules)[button.y - 1]
                if why == "right":
                    self.assertEqual([one for _x, _y, one, _role in said],
                                     [text.t("attr.locked.right")])
                    for x, _y, one, _role in said:
                        self.assertLess(x + len(one), button.x, one)
                    self.assertEqual(title, text.t("attr.flags"))
                else:
                    self.assertFalse(said)
                    self.assertIn("x" * 10, title)
                    self.assertLessEqual(len(title), attrs_box.WIDE - 4)

    def test_a_reason_without_room_beside_the_boxes_is_whole(self):
        """Long names of the boxes, as some languages have them: the reason is
        in the title of the line above, not cut, and the box is no taller."""
        plain = self.box(linux(locked={0x10: "right", 0x20: "right"})).layout()[3]
        long = {"attr.immutable": "Un&ver\u00e4nderlich", "attr.append": "Nur &anh\u00e4ngen",
                "attr.all_flags": "Alle &Flags\u2026",
                "attr.locked.right": "keine Berechtigung zum \u00c4ndern"}
        with mock.patch.dict(text.TEXT, long):
            box = self.box(linux(locked={0x10: "right", 0x20: "right"}))
            items, rules, words, high = box.layout()
            button = next(one for one in items if one.id == "flags")
            self.assertFalse([w for w in words if w[1] == button.y and w[0] is not None])
            self.assertIn("(%s)" % long["attr.locked.right"], dict(rules)[button.y - 1])
            self.assertEqual(high, plain)
            self.assertTrue(self.shown(box).find(long["attr.locked.right"]))

    def test_not_all_were_looked_at(self):
        """Nobody claims a number then, and what is in folders can be meant."""
        info = text.t("attr.several.part", count=2500) + " " + text.t("attr.not_all")
        box = self.box(linux(count=2500, whole=False, info=info))
        ids = [one.id for one in box.layout()[0]]
        self.assertIn("deep", ids)
        self.assertIn("link", ids)
        self.assertTrue(self.shown(box).find(info))
        most = text.t("attr.several", count=2000, folders=2000, links=2000)
        most += " " + text.t("attr.not_all")
        self.assertTrue(self.shown(self.box(linux(info=most))).find(most))

    def test_flags_that_are_not_known_are_not_listed(self):
        box = self.box(linux(flags={0x10: False, 0x800000: True}, sure=False))
        listed = BitsBox(box, "flag", [row[:2] for row in attrs.inode_table()])
        self.assertEqual([bit for bit, _letter in listed.rows], [0x10, 0x800000])
        shot = self.shown(listed)
        self.assertTrue(shot.find(text.t("attr.flags.guess")))
        self.assertTrue(shot.find(text.t("attr.flag.%d" % 0x800000)))
        self.assertFalse(shot.find(text.t("attr.flag.%d" % 0x20)))
        box = self.box(linux(flags=None))
        self.assertTrue(self.shown(box).find(text.t("attr.no_flags")))
        self.assertNotIn("flags", [one.id for one in box.layout()[0]])

    def test_all_attributes_of_windows(self):
        box = self.box(windows())
        ids = [one.id for one in box.layout()[0]]
        self.assertNotIn("octal", ids)
        self.assertNotIn("owner", ids)
        self.tell(box, ("attr", 0x2))
        self.assertEqual(self.tell(box, "attributes"), "attributes")
        listed = BitsBox(box, "attr", [(bit, "") for bit in attributes._CHANGED
                                       + tuple(attributes._SAID)])
        self.assertEqual([bit for bit, _l in listed.rows],
                         [0x1, 0x2, 0x4, 0x20, 0x100, 0x1000, 0x2000, 0x800, 0x400])
        shot = self.shown(listed)
        self.assertTrue(shot.find(text.t("attr.locked.packed")))
        for down in range(len(listed.rows)):                # Space on each
            listed.sel = down
            listed.handle(" ")
        box.turn_bits("attr", listed.handle("ENTER"))
        self.assertEqual(box.options(), {"attrs_set": 0x3105, "attrs_clear": 0x20})
        said = "; ".join(box.changes(box.options()))
        self.assertIn(text.t("attr.attr.%d" % 0x2000), said)
        self.assertIn(text.t("attr.attr.%d" % 0x20), said)


class Times(BoxCase):
    def test_a_time_there_and_back(self):
        for ms in (0, MS, -86400000 * 365, 999, 86400000 * 366 * 100):
            self.assertEqual(time_ns(*time_text(ms)), ms * 1000000)
        self.assertEqual(time_text(None), ("", ""))
        self.assertEqual(time_text(10 ** 18), ("", ""))

    def test_an_hour_that_is_left_out(self):
        """02:30 on the day the clock goes from 02:00 to 03:00."""
        turn = datetime.datetime(2026, 3, 29, 1, tzinfo=datetime.timezone.utc)

        def here(at):
            return at.astimezone(datetime.timezone(datetime.timedelta(hours=1 + (at >= turn))))
        with mock.patch.object(attrs_box, "_here", here):
            for clock in ("01:59", "03:00", "03:30"):
                time_ns("2026-03-29", clock)
            for clock in ("02:00", "02:30", "02:59:59.999"):
                self.assertRaises(attrs_box.NoHour, time_ns, "2026-03-29", clock)
            box = self.box(linux())
            self.fill(box, ("date", "modified"), "2026-03-29")
            self.fill(box, ("clock", "modified"), "02:30")
            said = text.t("attr.no_hour", date="2026-03-29", clock="02:30")
            self.assertEqual(box.state(), (False, said))
            self.assertTrue(self.shown(box).find(said))

    def test_the_date_is_that_of_the_panel(self):
        for pattern, form in (("%Y-%m-%d", "YYYY-MM-DD"), ("%d.%m.%Y", "DD.MM.YYYY"),
                              ("%Y. %m. %d.", "YYYY. MM. DD."), ("%d %b %Y", "YYYY-MM-DD"),
                              ("%d %m %Y %a", "YYYY-MM-DD")):
            real = i18n.t
            with mock.patch.object(i18n, "t", lambda key, *a, **k:
                                   pattern if key == "fmt.date" else real(key, *a, **k)):
                self.assertEqual(attrs_box.date_form()[1], form)
                self.assertEqual(time_ns(*time_text(MS)), MS * 1000000)
                shot = self.shown(self.box(linux()))
                self.assertTrue(shot.find(form + "    hh:mm:ss.ms"), shot.text())
                date, clock = time_text(MS)
                self.assertEqual(shot.text().count(date), 3)
                self.assertEqual(shot.text().count(clock), 3)
                rows = shot.text().split("\n")
                top = next(row for row in rows if form in row)
                for row in rows:
                    if clock in row:
                        self.assertEqual((row.index(date), row.index(clock)),
                                         (top.index(form), top.index("hh:mm")))

    def test_what_is_typed(self):
        box = self.box(linux())
        self.fill(box, ("date", "modified"), "2001-02-03")
        self.fill(box, ("clock", "modified"), "04:05:06.789")
        self.assertEqual(time_text(box.options()["mtime_ns"] // 1000000),
                         ("2001-02-03", "04:05:06.789"))
        self.assertEqual(list(box.options()), ["mtime_ns"])
        for clock, full in (("", "00:00:00.000"), ("04:05", "04:05:00.000"), ("23:59:59", "23:59:59.000")):
            self.fill(box, ("clock", "modified"), clock)
            self.assertEqual(time_text(box.options()["mtime_ns"] // 1000000), ("2001-02-03", full))
        for date, clock in (("2001-02-30", ""), ("03-02-2001", ""), ("", "04:05"), ("x", "")):
            self.fill(box, ("date", "modified"), date)
            self.fill(box, ("clock", "modified"), clock)
            can, said = box.state()
            self.assertFalse(can)
            self.assertIn("YYYY-MM-DD", said)
        self.fill(box, ("clock", "modified"), "")            # two empty fields: as it is
        self.fill(box, ("date", "modified"), "")
        self.assertEqual(box.options(), {})

    def test_a_picked_day_with_a_typed_clock(self):
        """F4 and a click on the sign open the calendar; the clock keeps its
        milliseconds, and the word for now is still one."""
        box = self.box(linux())
        self.fill(box, ("date", "modified"), "2001-02-28")
        self.fill(box, ("clock", "modified"), "04:05:06.789")
        box.go(next(one for one in box.layout()[0] if one.id == ("date", "modified")))
        self.shown(box, "F4", self.s.shot, "RIGHT", "ENTER")
        self.assertTrue(self.s.shots[-2].find("February 2001"))
        self.assertEqual(time_text(box.options()["mtime_ns"] // 1000000),
                         ("2001-03-01", "04:05:06.789"))
        field = box.fields["date", "modified"]
        x, y = field.x + field.w - 2, field.y
        self.shown(box, ("MOUSE_DOWN", x, y, 0), ("MOUSE_UP", x, y, 0), self.s.shot,
                   "DOWN", "ENTER")
        self.assertTrue(self.s.shots[-2].find("March 2001"))
        self.assertEqual(time_text(box.options()["mtime_ns"] // 1000000),
                         ("2001-03-08", "04:05:06.789"))
        self.fill(box, ("clock", "modified"), "")
        self.fill(box, ("date", "modified"), text.t("attr.now"))
        self.assertEqual(box.options(), {"mtime_ns": "now"})

    def test_the_buttons_are_for_the_row_with_the_mark(self):
        box = self.box(linux())
        self.assertIn("\u25ba " + text.t("attr.time.modified").replace("&", ""),
                      self.shown(box).text())
        box.go(next(one for one in box.layout()[0] if one.id == ("clock", "accessed")))
        self.assertIn("\u25ba " + text.t("attr.time.accessed").replace("&", ""),
                      self.shown(box).text())
        self.tell(box, "time.now")
        self.assertEqual(box.options(), {"atime_ns": "now"})
        self.assertEqual(box.changes(box.options()), [
            "%s: %s" % (text.t("attr.time.accessed").replace("&", ""), text.t("attr.now"))])
        self.tell(box, "time.blank")
        self.assertEqual(box.options(), {})
        self.assertEqual(box.fields["date", "accessed"].value, "")
        self.tell(box, "time.now", "time.original")
        self.assertEqual(box.options(), {})
        self.assertEqual(box.fields["date", "accessed"].value, time_text(MS)[0])

    def test_the_rows_of_each_system(self):
        for facts, wanted in ((linux(), ["accessed", "modified"]),
                              (windows(), ["accessed", "modified", "made"])):
            box = self.box(facts)
            fields = [one.id[1] for one in box.layout()[0] if one.id[0] == "date"]
            self.assertEqual(fields, wanted)
            shot = self.shown(box)
            self.assertTrue(shot.find(text.t("attr.time.changed")))     # only shown
        self.fill(box, ("date", "made"), "2001-02-03")
        self.assertEqual(list(box.options()), ["ctime_ns"])

    def test_times_that_differ_are_blank(self):
        box = self.box(linux(count=2, times={"accessed": MS, "modified": None, "changed": None}))
        self.assertEqual(box.fields["date", "modified"].value, "")
        self.assertEqual(box.options(), {})
        self.tell(box, "time.now")
        self.assertEqual(box.options(), {"mtime_ns": "now"})


class Keys(BoxCase):
    def every(self):
        return (linux(folders=1, links=1, count=2), windows(folders=1, links=1, count=2),
                linux(), windows(), linux(flags=None))

    def test_the_order_is_the_one_it_reads_in(self):
        for facts in self.every():
            box = self.box(facts)
            items = box.stops(box.layout()[0])
            box.go(items[0])
            seen = []
            for _one in items:
                seen.append(box.current(items))
                box.handle("TAB")
            self.assertEqual([one.id for one in seen], [one.id for one in items])
            self.assertEqual([one.y for one in seen], sorted(one.y for one in seen))
            self.assertEqual(box.at, items[0].id)
            box.handle("BACKTAB")
            self.assertEqual(box.at, "cancel")

    def test_no_letter_twice(self):
        for facts in self.every():
            box = self.box(facts)
            box.deep = True
            letters = [one.letter for one in box.layout()[0] if one.letter and one.id != "cancel"]
            self.assertEqual(sorted(letters), sorted(set(letters)))

    def test_letters(self):
        box = self.box(linux())
        self.assertEqual(box.handle("ALT_v"), "directory")
        box.handle("ALT_u")
        self.assertIs(box.now["mode", 0o4000], True)
        box.handle("ALT_c")
        self.assertEqual(box.at, "octal")
        self.assertEqual(box.handle("ALT_f"), "flags")
        self.assertEqual(box.handle("ALT_s"), "set")
        self.assertIsNone(box.handle("ESCAPE"))

    def test_typing_opens_the_list(self):
        box = self.box(linux())
        box.go(next(one for one in box.layout()[0] if one.id == "group"))
        self.assertEqual(box.handle("w"), "group")
        self.assertEqual(box.first, "w")
        self.assertEqual(box.handle(" "), "group")

    def test_the_mouse(self):
        box = self.box(linux())
        self.s.play()
        box.draw(self.s.app.screen)
        x, y = box.win.rect(self.s.app.screen, attrs_box.WIDE, box.layout()[3])[:2]

        def click(one_id, by=0):
            one = next(one for one in box.layout()[0] if one.id == one_id)
            return box.handle(("MOUSE_DOWN", x + one.x + by, y + one.y, 0))
        click(("mode", 0o100), 4)
        self.assertEqual(box.octal.value, "0744")
        click("octal", 3)
        self.assertEqual(box.at, "octal")
        self.assertEqual(click("flags"), "flags")
        self.assertEqual(click("owner", 9), "owner")
        self.assertEqual(click("set"), "set")
        self.assertIsNone(click("cancel"))

    def test_it_fits(self):
        """Everything is inside the box at 80x24, in the largest form too."""
        for facts in self.every():
            box = self.box(facts)
            items, rules, words, high = box.layout()
            self.assertLessEqual(high, 24)
            taken = set()
            for one in items:
                self.assertGreater(one.x, 0)
                self.assertLess(one.x + one.w, attrs_box.WIDE)
                cells = {(one.y, one.x + n) for n in range(one.w)}
                self.assertFalse(cells & taken, one.id)
                taken |= cells
            for at, y, said, _role in words:
                if at is not None:
                    self.assertFalse({(y, at + n) for n in range(len(said.replace("&", "")))}
                                     & taken, said)
            self.assertTrue(self.shown(box).find(text.t("attr.set").replace("&", "")))

    def test_a_small_terminal(self):
        """A sentence, nothing cut off, and only the way out."""
        for size in ((70, 24), (80, 20), (20, 6)):
            with self.subTest(size=size):
                box = self.box(linux(), size=size)
                shot = self.shown(box, "ALT_u", "ENTER")
                self.assertEqual(box.options(), {})
                self.assertFalse(shot.find(text.t("attr.ownership")))
                self.assertIn(str(attrs_box.WIDE) if size[1] > 6 else "", shot.text())


class Command(ScreenCase):
    """The whole way, on the system the tests run on."""

    def sent(self, s):
        got = []
        real = s.app.board.submit

        def submit(kind, sources, destination=None, **kw):
            got.append((kind, list(sources), kw))
            return real(kind, sources, destination, **kw)
        s.app.board.submit = submit
        return got

    def options(self, sent):
        return {k: v for k, v in sent[2].items() if k not in ("away", "what", "folders")}

    def test_nothing_touched_is_no_job(self):
        s = self.screen()
        sent = self.sent(s)
        s.play(s.to("one.txt"), "CTRL_A", "ENTER", s.shot, "ESCAPE")
        self.assertEqual(sent, [])
        self.assertTrue(s.shots[0].find(text.t("attr.nothing")))
        self.assertTrue(s.shots[0].find("one.txt"))
        self.assertIsNone(s.app.overlay)

    def test_the_time(self):
        s = self.screen()
        sent = self.sent(s)
        s.play(s.to("one.txt"), "CTRL_A", "ALT_t", "END", *["BACKSPACE"] * 10 + list("2001-02-03")
               + ["TAB", "END"] + ["BACKSPACE"] * 12 + list("04:05:06") + ["ENTER"])
        self.assertEqual(list(self.options(sent[0])), ["mtime_ns"])
        self.assertEqual(time.localtime(os.path.getmtime(self.path("a", "one.txt")))[:6],
                         (2001, 2, 3, 4, 5, 6))

    def test_several_are_asked_about(self):
        s = self.screen()
        sent = self.sent(s)
        when = os.path.getmtime(self.path("a", "one.txt"))
        s.play(s.to("one.txt"), "INSERT", "INSERT", "CTRL_A", "ALT_n", "ALT_s", s.shot, "ENTER",
               s.shot, "ESCAPE")
        self.assertEqual(sent, [])                      # No is the default
        self.assertEqual(os.path.getmtime(self.path("a", "one.txt")), when)
        self.assertTrue(s.shots[0].find(text.t("attr.now")))
        self.assertTrue(s.shots[1].find(text.t("attr.ownership")))      # back, with what was set
        self.assertTrue(s.shots[1].find(text.t("attr.now")))
        s.play("CTRL_A", "ALT_n", "ALT_s", *YES)
        self.assertEqual(self.options(sent[0]), {"mtime_ns": "now"})
        self.assertGreater(os.path.getmtime(self.path("a", "one.txt")), when)

    def test_a_folder_with_what_is_in_it(self):
        self.file(os.path.join("a", "sub", "x.txt"), 1)
        s = self.screen()
        sent = self.sent(s)
        s.play(s.to("sub"), "CTRL_A", "ALT_h", "ALT_n", s.shot, "ALT_s", *YES)
        self.assertEqual(self.options(sent[0]), {"mtime_ns": "now", "recursive": True})
        self.assertGreater(os.path.getmtime(self.path("a", "sub", "x.txt")), time.time() - 3600)
        self.assertTrue(s.shots[0].find("[?]"))

    @unittest.skipUnless(WINDOWS, "attributes of Windows")
    def test_windows(self):
        s = self.screen()
        sent = self.sent(s)
        at = self.path("a", "one.txt")
        s.play(s.to("one.txt"), "CTRL_A", "ALT_r", s.shot, "ENTER")
        self.assertEqual(self.options(sent[0]), {"attrs_set": 1})
        self.assertFalse(os.stat(at).st_mode & stat.S_IWRITE)
        self.assertTrue(s.shots[0].find("S-1-"))        # the number, no name was asked for
        s.play(s.to("one.txt"), "CTRL_A", "ALT_r", "ENTER")
        self.assertTrue(os.stat(at).st_mode & stat.S_IWRITE)
        # the ones that have no box of their own
        s.play(s.to("one.txt"), "CTRL_A", "ALT_l", *["DOWN"] * 6 + [" ", s.shot, "ENTER", "ALT_s"])
        self.assertEqual(os.stat(at).st_file_attributes & 0x2000, 0x2000)
        self.assertTrue(s.shots[-1].find(text.t("attr.attr.%d" % 0x4000)))
        # several that differ: only what is set is changed
        os.chmod(self.path("a", "two.txt"), stat.S_IREAD)
        del sent[:]
        s.play(s.to("one.txt"), "INSERT", "INSERT", "INSERT", "CTRL_A", s.shot, "ALT_d", "ALT_s",
               *YES)
        self.assertEqual(self.options(sent[0]), {"attrs_set": 2})
        self.assertTrue(s.shots[-1].find("[?]"))
        self.assertTrue(os.stat(self.path("a", "two.txt")).st_file_attributes & 1)
        os.chmod(self.path("a", "two.txt"), stat.S_IWRITE)

    @unittest.skipUnless(WINDOWS, "attributes of Windows")
    def test_every_attribute_that_is_offered_can_be_set(self):
        """Those the engine leaves out are locked, with a word why."""
        self.assertFalse(set(attributes._CHANGED) & set(attributes._SAID))
        at = self.path("a", "one.txt")
        for bit in attributes._CHANGED:
            for option, wanted in (("attrs_set", bit), ("attrs_clear", 0)):
                job = self.engine.submit("attrs", [self.loc("a", "one.txt")], None, {option: bit})
                self.ended(job)
                self.assertEqual(os.stat(at).st_file_attributes & bit, wanted, hex(bit))
        for why in attributes._SAID.values():
            self.assertNotEqual(text.t("attr.locked." + why), "attr.locked." + why)

    def ended(self, job):
        board = jobs.Jobs(self.engine)
        end = time.monotonic() + 30
        while board.get(job).state != "done" and time.monotonic() < end:
            time.sleep(0.01)
        self.assertEqual(board.get(job).state, "done")

    @unittest.skipUnless(WINDOWS, "names of Windows")
    def test_the_name_of_an_owner_is_asked_for(self):
        s = self.screen()
        asked = []

        def name(kind, id, ask=False):  # noqa: A002
            asked.append(ask)
            if not ask:
                raise core.EngineError("needs-network", 0, None, None, None)
            return "who"
        with mock.patch.object(attrs, "account_name", name):
            s.play(s.to("one.txt"), "CTRL_A", s.shot, "ALT_w", s.shot, "ENTER", s.shot, "ESCAPE")
            self.assertEqual(asked, [False, False])     # and a No asks nobody
            self.assertTrue(s.shots[2].find(text.t("attr.name").replace("&", "")))
            s.play(s.to("one.txt"), "CTRL_A", "ALT_w", *YES + (s.shot, "ESCAPE"))
        self.assertEqual(asked[-1], True)
        self.assertTrue(s.shots[-1].find("who"))
        self.assertFalse(s.shots[-1].find(text.t("attr.name").replace("&", "")))

    @unittest.skipIf(WINDOWS, "permission bits")
    def test_rights(self):
        for name, mode in (("one.txt", 0o644), ("two.txt", 0o755), ("three.py", 0o600)):
            os.chmod(self.path("a", name), mode)
        s = self.screen()
        sent = self.sent(s)
        s.play(s.to("one.txt"), "CTRL_A", "ALT_c", "END", *["BACKSPACE"] * 4 + list("640")
               + [s.shot, "ENTER"])
        self.assertEqual(os.stat(self.path("a", "one.txt")).st_mode & 0o7777, 0o640)
        self.assertTrue(s.shots[0].find("-rw-r-----"))
        # three that differ, and one bit for all
        s.play(s.to("one.txt"), "INSERT", "INSERT", "INSERT", "CTRL_A", "ALT_x", s.shot, "ALT_s",
               *YES)
        self.assertEqual(self.options(sent[-1]), {"mode_set": 0o100})
        self.assertTrue(s.shots[-1].find("[?]"))
        self.assertEqual([os.stat(self.path("a", n)).st_mode & 0o7777
                          for n in ("one.txt", "two.txt", "three.py")], [0o740, 0o755, 0o700])

    @unittest.skipIf(WINDOWS, "permission bits")
    def test_x_in_folders(self):
        self.file(os.path.join("a", "sub", "x.txt"), 1)
        self.file(os.path.join("a", "sub", "run"), 1)
        os.chmod(self.path("a", "sub", "x.txt"), 0o600)
        os.chmod(self.path("a", "sub", "run"), 0o700)
        s = self.screen()
        s.play(s.to("sub"), "CTRL_A", "ALT_h", "ALT_y", "ALT_c", *list("0755") + ["ENTER", *YES])
        self.assertEqual([os.stat(self.path("a", "sub", n)).st_mode & 0o7777
                          for n in ("x.txt", "run", "deep")], [0o644, 0o755, 0o755])


class Accounts(ScreenCase):
    """Owner and group, with accounts of the test. The files of the machine are
    all that is read; the system is asked only with the box for it."""

    USERS = [(1000, "anna"), (1001, "bert"), (1002, "berta"), (0, "root")]

    def dialog(self, s, whole=True, **facts):
        """The command as it is when the facts are there. ``self.asked``: what
        the system was asked."""
        self.asked, self.answered, self.box = [], [], []
        self.looked, self.files = [], {}
        self.gate = threading.Event()
        self.gate.set()
        self.addCleanup(self.gate.set)

        def answer(kind, said, ask=False, timeout=None):
            if not ask:                 # the files alone, when the list is not all of them
                self.looked.append((kind, said))
                got = self.files.get(said, "needs-network")
                if isinstance(got, str):
                    raise core.EngineError(got, 0, None, None, None)
                return got
            self.assertTrue(timeout)
            self.asked.append((kind, said))
            self.gate.wait(30)
            self.answered.append(said)
            return {"hidden": 4242, 4242: "hidden", 9999: "far"}.get(said)
        for name in ("accounts", "account_id", "account_name"):
            patch = mock.patch.object(attrs, name, answer)
            patch.start()
            self.addCleanup(patch.stop)
        groups = [(5, "tty"), (7, "wheel")]
        known = dict(owner=1000, group=5, names=dict(
            [(("user", n), name) for n, name in self.USERS]
            + [(("group", n), name) for n, name in groups]),
            accounts={"user": (self.USERS, whole), "group": (groups, whole)})
        known.update(facts)
        dialog = attributes._Dialog(s.app, s.left, ["one.txt"], [self.loc("a", "one.txt")])
        dialog.box = AttrsBox(s.app, "one.txt", linux(**known))
        dialog.start = lambda: self.box.append(dialog.box.options()) or True
        return dialog

    def go(self, dialog):
        return lambda s: s.app.when_free(dialog.show)

    def said(self, s):
        return " ".join(t[0] if isinstance(t, tuple) else t["text"] if isinstance(t, dict) else t.text
                        for t in s.app._toasts)

    def directory(self, dialog):
        """A step that presses the box, wherever the cursor is."""
        def step(_screen):
            box = dialog.box
            box.go(next(one for one in box.layout()[0] if one.id == "directory"))
        return step, " "

    def test_a_name_from_the_list(self):
        s = self.screen()
        dialog = self.dialog(s)
        s.play(self.go(dialog), "ALT_e", "DOWN", s.shot, *list("bert") + [s.shot, "DOWN", "ENTER",
                                                                       s.shot, "ENTER"])
        self.assertEqual(self.box, [{"uid": 1002}])
        self.assertTrue(s.shots[0].find("root") and s.shots[0].find("(1002)"))
        self.assertTrue(s.shots[0].find(text.t("attr.list.hint")))
        self.assertFalse(s.shots[1].find("(1000)"))
        self.assertTrue(s.shots[2].find("berta"))
        self.assertEqual(self.asked, [])

    def test_a_long_name_keeps_its_beginning(self):
        """The user looks for that."""
        s = self.screen()
        dialog = self.dialog(s, accounts={
            "user": ([(0, "root"), (1005, "verylong-%s-end" % ("o" * 200))], True), "group": ([], True)})
        s.play(self.go(dialog), "ALT_e", "DOWN", s.shot, "ESCAPE", "ESCAPE")
        self.assertTrue(s.shots[0].find("verylong-ooo"), s.shots[0].text())

    def test_a_number_finds_too(self):
        s = self.screen()
        dialog = self.dialog(s)
        s.play(self.go(dialog), "ALT_e", *list("1001") + ["ENTER", "ENTER"])
        self.assertEqual(self.box, [{"uid": 1001}])
        dialog.box.numbers = True
        s.play(self.go(dialog), "ALT_e", "DOWN", s.shot, "ESCAPE", "ESCAPE")
        self.assertRegex(s.shots[-1].text(), r"1002 +berta")

    def test_nobody_is_asked_by_itself(self):
        """A number the files do not have is a number; a name they do not have
        is a message that says how to ask."""
        s = self.screen()
        dialog = self.dialog(s, False, owner=4242)
        s.play(self.go(dialog), s.shot, "ALT_d", "ALT_e", "DOWN", s.shot, *list("hidden")
               + ["ENTER", "ALT_p", *list("9999"), "ENTER", s.shot, "ALT_e", *list("root"), "F4", "ENTER"])
        self.assertTrue(s.shots[0].find(" 4242 "))
        self.assertTrue(s.shots[0].find("[ ] " + text.t("attr.directory").replace("&", "")))
        self.assertTrue(s.shots[1].find(text.t("attr.list.part")[:40]))
        self.assertTrue(s.shots[2].find(" 9999 "))
        self.assertIn(text.t("attr.not_here.user", name="hidden"), self.said(s))
        self.assertEqual(self.box, [{"uid": 0, "gid": 9999}])
        self.assertEqual((self.asked, self.looked), ([], [("user", "hidden")]))

    def test_a_name_that_is_not_in_the_list(self):
        """The list can be a part of the files: then the engine looks in all of
        them, and "no such user" is said only when it read them to the end."""
        s = self.screen()
        for whole, code, said in ((True, None, "not_here"), (False, "needs-network", "not_here"),
                                  (False, "not-all-read", "not_read"), (False, "timed-out", "not_read")):
            with self.subTest((whole, code)):
                s.app._toasts.clear()
                dialog = self.dialog(s, whole)
                self.files = {"hidden": code}
                s.play(self.go(dialog), "ALT_p", *list("hidden") + ["F4", "ESCAPE"])
                self.assertIn(text.t("attr.%s.group" % said, name="hidden"), self.said(s))
                self.assertEqual((self.asked, self.looked),
                                 ([], [] if whole else [("group", "hidden")]))
        dialog = self.dialog(s, False)
        self.files = {"hidden": 4711}
        s.play(self.go(dialog), "ALT_e", *list("hidden") + ["F4", s.shot, "ENTER"])
        self.assertTrue(s.shots[-1].find("hidden"))
        self.assertEqual((self.box, self.asked), ([{"uid": 4711}], []))

    def test_the_directory_is_asked_with_the_box(self):
        """For the two that are shown, and not for the ones that have a name;
        then for what is typed."""
        s = self.screen()
        dialog = self.dialog(s, owner=4242)
        s.play(self.go(dialog), *self.directory(dialog) + (
            lambda _s: self.assertEqual(self.asked, [("user", 4242)]),), s.shot, "ALT_e", *list("nobody9") + ["ENTER", "ALT_p", *list("9999"), "ENTER", s.shot,
                                                   "ALT_s"])
        self.assertTrue(s.shots[0].find("hidden"))
        self.assertTrue(s.shots[1].find("far"))
        self.assertEqual(self.asked[1:], [("user", "nobody9"), ("group", 9999)])
        self.assertIn(text.t("attr.no_account.user", name="nobody9"), self.said(s))
        self.assertEqual(self.box, [{"gid": 9999}])
        # and a name that somebody knows
        dialog = self.dialog(s)
        s.play(self.go(dialog), *self.directory(dialog) + ("ALT_e",) + tuple("hidden")
               + ("ENTER", "ALT_s"))
        self.assertEqual(self.asked, [("user", "hidden")])
        self.assertEqual(self.box, [{"uid": 4242}])

    def test_the_wait_has_an_end(self):
        s = self.screen()
        dialog = self.dialog(s, owner=4242)
        self.gate.clear()
        s.patient = False
        with mock.patch.object(attributes, "PATIENCE", 0.2):
            s.play(self.go(dialog), *self.directory(dialog) + (
                s.shot, s.when(lambda: dialog.box.waits is None), "ESCAPE"))
        self.assertTrue(s.shots[0].find(text.t("attr.asking")))
        self.assertFalse(dialog.box.directory)
        self.assertIn(text.error("timed-out"), self.said(s))
        # the user can stop it, and an answer that comes later changes nothing
        s.app._toasts.clear()
        with mock.patch.object(attributes, "PATIENCE", 3000):
            s.play(self.go(dialog), *self.directory(dialog) + (s.shot,)
                   + self.directory(dialog) + (s.shot, "ESCAPE"))
            self.assertTrue(s.shots[1].find(text.t("attr.asking")))
            self.assertFalse(s.shots[2].find(text.t("attr.asking")))
            s.until(lambda: not s.app.working)          # while the system still thinks
            self.assertEqual(self.answered, [])
            self.gate.set()
            s.play()
        self.assertEqual(dialog.box.learned, {})
        self.assertNotIn(text.error("timed-out"), self.said(s))

    def test_nothing_is_set_before_the_account_is_known(self):
        s = self.screen()
        dialog = self.dialog(s)
        self.gate.clear()
        s.patient = False
        s.play(self.go(dialog), *self.directory(dialog) + ("ALT_n", "ALT_e") + tuple("hidden")
               + ("ENTER", "ALT_s", s.shot, lambda _s: self.assertEqual(self.box, []),
                  lambda _s: self.gate.set(), s.when(lambda: dialog.box.owner == 4242), "ALT_s"))
        self.assertTrue(s.shots[0].find(text.t("attr.wait")))
        self.assertEqual(self.box, [{"uid": 4242, "mtime_ns": "now"}])

    def test_a_number_nobody_has(self):
        s = self.screen()
        dialog = self.dialog(s)
        s.play(self.go(dialog), "ALT_p", *list("77777") + ["F4", s.shot, "ENTER"])
        self.assertEqual(self.box, [{"gid": 77777}])
        self.assertTrue(s.shots[0].find("77777"))
        s.play(self.go(dialog), "ALT_p", *list("4294967295") + ["F4", "ESCAPE"])  # "no change"
        self.assertEqual(dialog.box.group, 77777)

    def test_a_list_that_is_not_all(self):
        """The files could not be read to their end, or the system is set up to
        have accounts from elsewhere too."""
        rows = [("x", (None,) * 8 + (0, 0))]
        for complete, elsewhere in ((True, False), (True, True), (False, False)):
            with mock.patch.object(attrs, "own_accounts", lambda: attrs.Own(0, True, ())), \
                    mock.patch.object(attrs, "accounts", side_effect=lambda kind: attrs.Accounts(
                        [(0, kind)], complete, elsewhere)):
                facts = Facts()
                attributes._accounts(facts, rows, lambda v: list(v)[0])
            whole = complete and not elsewhere
            self.assertEqual(facts.accounts, {"user": ([(0, "user")], whole),
                                              "group": ([(0, "group")], whole)})

    @unittest.skipIf(WINDOWS, "owner and group")
    def test_the_command_asks_nobody(self):
        s = self.screen()
        with mock.patch.object(attrs, "accounts", side_effect=attrs.accounts) as accounts, \
                mock.patch.object(attrs, "account_name") as name, \
                mock.patch.object(attrs, "account_id") as number:
            s.play(s.to("one.txt"), "CTRL_A", s.shot, "ALT_p", "DOWN", "ESCAPE", "ESCAPE")
        self.assertTrue(s.shots[0].find(text.t("attr.ownership")))
        self.assertEqual(accounts.call_args_list, [mock.call("user"), mock.call("group")])
        self.assertFalse(name.called or number.called)

    def test_the_help_says_how_it_works(self):
        s = self.screen()
        said = " ".join(" ".join(line.split()) for line in s.app._help_text(None, s.app))
        self.assertIn(text.t("help.about.attributes"), " ".join(said.split()))

    def test_what_a_process_may_change(self):
        """The groups of who is not root are his own, by the names of the files."""
        rows = [("x", (None,) * 8 + (1000, 5)), ("y", (None,) * 8 + (1000, 7))]
        files = {"user": attrs.Accounts([(1000, "anna")], True, False),
                 "group": attrs.Accounts([(5, "tty"), (7, "wheel")], True, False)}
        for own, wanted, groups in (
                (attrs.Own(0, True, ()), (True, True), files["group"][0]),
                (attrs.Own(1000, False, (7, 3000)), (False, True), [(3000, "3000"), (7, "wheel")]),
                (attrs.Own(1001, False, ()), (False, False), [])):
            with mock.patch.object(attrs, "own_accounts", lambda own=own: own), \
                    mock.patch.object(attrs, "accounts", files.get):
                facts = Facts()
                attributes._accounts(facts, rows, lambda v: (
                    lambda v: v[0] if len(set(v)) == 1 else None)(list(v)))
            self.assertEqual((facts.give, facts.regroup), wanted)
            self.assertEqual((facts.owner, facts.group), (1000, None))
            self.assertEqual(facts.accounts["group"], (groups, True))
            self.assertEqual(facts.names["user", 1000], "anna")


class Links(ScreenCase):
    """Of a link the link itself is meant, and the way through it is asked."""

    def test_a_link_of_this_machine(self):
        self.folder(os.path.join("b", "far"))
        self.link(self.path("b", "far"), os.path.join("a", "near"), True)
        s = self.screen()
        got = []
        real = s.app.board.submit
        s.app.board.submit = lambda kind, sources, destination=None, **kw: got.append(kw) or real(
            kind, sources, destination, **kw)
        s.play(s.to("near"), "CTRL_A", s.shot, "ALT_k", s.shot, "ALT_n", "ALT_s", *YES)
        self.assertTrue(s.shots[0].find("[x] " + text.t("attr.link").replace("&", "")))
        self.assertTrue(s.shots[1].find("[ ] " + text.t("attr.link").replace("&", "")))
        self.assertTrue(got[0].get("follow"))
        self.assertGreater(os.path.getmtime(self.path("b", "far")), time.time() - 3600)

    def test_a_link_that_leads_away(self):
        """Nothing behind it is looked at before a yes; a No keeps the link
        itself, with what was set."""
        eng = self.counting()
        near = self.loc("a", "near")
        self.folder(os.path.join("a", "near"))
        eng.away.add(near)
        got, stat_of = [], eng._engine.stat

        def through(location, follow=False, **kw):
            got.append((location, follow))
            return stat_of(location, follow=follow, **kw)
        eng._engine.stat = through
        s = self.screen()
        s.play(s.to("near"), "CTRL_A", "ALT_n", "ALT_k", s.shot, "ENTER", s.shot, "ESCAPE")
        self.assertTrue(s.shots[0].find(eng.HELD[4:]), s.shots[0].text())
        self.assertTrue(s.shots[1].find("[x] " + text.t("attr.link").replace("&", "")))
        self.assertTrue(s.shots[1].find(text.t("attr.now")))
        self.assertIn((near, False), got)
        self.assertNotIn((near, True), got)
        with mock.patch.object(s.app.board, "submit") as sent:
            s.play(s.to("near"), "CTRL_A", "ALT_n", "ALT_k", *YES + ("ALT_s",) + YES)
        self.assertEqual(sent.call_args[1]["away"], ((near, eng.HELD),))
        self.assertIs(sent.call_args[1]["follow"], True)

    def test_a_link_out_of_a_list(self):
        """A row of a temp panel that nobody said yes to: neither its place
        nor what is behind it counts as picked."""
        self.folder(os.path.join("b", "far"))
        self.link(self.path("b", "far"), os.path.join("a", "near"), True)
        s = self.screen()
        s.app.temp.panels.set(1, [self.loc("a", "near")])
        s.play(lambda s: s.left.go("tmp:1"))
        for wanted in (None, places.PICKED):
            with mock.patch.object(attributes.fileops, "way_to") as asked:
                s.play(s.to("near"), "CTRL_A", "ALT_k", "ESCAPE")
            self.assertEqual(asked.call_args[0][1:3], (self.loc("a", "near"), wanted))
            s.app.temp.panels.confirm(1, ["near"])

    def test_a_look_that_fails(self):
        s = self.screen()
        s.play(s.to("one.txt"))
        os.remove(self.path("a", "one.txt"))
        s.play("CTRL_A")
        self.assertIsNone(s.app.overlay)

    def test_more_than_are_looked_at(self):
        """What the others are like is not known, so every box is as it is."""
        with mock.patch.object(attributes, "MOST", 1):
            facts = attributes.read(self.engine, core, [self.loc("a", "one.txt"),
                                                        self.loc("a", "two.txt")], (), False)
        self.assertEqual(facts.count, 2)
        for known in (facts.rights, facts.attributes):
            self.assertLessEqual(set((known or {}).values()), {None})
        self.assertEqual(set(facts.times.values()), {None})
        self.assertIn(text.t("attr.not_all"), facts.info)

    def test_folders_behind_those_that_are_looked_at(self):
        with mock.patch.object(attributes, "MOST", 1):
            facts = attributes.read(self.engine, core, [self.loc("a", "sub"),
                                                        self.loc("a", "one.txt")], (), False)
        self.assertEqual((facts.letter, facts.whole), ("-", False))
        s = self.screen()
        with mock.patch.object(attributes, "MOST", 1), \
                mock.patch.object(s.app.board, "submit") as sent:
            s.play(s.to("one.txt"), "INSERT", s.to("sub"), "INSERT", "CTRL_A", s.shot, "ALT_h",
                   "ALT_n", "ALT_s", s.shot, *YES)
        self.assertTrue(s.shots[0].find(text.t("attr.several.part", count=2)))
        self.assertFalse(s.shots[0].find("0 folders"))
        said = text.t("attr.ask.deep.part", what=text.t("files.count", count=2))
        self.assertIn(said, " ".join(s.shots[1].text().replace("\u2551", " ").replace(
            "\u2502", " ").split()))
        self.assertIs(sent.call_args[1]["recursive"], True)

    def test_the_look_has_an_end(self):
        """A disk that is slow: the first entry is enough, the rest is unknown."""
        asked = []

        def slow(_self, at, **kw):
            asked.append(at)
        two = [self.loc("a", "one.txt"), self.loc("a", "two.txt")]
        with mock.patch.object(attributes, "SECONDS", 0), \
                mock.patch.object(attrs.Attributes, "owner", slow), \
                mock.patch.object(attrs.Attributes, "flags", slow):
            facts = attributes.read(self.engine, core, two, (), False)
        self.assertEqual(asked, two[:1])
        self.assertEqual(set(facts.times.values()), {None})


for _case in (Command, Accounts, Links):
    _large = type(_case.__name__ + "Large", (_case,), {"SIZE": (190, 50)})
    globals()[_large.__name__] = _large
del _case, _large

if __name__ == "__main__":
    unittest.main()
