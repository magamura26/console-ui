"""Alt+Enter: what an entry is (``features.properties``), and the same box for the
file of a viewer window. Whatever the box shows is asked of the engine."""
import hashlib
import os
import zlib
from unittest import mock

from connav_support import WINDOWS
from screen_support import unittest
from test_sftp_screens import BOX, SiteCase
from test_view_edit import ViewCase

from apps.connav import text
from apps.connav.core import attrs


class Box:
    """Steps and answers about the box that is open."""

    def rows(self, s):
        """``{id: value}``."""
        return {name: value for name, _label, value in s.app.properties.box.rows}

    def buttons(self, s):
        return [name for name, _label in s.app.properties.box.buttons()]

    def look(self, into):
        """A step: ``into`` gets the rows and the buttons."""
        def step(s):
            into.append((self.rows(s), self.buttons(s)))
        return step

    def press(self, name):
        def step(s):
            s.app.properties.box.on = name
            s._batches.insert(0, ["ENTER"])
        return step

    def opened(self, s):
        return s.when(lambda: s.app.properties.box is not None)

    def shown(self, s, *keys, open="ALT_ENTER"):  # noqa: A002
        """The rows and the buttons after ``keys``; the box is closed again."""
        got = []
        s.play(open, self.opened(s), *keys, self.look(got), s.shot, "ESCAPE")
        self.assertIsNone(s.app.properties.box)
        return got[-1]


