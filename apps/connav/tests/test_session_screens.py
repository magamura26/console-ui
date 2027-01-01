"""Tests of the session manager: the list, the pages of the form, saved passwords
and the master password, the list of the versions before.

Nothing is started but the stand-ins (``test_sftp_screens``, ``test_ftp_screens``),
and no address of an entry is ever connected to but 127.0.0.1. Hosts are words or
addresses from 192.0.2.0/24, passwords are words of the tests."""
import json
import os
import sys
from unittest import mock

import test_ftp_screens
import test_sftp_screens
from connav_support import WINDOWS
from ftp_stand_in import ONE, sha
from screen_support import core, unittest
from test_sftp_screens import BOX, shows
from test_view_edit import asked

from apps.connav import text
from apps.connav.core import engine, remote, secret_store, state
from apps.connav.features import _session_form, _session_list
from apps.connav.ui.fit import wrapped

WORD = "copper-kettle-7"
MASTER = "walnut-harbour-master"
HOST = "192.0.2.7"
#: An entry of a state file of a version before.
OLD = {"name": "box", "host": HOST, "user": "me", "port": None, "identity": None, "start": "/srv"}
#: What the password field shows when a password is saved.
STARS = "\u2022" * 8


class SessionCase(test_sftp_screens.SiteCase):
    connecting = test_sftp_screens.Questions.connecting

    def setUp(self):
        super().setUp()
        self.screens = []

    def screen(self, *args, **kw):
        """A screen; ``unseen`` looks at every frame it drew."""
        s = super().screen(*args, **kw)
        self.screens.append(s)
        return s

    def show(self, s):
        s.app.post(s.app.commands["sftp.sites"].run, s.app, s.pane)

    def store(self, s, **items):
        """The secret store of the test, open; ``items``: user -> password."""
        store = secret_store.SecretStore(s.app.engine)
        store.create(MASTER)
        for user, word in items.items():
            store.put("ssh-password:%s@%s" % (user, HOST), word)
        return store

    def unseen(self, *secrets):
        """None of ``secrets`` was on a screen, or is in a state file."""
        frames = [frame.text() for s in self.screens for frame in s.frames]
        self.assertGreater(len(frames), 1)
        for word in secrets:
            for frame in frames:
                self.assertNotIn(word, frame)
        folder = self.path("conui")
        found = 0
        for at, _folders, names in os.walk(folder):
            for name in names:
                with open(os.path.join(at, name), "rb") as f:
                    raw = f.read()
                found += name == "sessions.json"
                for word in secrets:
                    self.assertNotIn(word.encode(), raw, name)
        self.assertEqual(found, 1)


