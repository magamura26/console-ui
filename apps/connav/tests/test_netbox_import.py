"""Tests of the import of NetBox session files.

Every file here is made up: hosts are addresses from 192.0.2.0/24, names, users and
passwords are words of the tests, scrambled by the encoder below. Nothing is connected."""
import codecs
import collections
import xml.etree.ElementTree
from unittest import mock

import test_session_screens
from screen_support import core, unittest
from test_session_screens import HOST, MASTER
from test_sftp_screens import BOX
from test_view_edit import asked

from apps.connav import text
from apps.connav.core import places, state
from apps.connav.features import _netbox

WORD, OTHER = "lantern-gravel-3", "pebble-orchard-9"


def scrambled(user, word, host=HOST):
    """``EncryptPassword`` of WinSCP's Security.cpp: the flag, the mark of a length of one
    byte, the length, a shift with as many bytes, the user, the host and the word."""
    clear = (user + host + word).encode("utf-8")
    raw = b"\xff\x00" + bytes((len(clear), 3)) + b"\x11\x22\x33" + clear
    return "".join("%02X" % (~b & 0xFF ^ 0xA3) for b in raw + b"\x44" * (50 - len(raw)))


def session(name, **values):
    """A ``Session``, with the elements in the order they are given."""
    return '<Session name="%s">%s</Session>' % (
        name, "".join("<%s>%s</%s>" % (key, said, key) for key, said in values.items()))


def file_of(*sessions, version="2.1", head='<?xml version="1.0" encoding="utf-8"?>\n'):
    return ('%s<NetBox version="%s"><Sessions>%s</Sessions></NetBox>'
            % (head, version, "\n".join(sessions))).encode("utf-8")


def read(*sessions, **kw):
    return _netbox.read(file_of(*sessions, **kw), lambda said: "at " + said)


