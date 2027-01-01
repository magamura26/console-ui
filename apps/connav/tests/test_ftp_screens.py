"""Tests of the screens of an FTP site: the question about a certificate, the
warning before plain FTP, a panel on such a site, and what it does not have.

The server is ``ftp_stand_in.py``, threads of the test on 127.0.0.1. Nothing
else is connected to, no name is looked up, and no program is started. The
password is a word of the tests."""
import os

import ftp_stand_in
from connav_support import WINDOWS
from ftp_stand_in import ONE, TWO, sha
from screen_support import core, unittest
import test_sftp_screens
from test_sftp_screens import BOX, shows
from test_view_edit import asked

from console_ui.testing import Frame

from apps.connav import text
from apps.connav.core import state

WORD = "copper-kettle-7"


def solid(frame):
    """The text of a frame without a blank or a line end."""
    return "".join(frame.text().split())


class FtpCase(test_sftp_screens.SiteCase):
    connecting = test_sftp_screens.Questions.connecting

    def screen(self, *args, **kw):
        s = super().screen(*args, **kw)
        s.app.sites.reach = s.app.sites.remote.connect       # the program's own way
        return s

    def server(self, **kw):
        server = ftp_stand_in.Server(WORD, **kw)
        self.addCleanup(server.close)
        return server

    def entry(self, server, **more):
        return dict(BOX, host="127.0.0.1", port=server.port, user="me", kind="ftp", **more)

    def disconnect(self, s):
        s.app.post(s.app.commands["sftp.disconnect"].run, s.app, s.pane)
        s.play()
        s.until(lambda: s.left.held)

    def known(self):
        return state.load("ftp_known") or {}


class Certificates(FtpCase):
    def test_a_new_one_is_asked_about_and_kept(self):
        server = self.server(tls=ONE)
        self.sites(self.entry(server))
        s = self.screen()
        here = s.left.location
        ask, question = text.t("ftp.cert.ask")[:30], text.t("sftp.ask.password")
        # Enter is No: nobody signed in, and nothing is kept
        self.connecting(s, self.line(s, "ftp:box"), shows(s, ask), s.shot, "ENTER")
        shot = s.shots[-1]
        said = solid(shot)
        self.assertIn(":".join(sha(ONE)[:8][i:i + 2] for i in range(0, 8, 2)).upper(), said)
        self.assertIsNotNone(shot.find("CN=certificate one"))
        self.assertIsNotNone(shot.find("127.0.0.1:%d" % server.port))
        self.assertIsNotNone(shot.find("\u25ba %s \u25c4" % text.t("sftp.ask.no")))
        self.assertEqual((s.left.location, server.lines), (here, ["AUTH TLS"]))
        self.assertEqual(self.known(), {})
        # yes, then the password; what the certificate says is kept, not the word
        self.connecting(s, self.line(s, "ftp:box"), shows(s, ask), "LEFT", "ENTER",
                        shows(s, question), *WORD, "ENTER")
        self.assertEqual((s.left.location, s.left.held), ("ftp:box/home", False))
        place = "127.0.0.1:%d" % server.port
        self.assertEqual(self.known()["certificates"], {place: sha(ONE)})
        self.assertEqual(server.said("PASS"), ["PASS " + WORD])
        self.assertIsNotNone(Frame.from_screen(s.app.screen).find("a.txt"))
        self.assertEqual(self.started, [])
        # no command there, and the text says why
        s.play(*"dir", s.shot)
        self.assertIsNotNone(s.shots[-1].find(text.t("line.site")[:20]))
        self.assertEqual((s.app.command_line.value, s.left.location), ("", "ftp:box/home"))
        # the next connect asks nothing about it
        self.disconnect(s)
        self.connecting(s, "ENTER", shows(s, question), *WORD, "ENTER")
        self.assertFalse(s.left.held)
        # another certificate: both are on the screen, Enter changes nothing
        self.disconnect(s)
        server.tls, before = TWO, len(server.lines)
        self.connecting(s, "ENTER", shows(s, text.t("ftp.failed.ftp-certificate")[:40]), s.shot, "ENTER")
        said = solid(s.shots[-1])
        for pem in (ONE, TWO):
            self.assertIn(":".join(sha(pem)[:8][i:i + 2] for i in range(0, 8, 2)).upper(), said)
        self.assertEqual(server.lines[before:], ["AUTH TLS"])
        self.assertEqual(self.known()["certificates"], {place: sha(ONE)})
        self.assertEqual(s.app.sites.remote.sites(), [])
        # the site leaves the list, and its certificate is forgotten
        s.play(lambda s: s.app.post(s.app.commands["sftp.sites"].run, s.app, s.pane), asked(s),
               "DELETE", "LEFT", "ENTER", "ESCAPE")
        self.assertEqual(self.listed(), [])
        self.assertEqual(self.known()["certificates"], {})