class Lists(SessionCase):
    def test_the_list_and_its_folders(self):
        self.sites(dict(BOX, name="zed"), dict(BOX, name="work/two", kind="scp"),
                   dict(BOX, name="work/one", user="me", port=2222, start="/srv"),
                   dict(BOX, name="work/deep/last"), dict(BOX, name="alpha", kind="ftp", user="me"))
        for size in ((80, 24), (100, 30)):
            s = self.screen(size=size)
            s.play(self.show, asked(s), s.shot, "ENTER", s.shot, "DOWN", "ENTER", s.shot, "ENTER",
                   s.shot, *"two", s.shot, "ESCAPE")
            top, work, deep, back, found = s.shots
            for name in ("work/", "alpha", "zed", "ftp: me@HOST", text.t("sftp.sites.hint")):
                self.assertIsNotNone(top.find(name), name)
            self.assertIsNone(top.find("me@HOST:2222"))
            for name in ("..", "deep/", "one", "two", "sftp: me@HOST:2222  /srv", "scp: HOST",
                         text.t("sftp.sites.title") + ": work"):
                self.assertIsNotNone(work.find(name), name)
            self.assertIsNotNone(deep.find("last"))
            self.assertIsNotNone(back.find("deep/"))
            self.assertIsNone(found.find("sftp: me@HOST:2222"))      # the search leaves one row
            self.assertIsNotNone(found.find("scp: HOST"))
        self.assertEqual(self.started, [])

    def test_a_new_one_a_copy_a_rename_and_a_removal(self):
        s = self.screen()
        s.play(self.show, asked(s), "INSERT", *"work/box", "TAB", "TAB", *HOST, "TAB", "TAB", *"me",
               "ENTER", s.shot, "ESCAPE")
        one = state.load("sessions")["sessions"][0]
        self.assertEqual(self.listed(), [dict(BOX, name="work/box", host=HOST, port=22, user="me",
                                              timeout=30)])
        self.assertEqual((one["site"], len(one["id"])), ("box", 16))
        self.assertEqual(state.load("sessions")["version"], 2)
        self.assertIsNotNone(s.shots[-1].find("sftp: me@%s:22" % HOST))  # the list shows its folder
        # a copy has an id, a name and a site of its own
        s.play(self.show, asked(s), "ENTER", "DOWN", "F5", s.shot, "ENTER", "ESCAPE")
        self.assertIsNotNone(s.shots[-1].find("work/box 2"))
        both = state.load("sessions")["sessions"]
        self.assertEqual([(e["name"], e["site"]) for e in both], [("work/box", "box"), ("work/box 2", "box_2")])
        self.assertNotEqual(both[0]["id"], both[1]["id"])
        # another name: the id stays
        s.play(self.show, asked(s), "ENTER", "DOWN", "F4", "END", *"es", "ENTER", "ESCAPE")
        renamed = state.load("sessions")["sessions"][0]
        self.assertEqual((renamed["id"], renamed["name"], renamed["site"]),
                         (one["id"], "work/boxes", "boxes"))
        # a name that is there is refused; so is an empty part
        s.play(self.show, asked(s), "ENTER", "DOWN", "DOWN", "F4", *["BACKSPACE"] * 2, *" 2",
               "ENTER", s.shot, *["BACKSPACE"] * 5, s.shot, "ESCAPE", "ESCAPE")
        self.assertIsNotNone(s.shots[-2].find(text.t("sftp.rule.taken")))
        self.assertIsNotNone(s.shots[-1].find(text.t("sftp.rule.name")[:40]))
        # F8 asks, and Cancel is ready
        s.play(self.show, asked(s), "ENTER", "DOWN", "F8", asked(s), "ENTER", "F8", asked(s), "LEFT",
               "ENTER", "ESCAPE")
        self.assertEqual([e["name"] for e in state.load("sessions")["sessions"]], ["work/boxes"])
        self.assertEqual(self.started, [])

    def test_a_name_finds_its_session(self):
        self.sites(dict(BOX, name="work/my box"), BOX)
        s = self.screen()
        got = []
        s.app.sites.connect = lambda pane, name, at=None, password=None: got.append((name, at))
        for said in ("sftp:box", "sftp:box/srv", "ftp:work/my box", "scp:work/my box/srv/x",
                     "sftp:my_box/srv"):
            s.play(self.line(s, said))
        # (the helper of the tests gives a session its whole name as its site: here the file is read)
        self.assertEqual([site for site, _at in got], ["box", "box", "my_box", "my_box", "my_box"])
        self.assertEqual([at for _site, at in got],
                         [None, "sftp:box/srv", None, "sftp:my_box/srv/x", "sftp:my_box/srv"])
        s.play(self.line(s, "sftp:work"))
        self.assertIn(text.t("sftp.unknown", site="work"), self.said(s))
        s.play(self.line(s, "sftp:me@%s" % HOST))
        self.assertIn(text.t("sftp.unknown", site="me@" + HOST), self.said(s))
        self.assertEqual(len(got), 5)

    def test_a_name_wins_over_the_word_of_another(self):
        self.sites(dict(BOX, name="x/db1", site="db1"), dict(BOX, name="db1", site="db1-2"),
                   dict(BOX, name="y/db2", site="db2"))
        s = self.screen()
        got = []
        s.app.sites.connect = lambda pane, name, at=None, password=None: got.append((name, at))
        note = text.t("sftp.meant", site="db1", other="x/db1")
        for said in ("sftp:db2", "sftp:x/db1", "sftp:db1-2"):
            s.play(self.line(s, said))
        self.assertNotIn(note, self.said(s))
        s.play(self.line(s, "sftp:db1/srv"))
        self.assertIn(note, self.said(s))
        s.play(self.line(s, "sftp:db1"))
        self.assertEqual(got, [("db2", None), ("db1", None), ("db1-2", None), ("db1-2", "sftp:db1-2/srv"),
                               ("db1-2", None)])

    def test_a_word_goes_to_no_other_session_of_the_run(self):
        self.sites(dict(BOX, name="x/db1", site="db1"), dict(BOX, name="files"))
        s = self.screen()
        sites = s.app.sites

        def named():
            return [(one["name"], one["site"]) for one in sites.now()["sessions"]]

        def add(name):
            sites.add(_session_list.new_entry(name=name, host=HOST))
        gone, files = sites.now()["sessions"]
        sites.replace(gone, None)
        add("db1")
        self.assertEqual(named(), [("files", "files"), ("db1", "db1-2")])
        # another name: the old word is taken too, but the session itself gets it back
        sites.replace(files, dict(files, name="papers"))
        add("files")
        self.assertEqual(named(), [("papers", "papers"), ("db1", "db1-2"), ("files", "files-2")])
        sites.replace(files, dict(files, name="z/files"))
        self.assertEqual(named()[0], ("z/files", "files"))
        s.play("ESCAPE")
        # what was written is what was shown
        self.assertEqual([(one["name"], one["site"]) for one in state.load("sessions")["sessions"]], named())
        # a kept place of the session that is gone finds nothing
        self.assertIsNone(sites.entry("db1"))

    def test_a_file_with_wrong_types(self):
        """Every value is of its type afterwards, nothing raises, and nothing is started."""
        wrong = (["x"], {"a": 1}, 7, 1.5, True, "", "x" * 40000, "\x1b[31m", -1, 10 ** 30)
        entries = [dict(dict(BOX, name="%s %d" % (key, n), site="s%s%d" % (key, n),
                             id="%s%d" % (key, n), user="me"), **{key: value})
                   for key in _session_list.FIELDS if key != "name" for n, value in enumerate(wrong)]
        entries = [dict(one, kind="ftp") if one["name"].startswith(("tls", "passive")) else one
                   for one in entries]
        self.assertIsNone(state.save("sessions", {"version": 2, "sessions": entries + [
            {"name": value} for value in wrong if value != "x" * 40000] + ["x", 5, None]}))
        s = self.screen(size=(100, 30))
        sites = s.app.sites
        known = sites.now()["sessions"]
        self.assertEqual([one["name"] for one in known], [one["name"] for one in entries] + ["\x1b[31m"])
        self.assertEqual(len({one["site"] for one in known}), len(known))
        self.assertEqual(len({one["id"] for one in known}), len(known))
        for one in known:
            with self.subTest(one["name"]):
                for key in ("name", "site", "id", "kind", "tls"):
                    self.assertIsInstance(one[key], str)
                for key in ("host", "user", "identity", "start", "local"):
                    self.assertIsInstance(one[key], (str, type(None)))
                for key in ("port", "timeout", "keep_alive"):
                    self.assertIn(type(one[key]), (int, type(None)))
                for key in ("compression", "agent", "names", "passive"):
                    self.assertIn(one[key], (True, False, None))
        # what is wrong is refused and not replaced by a default, also after it was written
        again = _session_list._ready(json.loads(json.dumps(known)))
        self.assertEqual(again, known)
        for one in known:
            key, _blank, n = one["name"].partition(" ")
            if key not in ("id", "site") and n in ("0", "1", "3", "5", "6", "8", "9") \
                    or key in ("host", "user", "port", "timeout", "keep_alive") and n == "4":
                with self.subTest(one["name"]):
                    self.assertIn(key, _session_list.problems(core, sites.remote, one, 1024))
        # the location menu shows them, with nothing of a terminal in it
        labels = [label for label, _run in sites.places(s.app)]
        self.assertFalse([label for label in labels if not label.isprintable()])
        sites.change(lambda data: data["sessions"].__setitem__(
            slice(None), [one for one in data["sessions"] if one["name"] == "kind 0"]))
        self.assertIn(text.t("sftp.place", kind="UNKNOWN", site="kind 0"),
                      [label for label, _run in sites.places(s.app)])
        # and the form takes another protocol for it
        s.play(self.show, asked(s), s.shot, "F4", s.shot, *self.OTHER_KIND, s.shot, "ESCAPE", "ESCAPE", "ESCAPE")
        listed, form, changed = s.shots
        self.assertIsNotNone(listed.find("unknown: me@HOST"))
        self.assertIsNotNone(form.find("unknown"))
        self.assertIsNotNone(changed.find("SCP"))
        self.assertEqual(self.started, [])

    #: To the field of the protocol, and to another one.
    OTHER_KIND = ("TAB", "ENTER", "UP", "UP", "ENTER")


