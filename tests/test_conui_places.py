"""places: home folders, drives, pinned and recent folders.

Every system call is replaced, so the Windows tests need no kernel32 and the
POSIX tests no real /media. CONUI_CONFIG points into a temporary folder.
"""
import json
import os
import pathlib
import shutil
import tempfile
import unittest
from unittest import mock

from console_ui import places


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.patch(mock.patch.dict(os.environ, {
            "CONUI_CONFIG": os.path.join(self.dir, "conf", "config.json")}))
        self.patch(mock.patch.object(places, "_memory", []))
        self.patch(mock.patch.object(places, "_session", {}))
        self.patch(mock.patch.object(places, "_unsaved", set()))

    def patch(self, patcher):
        value = patcher.start()
        self.addCleanup(patcher.stop)
        return value

    def write_store(self, text):
        os.makedirs(os.path.dirname(places.store_path()), exist_ok=True)
        with open(places.store_path(), "w", encoding="utf-8") as f:
            f.write(text)

    def read_store(self):
        with open(places.store_path(), encoding="utf-8") as f:
            return json.load(f)


class StoreTests(Base):
    def test_store_is_beside_the_config_file(self):
        self.assertEqual(places.store_path(),
                         os.path.join(self.dir, "conf", "places.json"))

    def test_pins_round_trip_and_do_not_repeat(self):
        self.assertEqual(places.pins(), [])
        places.set_pin("/a")
        places.set_pin("/b")
        places.set_pin("/a")
        self.assertEqual(places.pins(), ["/a", "/b"])
        places.set_pin("/a", False)
        self.assertEqual(places.pins(), ["/b"])

    @unittest.skipUnless(os.name == "nt", "paths differ by case only on Windows")
    def test_windows_pins_ignore_case(self):
        places.set_pin("C:\\A")
        places.set_pin("c:\\a")
        self.assertEqual(places.pins(), ["C:\\A"])
        places.set_pin("c:\\a", False)
        self.assertEqual(places.pins(), [])

    def test_recent_is_memory_only_without_a_name(self):
        places.add_recent(self.dir)
        self.assertEqual(places.recent(), [self.dir])
        self.assertFalse(os.path.exists(places.store_path()))

    def test_recent_with_a_name_is_saved_for_that_app_only(self):
        places.add_recent(self.dir, "one")
        del places._memory[:]
        places._session.clear()
        self.assertEqual(places.recent("one"), [self.dir])
        self.assertEqual(places.recent("two"), [])
        self.assertEqual(places.recent(), [])

    def test_recent_keeps_five_newest_first(self):
        for name in (None, "one"):
            for n in range(7):
                places.add_recent("/%d" % n, name)
            self.assertEqual(places.recent(name), ["/6", "/5", "/4", "/3", "/2"])
            places.add_recent("/3", name)
            self.assertEqual(places.recent(name), ["/3", "/6", "/5", "/4", "/2"])

    def test_writes_keep_what_they_do_not_own(self):
        self.write_store(json.dumps(
            {"pins": ["/p"], "recent": {"other": ["/o"]}, "later": {"x": 1}}))
        places.set_pin("/q")
        places.add_recent("/r", "one")
        self.assertEqual(self.read_store(), {
            "pins": ["/p", "/q"], "recent": {"other": ["/o"], "one": ["/r"]},
            "later": {"x": 1}})
        self.assertEqual(os.listdir(os.path.dirname(places.store_path())),
                         ["places.json"])

    def test_wrong_types_are_broken_data(self):
        self.patch(mock.patch.object(places, "_warn"))
        for text in ('{"pins": 5, "recent": 5}', '[1]', '5',
                     '{"pins": "abc", "recent": {"one": 5}}',
                     '{"pins": [1, null], "recent": {"one": [{}]}}'):
            self.write_store(text)
            places._session.clear()
            self.assertEqual(places.pins(), [], text)
            self.assertEqual(places.recent("one"), [], text)
            places.set_pin("/a")
            places.add_recent("/b", "one")
            self.assertEqual(places.pins(), ["/a"], text)
            self.assertEqual(places.recent("one"), ["/b"], text)

    def store_folder(self):
        return sorted(os.listdir(os.path.dirname(places.store_path())))

    def assert_one_warning(self, text, call, *args):
        with self.assertLogs("console_ui.places", level="WARNING") as logged:
            call(*args)
        self.assertEqual(len(logged.output), 1, logged.output)
        self.assertIn(text, logged.output[0])

    def test_broken_store(self):
        self.write_store("{not json")
        self.assert_one_warning("ignoring", places.pins)

    def test_read_only_store(self):
        self.write_store('{"pins": ["/p"]}')
        with mock.patch.object(places, "_replace", side_effect=OSError("read only")):
            self.assert_one_warning("cannot write", places.set_pin, "/a")
            self.assert_one_warning("cannot write", places.add_recent, "/a", "one")
        self.assertEqual(places.pins(), ["/p"])
        # no temporary file stays behind
        self.assertEqual(self.store_folder(), ["places.json"])

    def test_a_folder_that_refuses_new_files_is_asked_once(self):
        self.write_store('{"pins": ["/p"]}')
        calls = []

        def refuse(*args, **kwargs):
            calls.append(args)
            if len(calls) > 20:
                raise AssertionError("the write loops")
            raise PermissionError("denied")

        with mock.patch("os.open", refuse):
            self.assert_one_warning("cannot write", places.set_pin, "/a")
        self.assertEqual(len(calls), 1)

    def test_a_taken_temporary_name_is_tried_a_few_times(self):
        self.write_store('{"pins": ["/p"]}')
        with mock.patch("os.open", side_effect=FileExistsError("taken")) as create:
            self.assert_one_warning("cannot write", places.set_pin, "/a")
        self.assertTrue(1 < create.call_count <= 10, create.call_count)

    def test_any_failure_removes_the_temporary_file(self):
        self.write_store('{"pins": ["/p"]}')
        with mock.patch("json.dump", side_effect=TypeError("boom")):
            with self.assertRaises(TypeError):
                places.set_pin("/a")
        self.assertEqual(self.store_folder(), ["places.json"])

    def test_path_objects(self):
        path = pathlib.Path("x")
        places.set_pin(path)
        places.add_recent(path)
        places.add_recent(path, "one")
        self.assertEqual(places.pins(), ["x"])
        self.assertEqual(places.recent(), ["x"])
        self.assertEqual(places.recent("one"), ["x"])
        places.set_pin(path, False)
        self.assertEqual(places.pins(), [])

    def test_a_true_value_that_is_not_true_pins_once(self):
        places.set_pin("/a", 2)
        places.set_pin("/a", 2)
        self.assertEqual(places.pins(), ["/a"])

    def test_a_byte_order_mark_is_read(self):
        self.write_store('\ufeff{"pins": ["/p"]}')
        places.set_pin("/a")
        self.assertEqual(places.pins(), ["/p", "/a"])
        self.assertEqual(self.store_folder(), ["places.json"])

    def test_a_file_that_is_replaced_is_kept(self):
        for text, why in (("{not json", "ignoring"), ("[1]", "ignoring"),
                          ("null", "ignoring")):
            self.write_store(text)
            self.assert_one_warning(why, places.set_pin, "/a")
            self.assertEqual(self.store_folder(), ["places.json", "places.json.bad"])
            with open(places.store_path() + ".bad", encoding="utf-8") as f:
                self.assertEqual(f.read(), text)
            self.assertEqual(places.pins(), ["/a"])

    def test_reading_or_a_failed_write_leaves_a_broken_file_in_place(self):
        self.patch(mock.patch.object(places, "_warn"))
        self.write_store("{not json")
        places.pins()
        with mock.patch("os.open", side_effect=PermissionError("denied")):
            places.set_pin("/a")
        self.assertEqual(self.store_folder(), ["places.json"])

    def test_recent_that_cannot_be_saved_lasts_the_session(self):
        self.patch(mock.patch.object(places, "_warn"))
        self.write_store('{"recent": {"one": ["/old"]}}')
        with mock.patch.object(places, "_replace", side_effect=OSError("read only")):
            places.add_recent("/a", "one")
            places.add_recent("/b", "one")
            self.assertEqual(places.recent("one"), ["/b", "/a", "/old"])
            places.add_recent("/n", "new")
            self.assertEqual(places.recent("new"), ["/n"])
        self.assertEqual(places.recent("two"), [])
        self.assertEqual(places.recent(), [])
        places.add_recent("/c", "one")
        self.assertEqual(self.read_store()["recent"]["one"],
                         ["/c", "/b", "/a", "/old"])

    def test_recent_of_a_store_that_cannot_be_opened(self):
        self.patch(mock.patch.object(places, "_warn"))
        with mock.patch.object(places, "open", create=True,
                               side_effect=PermissionError("locked")):
            places.add_recent("/a", "one")
            self.assertEqual(places.recent("one"), ["/a"])

    def test_a_file_that_cannot_be_read_is_not_overwritten(self):
        self.write_store('{"pins": ["/p"]}')
        with mock.patch.object(places, "open", create=True,
                               side_effect=PermissionError("locked")):
            with self.assertLogs("console_ui.places", level="WARNING"):
                places.set_pin("/a")
        self.assertEqual(places.pins(), ["/p"])

    def test_a_name_that_is_not_unicode_round_trips(self):
        places.set_pin("/bad\udcff/Let\u00f6lt\u00e9sek")
        self.assertEqual(places.pins(), ["/bad\udcff/Let\u00f6lt\u00e9sek"])

    def test_set_pin_says_whether_it_is_saved(self):
        self.assertIs(places.set_pin("/a"), True)
        self.assertIs(places.set_pin("/a"), True)               # already so
        self.assertIs(places.set_pin("/a", False), True)
        with mock.patch.object(places, "_write", return_value=False):
            self.assertIs(places.set_pin("/a"), False)
        with mock.patch.object(places, "_read", return_value=None):
            self.assertIs(places.set_pin("/a", False), False)

    def test_replace_is_tried_again_when_refused(self):
        real = os.replace
        refused = [PermissionError(), PermissionError()]

        def flaky(src, dst):
            if refused:
                raise refused.pop()
            real(src, dst)

        with mock.patch("os.replace", flaky), mock.patch("time.sleep"):
            places.set_pin("/a")
        self.assertEqual(places.pins(), ["/a"])