class Plain(FtpCase):
    def test_the_warning_comes_every_time(self):
        server = self.server()
        self.sites(self.entry(server, tls="none"))
        s = self.screen()
        warning, question = text.t("ftp.plain")[:30], text.t("sftp.ask.password")
        # the first time Enter is No, and nothing was connected to
        s.play(self.line(s, "ftp:box"), shows(s, warning), "ENTER")
        self.assertEqual((server.lines, s.app.sites.remote.sites()), ([], []))
        self.connecting(s, self.line(s, "ftp:box"), shows(s, warning), "LEFT", "ENTER",
                        shows(s, question), *WORD, "ENTER")
        self.assertEqual((s.left.location, s.left.held), ("ftp:box/home", False))
        # it comes again, and now yes is ready
        self.disconnect(s)
        self.connecting(s, "ENTER", shows(s, warning), "ENTER",
                        shows(s, question), *WORD, "ENTER")
        self.assertFalse(s.left.held)
        self.assertEqual(len(server.said("PASS")), 2)
        # a file comes with F5, and one goes
        s.play("END", "F5", asked(s), "ENTER")
        s.until(lambda: self.there("b", "a.txt"))
        self.assertEqual(self.read("b", "a.txt"), b"from the server\n")
        s.play("TAB", "END", "F5", asked(s), "ENTER")
        s.until(lambda: "/home/other.txt" in server.files)
        self.assertEqual([name for name in server.files if "connav-part" in name], [])

    def test_an_entry_is_checked_first(self):
        server = self.server()
        good = self.entry(server)
        self.sites(dict(good, name="nobody", user=None), dict(good, name="late", tls="implicit"),
                   dict(good, name="odd", tls="ssl3"), dict(good, name="key", identity="/k"),
                   dict(good, name="way", passive="no"))
        s = self.screen()
        for name, field in (("nobody", "user"), ("late", "tls"), ("odd", "tls"),
                            ("key", "identity"), ("way", "passive")):
            s.play(self.line(s, "ftp:" + name), asked(s), s.shot, "ENTER")
            self.assertIsNotNone(s.shots[-1].find(text.t("sftp.refused")[:40]), name)
            self.assertIsNotNone(s.shots[-1].find(text.t("sftp.field." + field) + ": "), name)
        self.assertEqual((server.lines, s.app.sites.remote.sites()), ([], []))


@unittest.skipUnless(WINDOWS or os.uname().sysname == "Linux",
                     "a stranger needs a second address of this machine")
class Active(unittest.TestCase):
    def test_a_connection_from_another_address_is_not_taken(self):
        server = ftp_stand_in.Server(WORD, stranger=True)
        self.addCleanup(server.close)
        eng = core.Engine()
        core.ftp_open(eng, "box", "127.0.0.1", "me", port=server.port, tls="none", passive=False,
                      password=WORD, timeout=20.0)
        self.addCleanup(core.sftp_close, eng, "box")
        names, _blind = core.rename_place(eng, "ftp:box/home")
        self.assertTrue(server.refused)
        self.assertEqual(sorted(names), ["a.txt", "sub"])


if __name__ == "__main__":
    unittest.main()