class Moved(SessionCase):
    def test_the_old_list_is_read_once_and_stays(self):
        entries = [OLD, dict(OLD, name="shell", kind="scp"),
                   dict(OLD, name="files", kind="ftp", tls="none", passive=False)]
        self.assertIsNone(state.save("sites", {"version": 1, "sites": entries}))
        at = os.path.join(state.state_dir(), "sites.json")
        with open(at, "rb") as f:
            before = f.read()
        s = self.screen()
        s.play(self.show, asked(s), s.shot, "ESCAPE")
        for name in ("box", "shell", "files", "scp: me@%s  /srv" % HOST):
            self.assertIsNotNone(s.shots[-1].find(name), name)
        want = dict(BOX, host=HOST, user="me", start="/srv")
        self.assertEqual(self.listed(), [
            want, dict(want, name="shell", kind="scp"),
            dict(want, name="files", kind="ftp", tls="none", passive=False)])
        found = state.load("sessions")["sessions"]
        # a location that was kept somewhere finds the entry again
        self.assertEqual([one["site"] for one in found], ["box", "shell", "files"])
        self.assertEqual(_session_list.load()["sessions"], found)       # (the ids too)
        # the new file is the list from now on, also an empty one
        self.sites()
        self.assertEqual(_session_list.load()["sessions"], [])
        with open(at, "rb") as f:
            self.assertEqual(f.read(), before)
        # a new file that cannot be read is no reason to go back
        with open(os.path.join(state.state_dir(), "sessions.json"), "w") as f:
            f.write("{")
        self.assertEqual(_session_list.load()["sessions"], [])