class WindowsTests(Base):
    def setUp(self):
        super().setUp()
        self.patch(mock.patch.object(places, "_WINDOWS", True))

    def test_windows_drives(self):
        types = {"C:\\": 3, "D:\\": 4, "E:\\": 5, "F:\\": 2}
        self.patch(mock.patch.object(places, "_logical_drives",
                                     return_value=0b111100))
        self.patch(mock.patch.object(places, "_drive_type", side_effect=types.get))
        usage = self.patch(mock.patch("shutil.disk_usage"))
        usage.return_value.free = 123
        found = places.drives()
        self.assertEqual([p.name for p in found], ["C:", "D:", "E:", "F:"])
        self.assertEqual([p.path for p in found], list(types))
        self.assertEqual([p.kind for p in found], ["drive"] * 4)
        self.assertEqual([p.free for p in found], [123, None, None, None])
        self.assertEqual([p.network for p in found], [False, True, False, False])
        usage.assert_called_once_with("C:\\")

    def test_fixed_drive_that_refuses_has_no_free(self):
        self.patch(mock.patch.object(places, "_logical_drives", return_value=0b100))
        self.patch(mock.patch.object(places, "_drive_type", return_value=3))
        self.patch(mock.patch("shutil.disk_usage", side_effect=OSError("locked")))
        self.assertEqual(places.drives(), [places.Place("drive", "C:\\", "C:")])

    def test_a_folder_nobody_may_look_at_is_there_without_a_look(self):
        with mock.patch.object(places, "_WINDOWS", False), \
                mock.patch.object(places, "_home", lambda: "/h"), \
                mock.patch.object(places, "_user_dirs", dict), \
                mock.patch.object(os.path, "isdir", lambda p: asked.append(p) or p == "/h"):
            asked = []
            found = places.known_folders(lambda path: path[-1] != "s")
        self.assertEqual([p.kind for p in found], ["home", "documents", "downloads"])
        self.assertEqual([os.path.basename(p) for p in asked], ["h", "Desktop"])

    def test_known_folders(self):
        desktop = os.path.join(self.dir, "Desk")
        os.mkdir(desktop)
        answers = {"desktop": desktop, "downloads": os.path.join(self.dir, "gone")}
        self.patch(mock.patch.object(places, "_home", return_value=self.dir))
        self.patch(mock.patch.object(places, "_win_folder", side_effect=answers.get))
        self.assertEqual(places.known_folders(), [
            places.Place("home", self.dir, os.path.basename(self.dir)),
            places.Place("desktop", desktop, "Desk")])