class Files(unittest.TestCase):
    def test_what_a_session_has(self):
        plain, full, ftp = read(
            session("plain", HostName=HOST, UserName="me"),
            session("full", HostName=HOST, PortNumber=2222, UserName="me", Password="A35C",
                    PublicKeyFile="C:\\keys\\box", FSProtocol="SCP", RemoteDirectory="/srv/data",
                    LocalDirectory="C:\\work", Compression="Yes", TryAgent="No", Timeout=60, PingType=1,
                    PingInterval=1, PingIntervalSecs=15, TunnelHostName="x", ProxyHost="y"),
            session("files", HostName=HOST, PortNumber=21, UserName="me", FSProtocol="FTP", Ftps=3,
                    FtpPasvMode="No", RemoteDirectory="home"))
        self.assertEqual((plain.name, plain.state, plain.password, plain.port, plain.left),
                         ("plain", "ready", False, False, []))
        self.assertEqual(plain.values, {
            "kind": "sftp", "host": HOST, "user": "me", "port": 22, "start": None, "local": None,
            "identity": None, "timeout": None, "compression": False, "agent": True})
        self.assertEqual(full.values, {
            "kind": "scp", "host": HOST, "user": "me", "port": 2222, "start": "/srv/data",
            "local": "at C:\\work", "identity": "C:\\keys\\box", "timeout": 60, "compression": True,
            "agent": False, "keep_alive": 75})
        self.assertEqual((full.password, full.left), (True, ["ProxyHost", "TunnelHostName"]))
        self.assertEqual((ftp.values["kind"], ftp.values["tls"], ftp.values["passive"]),
                         ("ftp", "explicit", False))
        # a folder that is not from the root stays out, and is named
        self.assertEqual((ftp.values["start"], ftp.left), (None, ["RemoteDirectory"]))

    def test_the_protocols(self):
        found = read(*[session("s", HostName=HOST, FSProtocol=said, Ftps=ftps) for said, ftps in (
            ("SCP", ""), ("0", ""), ("SFTP (SCP)", ""), ("SFTP", ""), ("2", ""), ("", ""), ("5", 0),
            ("FTP", 1), ("FTP", 2), ("FTP", 7), ("WebDAV", ""), ("6", ""), ("S3", ""), ("gopher", ""))])
        self.assertEqual([(one.values["kind"], one.values.get("tls")) for one in found[:10]], [
            ("scp", None), ("scp", None), ("sftp", None), ("sftp", None), ("sftp", None), ("sftp", None),
            ("ftp", "none"), ("ftp", "implicit"), ("ftp", "explicit"), ("ftp", "explicit")])
        self.assertEqual([one.state for one in found], ["ready"] * 10 + ["unsupported"] * 4)

    def test_names(self):
        for said, name in (("My%20box", "My box"), ("work/deep/box", "work/deep/box"),
                           ("%EF%BB%BFH%C3%BCtte", "H\u00fctte"), ("\ufeffH\u00fctte", "H\u00fctte"),
                           ("/a//b /", "a/b"), ("a%0Ab%1B[31m", "ab[31m"), ("", HOST),
                           ("x" * 300, "x" * 200), ("100%", "100%")):
            with self.subTest(said):
                self.assertEqual(read(session(said, HostName=HOST))[0].name, name)

    def test_values_that_can_be_none(self):
        found = read(session("a", HostName="192.0.2.7&#10;x"), session("b", HostName=HOST, UserName="me&#9;"),
                     session("c", HostName=HOST, RemoteDirectory="/a&#13;b"), session("d"),
                     session("e", HostName=HOST, PortNumber=70000, Timeout=-1),
                     session("f", HostName=HOST, FSProtocol="FTP", PortNumber="x"),
                     session("g", HostName=HOST, PingType=1, PingInterval=61))
        self.assertEqual([one.state for one in found], ["unreadable"] * 4 + ["ready"] * 3)
        self.assertEqual([(one.values["port"], one.port) for one in found[4:]],
                         [(22, True), (21, True), (22, False)])
        self.assertEqual((found[4].left, found[6].left), (["Timeout"], ["PingInterval"]))

    def test_a_file_that_is_refused(self):
        good = session("a", HostName=HOST)
        bomb = '<!DOCTYPE NetBox [<!ENTITY a "aaaa">]>'
        for data, why in (
                (file_of(good, head=bomb), "doctype"), (file_of(good, head="<!DOCTYPE NetBox>"), "doctype"),
                (file_of(good, head="<!dOcTyPe NetBox>"), "doctype"), (b"\xef\xbb\xbf" + file_of(
                    good, head=bomb), "doctype"), (file_of(good, head='<!ENTITY a "aaaa">'), "doctype"),
                (file_of(good).replace(b"192", b"\xff\xfe"), "encoding"),
                (file_of(good).replace(b"192", b"\0"), "encoding"),
                (file_of(good) + b" " * _netbox.MAX_FILE, "large"), (b"<NetBox", "broken"), (b"", "broken"),
                (file_of(good, version="1.9"), "other"), (file_of(good, version=""), "other"),
                (b'<Other version="2.1"/>', "other"), (file_of(*[good] * 1001), "many")):
            with self.subTest(why), self.assertRaises(_netbox.Refused) as caught:
                _netbox.read(data, lambda said: None)
            self.assertEqual(caught.exception.why, why)
        # the bytes behind a byte order mark are the same file
        self.assertEqual(len(_netbox.read(b"\xef\xbb\xbf" + file_of(good), str)), 1)


    def test_another_encoding_hides_nothing(self):
        """A good file with an entity, in UTF-16: refused before a parser has a byte."""
        said = ('<!DOCTYPE NetBox [<!ENTITY a "%s">]>' % HOST
                + file_of(session("a", HostName="&a;"), head="").decode())
        # (it is one a parser takes: this is what the search has to see)
        tree = xml.etree.ElementTree.fromstring(said.encode("utf-16"))
        self.assertEqual(tree.findtext("Sessions/Session/HostName"), HOST)
        with mock.patch.object(xml.etree.ElementTree, "XMLParser", side_effect=AssertionError("parsed")):
            for head in ("", '<?xml version="1.0" encoding="utf-16"?>'):
                for code, mark in (("utf-16-le", codecs.BOM_UTF16_LE), ("utf-16-be", codecs.BOM_UTF16_BE)):
                    for before in (mark, b""):
                        with self.subTest(code, mark=before), \
                                self.assertRaises(_netbox.Refused) as caught:
                            _netbox.read(before + (head + said).encode(code), lambda at: None)
                        self.assertEqual(caught.exception.why, "encoding")
            with self.assertRaises(_netbox.Refused) as caught:
                _netbox.read(said.encode("utf-8"), lambda at: None)
            self.assertEqual(caught.exception.why, "doctype")