class Pages(SessionCase):
    #: The keys that go to a protocol from SFTP, in the list of the field.
    TO = {"sftp": (), "scp": ("TAB", "ENTER", "DOWN", "ENTER"),
          "ftp": ("TAB", "ENTER", "DOWN", "DOWN", "ENTER")}

    def test_the_pages_of_each_protocol(self):
        for size in ((80, 24), (100, 30)):
            for kind, keys in self.TO.items():
                s = self.screen(size=size)
                s.play(self.show, asked(s), "INSERT", *keys, s.shot, "CTRL_PGDN", s.shot, "CTRL_PGDN",
                       s.shot, "CTRL_PGDN", s.shot, "CTRL_PGDN", s.shot, "ESCAPE", "ESCAPE")
                first, folders, connection, last, again = s.shots
                port = "21" if kind == "ftp" else "22"
                self.assertIsNotNone(first.find(kind.upper()))
                self.assertIsNotNone(first.find(text.t("sftp.field.port") + " "))
                self.assertIsNotNone(first.find(port))
                self.assertIsNotNone(folders.find(text.t("sftp.field.local")))
                self.assertIsNotNone(connection.find(text.t("sftp.field.keep_alive")))
                # the page of the other protocol cannot be opened, and the first comes again
                self.assertIsNotNone(last.find(text.t("sftp.field.tls" if kind == "ftp"
                                                      else "sftp.field.agent")), last.text())
                self.assertIsNotNone(again.find(text.t("sftp.field.password")))
                for frame in s.shots:
                    for button in ("dest.ok", "session.connect", "dest.cancel"):
                        self.assertIsNotNone(frame.find(text.t(button)))
        self.assertEqual(self.listed(), [])

    def test_the_texts_have_room(self):
        """No line of the form is cut, in no language."""
        for code in ("en", "de", "hu", "es", "fr"):
            table = text._table(code)
            for key, rows in [("session.note." + name, _session_form.NOTE) for name in
                              ("none", "saved", "moved", "dropped", "connected", "plain", "tls")] + [
                             ("session.about.folders", _session_form.ABOUT),
                             ("session.about.connection", _session_form.ABOUT),
                             ("session.about.ssh", _session_form.ABOUT_SSH)]:
                self.assertLessEqual(len(wrapped(table[key], _session_form.WIDE)), rows, (code, key))

    def test_the_protocol_changes_the_port_and_what_can_be_set(self):
        s = self.screen()
        # 22 becomes 21; a port of the user stays
        s.play(self.show, asked(s), "INSERT", *"one", "TAB", "ENTER", "DOWN", "DOWN", "ENTER", "TAB",
               *HOST, "TAB", "TAB", *"me", *["CTRL_PGDN"] * 3, "ENTER", "DOWN", "ENTER", s.shot,
               "TAB", "ENTER", "ESCAPE")
        self.assertIsNotNone(s.shots[-1].find("unencrypted: whoever"))
        self.assertEqual(self.listed(), [dict(BOX, name="one", kind="ftp", host=HOST, port=21,
                                              user="me", tls="none", timeout=30)])
        # implicit TLS can be chosen, and is refused in the words of the engine
        s.play(self.show, asked(s), "F4", *["CTRL_PGDN"] * 3, "ENTER", "DOWN", "ENTER", "TAB",
               "ENTER", s.shot, "ESCAPE", "ESCAPE")
        self.assertIsNotNone(s.shots[-1].find(text.t("sftp.field.tls") + ": "))
        self.assertEqual(self.listed()[0]["tls"], "none")
        self.assertEqual(self.started, [])

    def test_the_box_for_the_names_of_owners(self):
        self.sites(dict(BOX, host=HOST))
        s = self.screen()
        said = text.t("sftp.field.names")
        s.play(self.show, asked(s), "F4", *["CTRL_PGDN"] * 3, s.shot, "ENTER", "F4",
               *["CTRL_PGDN"] * 3, "TAB", "TAB", " ", s.shot, "ENTER", "ESCAPE")
        self.assertIn("(one more login)", said)      # and nothing of it is cut
        for frame in s.shots:                       # the last words of the text below
            self.assertIsNotNone(frame.find("an empty port."), frame.text())
        off, on = ([one for one in frame.text().splitlines() if said in one][0] for frame in s.shots)
        self.assertNotEqual(off, on)
        self.assertEqual(self.listed(), [dict(BOX, host=HOST, names=True, timeout=30)])
        self.assertTrue(_session_list.entry_of(s.app.sites.entry("box")).names)
        self.assertEqual(self.started, [])

    def test_the_settings_of_the_connection_and_of_ssh(self):
        self.folder("mine")
        self.sites(dict(BOX, host=HOST))
        s = self.screen()
        s.play(self.show, asked(s), "F4", "CTRL_PGDN", *"/srv", "TAB", *self.path("mine"),
               "CTRL_PGDN", *["BACKSPACE"] * 2, *"10", "TAB", "BACKSPACE", *"3601", s.shot, "ENTER",
               s.shot, *["BACKSPACE"] * 4, *"60", "CTRL_PGDN", " ", "TAB", " ", "TAB", "ENTER",
               "ESCAPE")
        for frame in s.shots:
            self.assertIsNotNone(frame.find("0 (off) to 3600 seconds"), frame.text())
        self.assertEqual(self.listed(), [dict(
            BOX, host=HOST, start="/srv", local=self.loc("mine"), timeout=10, keep_alive=60,
            compression=True, agent=False)])
        # what ssh gets for this entry, a session, a shell and a command alike
        entry, sessions = _session_list.entry_of(s.app.sites.entry("box")), s.app.sites.remote
        want = ["-o", "Compression=yes", "-o", "ServerAliveInterval=60", "-o", "IdentityAgent=none"]
        for args in (sessions.args(entry), sessions.args(entry._replace(kind="scp")),
                     sessions.terminal_with(["ssh"], entry, "/srv").argv[1:],
                     sessions.terminal_with(["ssh"], entry, "/srv", "ls").argv[1:]):
            at = args.index("Compression=yes") - 1
            self.assertEqual(args[at:at + 6], want)
        plain = sessions.args(remote.Site(HOST))
        self.assertEqual([said for said in plain if "=" in said], ["BatchMode=yes"])
        for wrong in ({"keep_alive": 3601}, {"keep_alive": -1}, {"keep_alive": True},
                      {"keep_alive": "60"}, {"compression": 1}, {"agent": "no"}):
            with self.assertRaises(core.EngineError) as caught:
                sessions.args(entry._replace(**wrong))
            self.assertEqual(caught.exception.code, "invalid-argument", wrong)
        self.assertEqual(self.started, [])