class PosixTests(Base):
    def setUp(self):
        super().setUp()
        self.patch(mock.patch.object(places, "_WINDOWS", False))
        self.patch(mock.patch.object(places, "_home", return_value=self.dir))
        self.patch(mock.patch.dict(os.environ, {
            "XDG_CONFIG_HOME": os.path.join(self.dir, "xdg")}))

    def test_posix_drives(self):
        tree = {
            "/media": ["me", "cd"],
            "/media/me": ["stick", "plain"],
            "/run/media/me": ["card"],
            "/mnt": ["nas"],
            "/Volumes": ["Backup"],
        }
        mounts = {"/media/cd", "/media/me/stick", "/run/media/me/card",
                  "/mnt/nas", "/Volumes/Backup"}

        def listdir(path):
            if path not in tree:
                raise FileNotFoundError(path)
            return tree[path]

        self.patch(mock.patch.object(places, "_listdir", listdir))
        self.patch(mock.patch.object(places, "_user", return_value="me"))
        self.patch(mock.patch("os.path.ismount", mounts.__contains__))
        usage = self.patch(mock.patch("shutil.disk_usage"))
        usage.return_value.free = 9
        found = places.drives()
        self.assertEqual([p.path for p in found], [
            "/", "/media/cd", "/media/me/stick", "/run/media/me/card",
            "/mnt/nas", "/Volumes/Backup"])
        self.assertEqual([p.name for p in found],
                         ["/", "cd", "stick", "card", "nas", "Backup"])
        self.assertEqual([p.free for p in found], [9] + [None] * 5)
        usage.assert_called_once_with("/")

    def user_dirs(self, text):
        os.makedirs(os.path.join(self.dir, "xdg"))
        with open(os.path.join(self.dir, "xdg", "user-dirs.dirs"), "w",
                  encoding="utf-8") as f:
            f.write(text)

    def test_user_dirs_file(self):
        downloads = os.path.join(self.dir, "Let\u00f6lt\u00e9sek")
        os.mkdir(downloads)
        os.mkdir(os.path.join(self.dir, "Downloads"))
        # a folder switched off is "$HOME/"; a listed one that is missing is left out
        os.mkdir(os.path.join(self.dir, "Desktop"))
        self.user_dirs('# comment\n'
                       'XDG_DOWNLOAD_DIR="$HOME/Let\u00f6lt\u00e9sek"\n'
                       'XDG_DESKTOP_DIR="$HOME/"\n'
                       'XDG_DOCUMENTS_DIR="$HOME/Nowhere"\n')
        self.assertEqual(
            [(p.kind, p.path) for p in places.known_folders()],
            [("home", self.dir), ("downloads", downloads)])

    def test_without_the_file_the_english_names_are_used(self):
        for name in ("Desktop", "Documents"):
            os.mkdir(os.path.join(self.dir, name))
        self.assertEqual([p.kind for p in places.known_folders()],
                         ["home", "desktop", "documents"])


if __name__ == "__main__":
    unittest.main()