class Local(Box, ViewCase):
    def test_a_file(self):
        with open(self.path("a", "one.txt"), "wb") as f:
            f.write(b"x" * 1536)
        os.link(self.path("a", "one.txt"), self.path("b", "twin.txt"))
        s = self.screen(size=(100, 30))
        # the key a terminal without the kitty protocol sends counts too
        s.play(s.to("one.txt"))
        for key in ("ALT_ENTER", "ALT_\r"):
            rows, buttons = self.shown(s, open=key)
            self.assertEqual(rows["name"], "one.txt")
            self.assertEqual(rows["path"], self.path("a", "one.txt"))
            self.assertEqual(rows["type"], text.t("attr.kind.text") + ": ASCII")
            self.assertEqual(rows["size"], "1.50 KiB (1,536 B)")
            self.assertEqual(rows["links"], "2")
            self.assertTrue(rows["modified"] and rows["accessed"] and rows["changed"])
            self.assertIn("owner", rows)
            if WINDOWS:
                self.assertTrue(rows["made"])
                self.assertIn(text.t("attr.attr.32"), rows["attributes"])
                self.assertNotIn("rights", rows)
            else:
                self.assertRegex(rows["rights"], r"^0\d{3}  -rw")
                self.assertNotIn("made", rows)
            self.assertNotIn("sha256", rows)        # nothing is summed unasked
            self.assertEqual(buttons, ["sha256", "other", "change", "close"])
        frame = s.shots[-1].text()
        self.assertIn(text.t("prop.title"), frame)
        self.assertIn("1.50 KiB (1,536 B)", frame)

    def test_a_checksum(self):
        with open(self.path("a", "one.txt"), "wb") as f:
            f.write(b"some bytes")
        s = self.screen()
        s.play(s.to("one.txt"))
        rows, buttons = self.shown(s, self.press("sha256"),
                                   s.when(lambda: len(self.rows(s).get("sha256", "")) == 64))
        self.assertEqual(rows["sha256"], hashlib.sha256(b"some bytes").hexdigest())
        self.assertEqual(buttons[0], "sha256")
        # another one is chosen from a list
        rows, _buttons = self.shown(s, self.press("other"), "DOWN", "ENTER",
                                    s.when(lambda: len(self.rows(s).get("crc32", "")) == 8))
        self.assertEqual(rows["crc32"], "%08x" % zlib.crc32(b"some bytes"))
        self.assertNotIn("sha256", rows)

    def test_a_checksum_that_is_cancelled(self):
        with open(self.path("a", "one.txt"), "wb") as f:
            f.write(b"x" * (1 << 22))
        s = self.screen()
        s.busy = True                       # the job stands still, the keys go on
        submit, entries = s.app.board.submit, []

        def held(*args, **kw):
            entries.append(submit(*args, **kw))
            s.app.board.jobs.pause(entries[-1].id)
            return entries[-1]

        got = []
        with mock.patch.object(s.app.board, "submit", held):
            s.play(s.to("one.txt"), "ALT_ENTER", self.opened(s), self.press("sha256"),
                   s.when(lambda: entries), self.look(got), "ESCAPE", self.look(got),
                   self.press("sha256"), s.when(lambda: len(entries) == 2), "F10", "ESCAPE",
                   s.when(lambda: s.app.properties.box is None))
        (rows, buttons), (after, then) = got
        self.assertIn("sha256", rows)
        self.assertEqual(buttons, ["cancel", "close"])
        self.assertNotIn("sha256", after)
        self.assertEqual(then, ["sha256", "other", "change", "close"])
        s.until(lambda: not s.app.board.quiet)
        self.assertEqual([entry.job.state for entry in entries], ["cancelled"] * 2)

    def test_a_folder_is_counted_on_request(self):
        self.file(os.path.join("a", "sub", "deep", "x.bin"), 1000)
        self.file(os.path.join("a", "sub", "y.bin"), 24)
        s = self.screen()
        s.play("CTRL_R", s.to("sub"))
        rows, buttons = self.shown(s)
        self.assertEqual(rows["type"], text.t("attr.kind.folder"))
        self.assertFalse({"size", "inside", "links"} & set(rows))
        self.assertEqual(buttons, ["inside", "change", "close"])
        rows, _buttons = self.shown(s, self.press("inside"),
                                    s.when(lambda: "1.00" in self.rows(s).get("inside", "")))
        self.assertEqual(rows["inside"], text.t("prop.inside.is", size="1.00 KiB (1,024 B)",
                                                files="2", folders="1"))

    def test_a_link_is_not_followed(self):
        if not self.link("nowhere.txt", os.path.join("a", "ln")):
            self.skipTest("no symbolic links here")
        s = self.screen()
        s.play("CTRL_R", s.to("ln"))
        rows, buttons = self.shown(s)
        self.assertEqual(rows["target"], "nowhere.txt")
        self.assertIn(rows["type"], (text.t("attr.kind.link"), text.t("attr.kind.broken-link")))
        self.assertFalse({"size", "rights"} & set(rows))
        self.assertEqual(buttons, ["change", "close"])

    def test_a_member_of_an_archive(self):
        self.zip(t__txt="plain\n")
        s = self.screen()
        s.play("CTRL_R", s.to("z.zip"), "ENTER", s.to("t.txt"))
        rows, buttons = self.shown(s, self.press("sha256"),
                                   s.when(lambda: len(self.rows(s).get("sha256", "")) == 64))
        self.assertEqual(rows["path"], self.path("a", "z.zip") + "!/t.txt")
        self.assertEqual(rows["size"], "6 B")
        self.assertTrue(rows["modified"])
        self.assertFalse({"owner", "accessed", "made", "attributes"} & set(rows))
        self.assertEqual(rows["sha256"], hashlib.sha256(b"plain\n").hexdigest())
        self.assertEqual("change" in buttons, not WINDOWS)

    def test_several(self):
        s = self.screen()
        s.play("SHIFT_KP_PLUS")
        rows, buttons = self.shown(s)
        self.assertEqual(set(rows), {"marked", "size"})
        self.assertEqual(rows["marked"], text.t("files.count", count=4))
        self.assertEqual(rows["size"], text.t("size.part", size="60 B"))
        self.assertEqual(buttons, ["inside", "change", "close"])
        s.play("SHIFT_KP_MINUS", s.to("one.txt"), "INSERT", s.to("two.txt"), "INSERT")
        rows, buttons = self.shown(s)
        self.assertEqual(rows["size"], "40 B")
        self.assertEqual(buttons, ["change", "close"])

    def test_the_button_for_the_attributes(self):
        s = self.screen()
        titles = []
        s.play(s.to("one.txt"), "ALT_ENTER", self.opened(s), self.press("change"),
               s.when(lambda: s.app.overlay is not None and s.app.properties.box is None),
               s.shot, "ESCAPE", lambda s: titles.append(s.app.overlay))
        self.assertIn(text.t("attr.for"), s.shots[-1].text())
        self.assertEqual(titles, [None])


class Site(Box, SiteCase):
    def test_a_file_on_a_site(self):
        self.sites(BOX)
        s = self.connected(self.screen(size=(100, 30)))
        s.play(s.to("a.txt"))
        with mock.patch.object(attrs, "account_name", side_effect=AssertionError("asked")):
            rows, buttons = self.shown(
                s, self.press("sha256"),
                s.when(lambda: len(self.rows(s).get("sha256", "")) == 64))
        self.assertEqual(rows["path"], "sftp:box/a.txt")
        self.assertEqual(rows["size"], "16 B")
        self.assertRegex(rows["rights"], r"^0\d{3}  -r")
        self.assertRegex(rows["owner"] + rows["group"], r"^\d+$")       # no name is looked up
        self.assertFalse({"made", "attributes"} & set(rows))
        self.assertEqual(rows["sha256"], hashlib.sha256(b"from the server\n").hexdigest())
        self.assertIn("change", buttons)


if __name__ == "__main__":
    unittest.main()