class Passwords(SessionCase):
    ITEM = "ssh-password:me@" + HOST

    def test_a_password_is_saved_under_a_new_master_password(self):
        s = self.screen()
        store = secret_store.SecretStore(s.app.engine)
        s.play(self.show, asked(s), "INSERT", *"box", "TAB", "TAB", *HOST, "TAB", *["BACKSPACE"] * 2,
               "TAB", *"me", "TAB", *WORD, s.shot, "TAB", " ", "ENTER", asked(s), s.shot,
               *MASTER, "TAB", *MASTER, "ENTER", "F4", s.shot, "ESCAPE", "ESCAPE")
        typed, master, again = s.shots
        self.assertIsNotNone(typed.find("\u2022" * len(WORD)))
        self.assertIsNotNone(master.find("the saved passwords are lost"))
        self.assertIsNotNone(again.find(STARS))
        self.assertIsNone(again.find(STARS + "\u2022"))     # the row says nothing of its length
        self.assertIsNotNone(again.find(text.t("session.note.saved")[:40]))
        self.assertEqual((store.state(), store.has(self.ITEM)), ("open", True))
        self.assertNotIn("password", str(state.load("sessions")))
        self.unseen(WORD, MASTER)
        # what is typed takes its place, and nothing of the row stays
        with mock.patch.object(s.app.sites._store, "put") as put:
            s.play(self.show, asked(s), "F4", *["TAB"] * 5, "BACKSPACE", s.shot, *"new", s.shot,
                   "ENTER", "ESCAPE")
        self.assertIsNotNone(s.shots[-2].find(STARS))
        self.assertIsNone(s.shots[-1].find("\u2022" * 4))
        put.assert_called_once_with(self.ITEM, "new")

    def test_another_address_does_not_get_the_saved_password(self):
        self.sites(dict(BOX, host=HOST, user="me"), dict(BOX, name="twin", host=HOST, user="you"),
                   dict(BOX, name="you", host=HOST, user="you"))
        s = self.screen()
        store = self.store(s, me=WORD, you=WORD)
        s.play(self.show, asked(s), "F4", "TAB", "TAB", "END", "0", s.shot, "BACKSPACE", s.shot, "0",
               "ENTER", "ESCAPE")
        moved, back = s.shots
        self.assertIsNotNone(moved.find(text.t("session.note.moved")[:40]))
        self.assertIsNone(moved.find(STARS))
        self.assertIsNotNone(back.find(STARS))              # the old address has it still
        self.assertEqual(self.listed()[0]["host"], HOST + "0")
        self.assertEqual((store.has(self.ITEM), store.has(self.ITEM + "0")), (False, False))
        # one that another session has too stays, and goes with the last of them
        yours = "ssh-password:you@" + HOST
        s.play(self.show, asked(s), "DOWN", "F8", asked(s), s.shot, "LEFT", "ENTER", "ESCAPE")
        self.assertIsNone(s.shots[-1].find(text.t("session.delete.password")))
        self.assertTrue(store.has(yours))
        s.play(self.show, asked(s), "DOWN", "F8", asked(s), s.shot, "LEFT", "ENTER", "ESCAPE")
        self.assertIsNotNone(s.shots[-1].find(text.t("session.delete.password")))
        self.assertFalse(store.has(yours))
        self.unseen(WORD, MASTER)

    def test_save_that_is_not_ticked_any_more_drops_it(self):
        self.sites(dict(BOX, host=HOST, user="me"))
        s = self.screen()
        store = self.store(s, me=WORD)
        s.play(self.show, asked(s), "F4", *["TAB"] * 6, " ", s.shot, "ENTER", "ESCAPE")
        self.assertIsNotNone(s.shots[-1].find(text.t("session.note.dropped")[:40]))
        self.assertFalse(store.has(self.ITEM))

    def test_the_menu_of_the_master_password(self):
        self.sites(dict(BOX, host=HOST, user="me"))
        s = self.screen()
        store = self.store(s, me=WORD)
        # changed: a wrong one first
        s.play(self.show, asked(s), "F2", s.shot, "m", *"wrong", "TAB", *"other", "TAB", *"other",
               "ENTER", s.shot, *MASTER, "TAB", *"other", "TAB", *"other", "ENTER", "ESCAPE")
        self.assertIn(text.t("secrets.wrong"), self.said(s))
        self.assertIn(text.t("secrets.changed"), self.said(s))
        # locked, and opened with the new one when a password is saved
        s.play(self.show, asked(s), "F2", "l", "ESCAPE")
        self.assertEqual(store.state(), "locked")
        s.play(self.show, asked(s), "F4", *["TAB"] * 5, *"new", "ENTER", asked(s), s.shot, *MASTER,
               "ENTER", asked(s), *"other", "ENTER", "ESCAPE")
        self.assertIsNotNone(s.shots[-1].find(text.t("secrets.unlock")[:30]))
        self.assertIn(text.t("secrets.wrong"), self.said(s))
        self.assertEqual((store.state(), store.has(self.ITEM)), ("open", True))
        # reset: Cancel is ready, and the sessions stay
        s.play(self.show, asked(s), "F2", "a", asked(s), s.shot, "ENTER", "ESCAPE")
        self.assertTrue(store.has(self.ITEM))
        s.play(self.show, asked(s), "F2", "a", asked(s), "LEFT", "ENTER", "ESCAPE")
        self.assertEqual((store.state(), store.has(self.ITEM)), ("none", False))
        self.assertEqual(len(self.listed()), 1)
        self.unseen(WORD, MASTER)