class Import(test_session_screens.SessionCase):
    def setUp(self):
        super().setUp()
        patch = mock.patch.object(places, "GLANCE", 60.0)
        patch.start()
        self.addCleanup(patch.stop)

    def screen(self, *args, **kw):
        s = super().screen(*args, **kw)

        def dialog(title, start=".", mode="open", filters=None, *, name="", ask_overwrite=False,
                   links=True):
            self.assertEqual((start, mode, filters[0][1]), (self.path("a"), "open", "*.netbox"))
            self.assertTrue(callable(links))
            return self.path("made.netbox")
        s.app.file_dialog = dialog
        return s

    def made(self, *sessions, data=None):
        self.data(file_of(*sessions) if data is None else data, "made.netbox")

    def bring(self, s, *events):
        """Import the file from the menu of the list, up to the list of what it has."""
        labels = [text.t("session.menu.import")]
        self.assertIn("&", labels[0])
        s.play(self.show, asked(s), "F2", "i", s.when(lambda: s.app.overlay is not None), *events)

    def lines(self, frame, **counts):
        """The closing message has these lines, and no other one with a number."""
        words = collections.Counter(counts)
        for key in ("taken", "skipped", "unsupported", "unreadable", "stored", "kept", "nofit",
                    "master", "scrambled", "account", "without", "port", "fix"):
            line = text.t("import.done." + key, count=words[key])
            head = line.rpartition(":")[0]
            seen = " ".join(frame.text().split()).replace("\u2502 \u2502", " ")
            self.assertEqual(head[:44] in seen, bool(words[key]) or key == "taken", (key, seen))
            if words[key]:
                self.assertIn(line[-30:], seen)

    def test_an_import(self):
        self.made(
            session("work/one", HostName=HOST, PortNumber=22, UserName="me", Password=scrambled("me", WORD),
                    TunnelHostName="x"),
            session("work/two", HostName=HOST, UserName="you", Password=scrambled("me", WORD)),
            session("three", HostName=HOST, PortNumber=0, UserName="ann", FSProtocol="FTP", Ftps=1,
                    Password=scrambled("ann", OTHER)),
            session("four", HostName=HOST, UserName="eve", Password="A35D" + "00" * 42),
            session("five", HostName=HOST, UserName="bob", Password="no digits"),
            session("six", HostName=HOST, Password=scrambled("", WORD)),
            session("web", HostName=HOST, FSProtocol="WebDAV"), session("bad", HostName="a b"))
        s = self.screen()
        # no store yet: make one, with a master password typed twice
        s.app.sites.store()
        s.play(self.show, asked(s), "F2", "i", asked(s), s.shot, "LEFT", "ENTER", asked(s), s.shot,
               "ENTER", asked(s), *MASTER, "TAB", *MASTER, "ENTER", asked(s), s.shot, "ENTER", s.shot, "ESCAPE")
        listed, store, done, after = s.shots
        for said in ("SFTP  work/one", "FTP   three", "?     web  [not supported]",
                     "bad  [unreadable]", HOST):
            self.assertIsNotNone(listed.find(said), said)
        self.assertIsNotNone(store.find(text.t("import.store.without")))
        self.lines(done, taken=6, unsupported=1, unreadable=1, stored=2, nofit=1, master=1, scrambled=1,
                   account=1, port=1, fix=1)
        self.assertIsNotNone(done.find("TunnelHostName"))
        self.assertIsNotNone(after.find("work/"))
        known = state.load("sessions")["sessions"]
        self.assertEqual([(one["name"], one["site"], one["kind"], one["port"], one["tls"]) for one in known], [
            ("work/one", "one", "sftp", 22, "explicit"), ("work/two", "two", "sftp", 22, "explicit"),
            ("three", "three", "ftp", 21, "implicit"), ("four", "four", "sftp", 22, "explicit"),
            ("five", "five", "sftp", 22, "explicit"), ("six", "six", "sftp", 22, "explicit")])
        sites = s.app.sites
        self.assertEqual([sites.has(sites.item_of(one)) for one in known], [True, False, True] + [False] * 3)
        self.unseen(WORD, OTHER, MASTER, scrambled("me", WORD), scrambled("ann", OTHER))
        self.assertEqual(self.started, [])

    def test_a_name_that_is_there(self):
        self.sites(dict(BOX, name="one", host="192.0.2.9", user="old"), dict(BOX, name="two"))
        self.made(session("one", HostName=HOST, UserName="me", Password=scrambled("me", WORD)),
                  session("two", HostName=HOST, UserName="me"))
        s = self.screen()
        self.store(s).put("ssh-password:old@192.0.2.9", OTHER)
        before = state.load("sessions")["sessions"]
        way = ("F2", "i", asked(s), "LEFT", "ENTER", asked(s))

        def names():
            return [(one["name"], one["host"]) for one in state.load("sessions")["sessions"]]
        # Escape takes nothing
        s.play(self.show, asked(s), *way, s.shot, "ESCAPE", "ESCAPE")
        self.assertIsNotNone(s.shots[-1].find(text.t("import.way.rename")))
        self.assertEqual(names(), [("one", "192.0.2.9"), ("two", "HOST")])
        # skip, for all
        s.play(self.show, asked(s), *way, " ", " ", "TAB", " ", "ENTER", asked(s), s.shot,
               "ENTER", "ESCAPE")
        self.lines(s.shots[-1], taken=0, skipped=2)
        self.assertEqual(names(), [("one", "192.0.2.9"), ("two", "HOST")])
        # replace the first one, and a number for the other
        s.play(self.show, asked(s), *way, " ", "ENTER", asked(s), "ENTER", asked(s), s.shot, "ENTER", "ESCAPE")
        self.lines(s.shots[-1], taken=2, stored=1)
        after = state.load("sessions")["sessions"]
        self.assertEqual(names(), [("one", HOST), ("two", "HOST"), ("two 2", HOST)])
        self.assertEqual((after[0]["id"], after[0]["site"]), (before[0]["id"], before[0]["site"]))
        sites = s.app.sites
        self.assertTrue(sites.has("ssh-password:me@%s:22" % HOST))
        self.assertFalse(sites.has("ssh-password:old@192.0.2.9"))   # the account has no session
        self.unseen(WORD, OTHER)

    def passwords(self, s, *sessions, way=(" ", "ENTER", asked)):
        """Import ``sessions``, with "replace" for a name that is there: the accounts whose
        password the engine was asked to store, and the closing message."""
        self.made(*sessions)
        got = []
        real = type(s.app.sites.store()).import_netbox

        def seen(store, kind, scrambled, user, host, port):
            got.append((user, host, port))
            return real(store, kind, scrambled, user, host, port)
        with mock.patch.object(type(s.app.sites.store()), "import_netbox", seen):
            s.play(self.show, asked(s), "F2", "i", asked(s), "LEFT", "ENTER", asked(s),
                   *[asked(s) if key is asked else key for key in way], s.shot, "ENTER", "ESCAPE")
        return got, s.shots[-1]

    def test_a_password_of_a_session_that_was_not_chosen_stays(self):
        """The file has a session named as X with the account of A."""
        a = dict(BOX, name="A", host=HOST, user="me", port=22)
        self.sites(a, dict(BOX, name="X", host="192.0.2.9", user="old"))
        s = self.screen()
        self.store(s).put("ssh-password:me@%s:22" % HOST, OTHER)
        got, done = self.passwords(s, session("X", HostName=HOST, UserName="me",
                                              Password=scrambled("me", WORD)))
        self.assertEqual(got, [])
        self.lines(done, taken=1, kept=1)
        self.assertTrue(s.app.sites.has("ssh-password:me@%s:22" % HOST))
        # X has the account of A now: replaced again, A still has it too
        self.assertEqual([one["host"] for one in self.listed()], [HOST, HOST])
        got, done = self.passwords(s, session("X", HostName=HOST, UserName="me",
                                              Password=scrambled("me", WORD)))
        self.assertEqual(got, [])
        self.lines(done, taken=1, kept=1)

    def test_the_password_of_the_session_that_is_replaced(self):
        self.sites(dict(BOX, name="X", host=HOST, user="me", port=22), dict(BOX, name="A", host="192.0.2.9"))
        s = self.screen()
        self.store(s).put("ssh-password:me@%s:22" % HOST, OTHER)
        got, done = self.passwords(s, session("X", HostName=HOST, UserName="me",
                                              Password=scrambled("me", WORD)))
        self.assertEqual(got, [("me", HOST, 22)])
        self.lines(done, taken=1, stored=1)

    def test_two_sessions_of_a_file_with_one_account(self):
        s = self.screen()
        self.store(s)
        got, done = self.passwords(s, *[session(name, HostName=HOST, UserName="me", Password=scrambled(
            "me", word)) for name, word in (("one", WORD), ("two", OTHER))], way=())
        self.assertEqual(got, [("me", HOST, 22)])           # the first one, as it would be one by one
        self.lines(done, taken=2, stored=1, kept=1)

    def test_without_the_passwords_and_a_store_that_is_locked(self):
        self.made(session("one", HostName=HOST, UserName="me", Password=scrambled("me", WORD)))
        s = self.screen()
        self.store(s).lock()
        s.play(self.show, asked(s), "F2", "i", asked(s), "LEFT", "ENTER", asked(s), s.shot, "RIGHT", "ENTER",
               asked(s), s.shot, "ENTER", "ESCAPE")
        self.assertIsNotNone(s.shots[0].find(text.t("import.store.unlock")))
        self.lines(s.shots[1], taken=1, without=1)
        # unlocked: a saved password of the account is not written over
        s.app.sites.store().unlock(MASTER)
        s.app.sites.store().put("ssh-password:me@%s:22" % HOST, OTHER)
        s.play(self.show, asked(s), "F2", "i", asked(s), "LEFT", "ENTER", asked(s), "ENTER", asked(s), s.shot,
               "ENTER", "ESCAPE")
        self.lines(s.shots[2], taken=1, kept=1)

    def test_files_that_are_refused(self):
        s = self.screen()
        for data, why in ((b"<!DOCTYPE x>" + file_of(), "import.refused.doctype"),
                          (b" " * (2 << 20), "import.refused.large"), (file_of(), "import.none")):
            self.made(data=data)
            s.play(self.show, asked(s), "F2", "i", s.shot, "ESCAPE")
            self.assertIsNotNone(s.shots[-1].find(text.t(why)[:40]), why)
        self.assertFalse(state.exists("sessions"))

    def test_the_engine_checks_whose_it_is(self):
        s = self.screen()
        store = self.store(s)
        for user, answer in (("me", "stored"), ("you", "no fit")):
            self.assertEqual(store.import_netbox("scp", scrambled("me", WORD), user, HOST, None), answer)
        self.assertTrue(store.has("ssh-password:me@" + HOST))
        self.assertFalse(store.has("ssh-password:you@" + HOST))
        for kind, user in (("webdav", "me"), ("sftp", "-me"), ("sftp", "")):
            with self.assertRaises(core.EngineError) as caught:
                store.import_netbox(kind, scrambled("me", WORD), user, HOST, None)
            self.assertEqual(caught.exception.code, "invalid-argument")
            self.assertNotIn(scrambled("me", WORD), str(caught.exception))


if __name__ == "__main__":
    unittest.main()