class Connects(test_ftp_screens.FtpCase, SessionCase):
    """From the list and from the form, each kind to its stand-in."""

    def setUp(self):
        super().setUp()
        self.helper = engine.helper_path()
        self.data(WORD.encode(), "takes")
        self.takes, self.noted = self.path("takes"), self.path("notes")
        self.screens = []

    asking = test_sftp_screens.Questions.asking
    notes = test_sftp_screens.Questions.notes
    WORD = WORD

    def screen(self, *args, **kw):
        return SessionCase.screen(self, *args, **kw)

    def test_sftp_with_a_password_for_once(self):
        self.folder("mine")
        self.sites(dict(BOX, user="me", local=self.loc("mine")))
        s = self.screen()
        self.asking(s, "password")
        self.connecting(s, self.show, asked(s), "F4", *["TAB"] * 5, *WORD, *["TAB"] * 4, "ENTER")
        self.assertEqual((s.left.location, s.left.held), ("sftp:box/", False), s.frames[-1].text())
        self.assertEqual(s.right.location, self.loc("mine"))    # its local folder
        self.assertEqual(self.notes(), ["asked password right"])
        self.assertEqual(secret_store.SecretStore(s.app.engine).state(), "none")
        self.unseen(WORD)

    @unittest.skipIf(WINDOWS, "there is no /bin/sh")
    def test_scp_from_the_list(self):
        self.sites(dict(BOX, kind="scp"))
        self.folder("bin")
        s = self.screen()
        s.app.sites.reach = lambda name, entry: s.app.sites.remote.connect_with(
            name, sys.executable,
            ["-I", os.path.join(os.path.dirname(test_sftp_screens.STAND_IN), "scp_stand_in.py"),
             self.path("served"), self.hold, self.path("bin")], start=entry.start, entry=entry)
        s.play(self.show, asked(s), "ENTER")
        self.assertEqual(s.left.location, "scp:box" + self.path("served"))
        s.app.sites.remote.close("box")

    def test_ftp_with_a_saved_password(self):
        server = self.server(tls=ONE)
        self.sites(self.entry(server))
        s = self.screen()
        s.app.sites.reach = s.app.sites.remote.connect          # the program's own way
        self.connecting(s, self.show, asked(s), "F4", *["TAB"] * 5, *WORD, "TAB", " ", "TAB", "TAB",
                        "ENTER", shows(s, text.t("secrets.again")), *MASTER, "TAB", *MASTER, "ENTER",
                        shows(s, text.t("ftp.cert.ask")[:30]), "LEFT", "ENTER")
        self.assertEqual((s.left.location, s.left.held), ("ftp:box/home", False), s.frames[-1].text())
        self.assertEqual(server.said("PASS"), ["PASS " + WORD])
        self.assertEqual(self.known()["certificates"], {"127.0.0.1:%d" % server.port: sha(ONE)})
        self.unseen(WORD, MASTER)


if __name__ == "__main__":
    unittest.main()
