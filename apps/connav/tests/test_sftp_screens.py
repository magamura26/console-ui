"""Tests of connecting a session of the list: a panel on a site, the prefix of
the command line, the questions of ssh, disconnecting. (The list, the form and
the master password: ``test_session_screens``.)

No test starts ssh, and none names a server. What stands in for ssh is
``sftp_stand_in.py``, started with this interpreter (``Sessions.reach`` is
the seam for that), and on Linux, where it is installed, the ``sftp-server`` of
the system by its full path: both speak SFTP on their input and output over a
folder of the test and connect to nothing. ``HOST`` in an entry is a word and
no machine: an entry needs a host, and nothing is ever started with it.
Every program the screens ask for is noted in ``started``; a test that would
start ssh fails there.

The questions of ssh (``Questions``) are asked by the stand-in, through the
helper program that the build script puts beside the engine: the real one,
started as OpenSSH starts it. The passwords are words of the tests."""
import os
import signal
import stat
import sys
import threading
from unittest import mock

import sftp_stand_in
from connav_support import LIMIT, WINDOWS
from screen_support import core, inside, unittest
from test_remote import gone
from test_view_edit import ViewCase, asked

from console_ui.testing import Frame

from apps.connav import text
from apps.connav.core import engine, programs, secret_store, state
from apps.connav.features import sessions
from apps.connav.features._console import why_not

STAND_IN = os.path.abspath(sftp_stand_in.__file__)
#: The SFTP server of OpenSSH, which is started by ssh on a server. Here it
#: is started by its full path, on the folders of this machine.
SERVER = "/usr/libexec/openssh/sftp-server"
#: An entry of the list. ``SiteCase.sites`` gives it an id and its site.
BOX = {"name": "box", "kind": "sftp", "host": "HOST", "user": None, "port": None, "identity": None,
       "start": None, "local": None, "timeout": None, "keep_alive": 0, "compression": False,
       "agent": True, "names": False, "tls": "explicit", "passive": True}


class SiteCase(ViewCase):
    def setUp(self):
        super().setUp()
        self.folder("served")
        self.folder(os.path.join("served", "sub"))
        self.data(b"from the server\n", "served", "a.txt")
        self.data(b"inside\n", "served", "sub", "inner.txt")
        self.hold = self.path("hold")
        #: Every program that was looked for ("ssh") or started (its path).
        self.started = []
        find, open_ = programs.find, core.sftp_open

        def found(engine, name):
            if name != "ssh":
                return find(engine, name)
            self.started.append(name)
            raise programs.NoProgram(name)          # a test has no ssh

        def opened(eng, site, program, args, **kw):
            self.started.append(program)
            if program not in (sys.executable, SERVER):
                raise AssertionError("a test starts no program but its stand-in: %r" % (program,))
            return open_(eng, site, program, args, **kw)

        for patch in (mock.patch.object(programs, "find", found),
                      mock.patch.object(programs, "system_ssh", lambda _engine: None),
                      mock.patch.object(core, "sftp_open", opened)):
            patch.start()
            self.addCleanup(patch.stop)
        self.addCleanup(lambda: self.assertTrue(gone(self.hold), "a stand-in stays"))

    def sites(self, *entries):
        """The state file of the sessions holds ``entries``."""
        self.assertIsNone(state.save("sessions", {"version": 2, "sessions": [
            dict({"id": "id-" + one["name"], "site": one["name"]}, **one) for one in entries]}))

    def listed(self):
        """What the state file has, without what identifies an entry."""
        return [{key: value for key, value in one.items() if key not in ("id", "site")}
                for one in (state.load("sessions") or {}).get("sessions", [])]

    def stand_in(self, s, *switches):
        """The sites of ``s`` are reached through the stand-in."""
        def open_(name, entry):
            return s.app.sites.remote.connect_with(
                name, sys.executable, ["-I", STAND_IN, self.path("served"), self.hold]
                + list(switches), start=entry.start)
        s.app.sites.reach = open_

    def screen(self, *args, **kw):
        s = super().screen(*args, **kw)
        self.stand_in(s)
        return s

    def line(self, s, said):
        """A step: the command line gets ``said`` and Enter."""
        def step(s):
            s._batches[:0] = [[key] for key in said] + [["ENTER"]]
        return step

    def connected(self, s):
        """A screen whose left panel is on the site ``box``."""
        s.play(self.line(s, "sftp:box"))
        self.assertEqual(s.left.location, "sftp:box/")
        self.assertFalse(s.left.held)
        return s


class Lists(SiteCase):
    """What is refused before anything is started."""

    def test_an_entry_of_the_file_is_checked_before_anything_starts(self):
        self.sites(dict(BOX, name="bad", host="-oProxyCommand=x"), dict(BOX, name="far", port=0),
                   dict(BOX, name="odd", start="relative"))
        s = self.screen()
        s.app.sites.reach = s.app.sites.remote.connect   # the program's own way, which asks for ssh
        for name, field in (("bad", "host"), ("far", "port"), ("odd", "start")):
            s.play(self.line(s, "sftp:" + name), asked(s), s.shot, "ENTER")
            self.assertIsNotNone(s.shots[-1].find(text.t("sftp.refused")[:40]), name)
            self.assertIsNotNone(s.shots[-1].find(text.t("sftp.field." + field) + ": "), name)
        self.assertEqual(self.started, [])
        self.assertEqual(s.app.sites.remote.sites(), [])
        self.assertEqual(s.left.location, self.loc("a"))

    def test_the_kind_of_an_entry(self):
        """Every prefix leads to a session of every kind, and one that is no
        kind starts nothing."""
        self.sites(BOX, dict(BOX, name="shell", kind="scp"), dict(BOX, name="odd", kind="nfs"))
        s = self.screen()
        got = []

        def reach(name, entry, **_kw):
            got.append((name, entry.kind))
            raise programs.NoProgram("ssh")

        s.app.sites.reach = reach
        # both prefixes lead to a site of the list, of whatever kind it is
        for said in ("sftp:box", "scp:shell", "sftp:shell"):
            s.play(self.line(s, said), asked(s), s.shot, "ENTER")
        self.assertEqual(got, [("box", "sftp"), ("shell", "scp"), ("shell", "scp")])
        self.assertIsNotNone(s.shots[0].find(text.t("sftp.title", site="box")))
        self.assertIsNotNone(s.shots[1].find(text.t("scp.title", site="shell")))
        s.play(self.line(s, "sftp:odd"), asked(s), s.shot, "ENTER")
        self.assertIsNotNone(s.shots[-1].find(text.t("sftp.rule.kind")))
        self.assertEqual(len(got), 3)
        self.assertEqual(self.started, [])

    def test_a_name_that_is_not_in_the_list_starts_nothing(self):
        self.sites(BOX)
        s = self.screen()
        for name in ("nobody", "box2", "HOST", "-box", "b x"):
            s.play(self.line(s, "sftp:" + name))
            self.assertIn(text.t("sftp.unknown", site=name), self.said(s))
        self.assertEqual(self.started, [])
        self.assertEqual(s.app.sites.remote.sites(), [])
        # the prefix alone opens the list
        s.play(self.line(s, "sftp:"), asked(s), s.shot, "ESCAPE")
        self.assertIsNotNone(s.shots[-1].find(text.t("sftp.sites.title")))

    def test_without_ssh_the_dialog_says_so(self):
        self.sites(BOX)
        s = self.screen()
        s.app.sites.reach = s.app.sites.remote.connect   # the program's own way, which asks for ssh
        s.play(self.line(s, "sftp:box"), asked(s), s.shot, "ENTER")
        self.assertIsNotNone(s.shots[-1].find("No ssh program was found"))
        self.assertEqual(self.started, ["ssh"])         # looked for, and nothing was started
        self.assertEqual(s.app.sites.remote.sites(), [])


class Panels(SiteCase):
    """A panel on a site."""

    def setUp(self):
        super().setUp()
        self.sites(BOX)

    def test_the_location_menu_connects_and_the_panel_works(self):
        if not WINDOWS:                 # the stand-in keeps the mode of a new file: it has that one
            os.chmod(self.path("served", "a.txt"), 0o600)
        s = self.screen()
        # the menu ends with: the site, the list of sites, what later features add
        later = s.app.location_providers[s.app.location_providers.index(s.app.sites.places) + 1:]
        below = 1 + sum(len(provider(s.app)) for provider in later)
        frame = s.play("ALT_F1", s.shot, "END", *["UP"] * below, "ENTER")
        self.assertIsNotNone(s.shots[0].find(text.t("sftp.place", kind="SFTP", site="box")))
        self.assertIsNotNone(s.shots[0].find(text.t("sftp.place.sites")))
        self.assertEqual(self.started, [sys.executable])
        self.assertEqual((s.left.location, s.left.held), ("sftp:box/", False))
        self.assertEqual([n for n in s.names(s.left) if n != ".."], ["sub", "a.txt"])
        self.assertIsNotNone(frame.find(text.t("sftp.status", sites="box")))
        # a folder, and back
        s.play(s.to("sub"), "ENTER")
        self.assertEqual(s.left.location, "sftp:box/sub")
        self.assertIn("inner.txt", s.names(s.left))
        s.play("CTRL_PGUP")
        self.assertEqual((s.left.location, s.cursor()), ("sftp:box/", "sub"))
        # the viewer
        frame = s.play(s.to("a.txt"), "F3")
        self.assertIsNotNone(frame.find("from the server"))
        s.play("ESCAPE")
        # the editor works in a private copy; F2 puts the text back on the site
        s.play(s.to("a.txt"), "F4", "x", "F2")
        self.assertEqual(self.said(s), [])
        self.assertEqual(self.read("served", "a.txt"), b"xfrom the server\n")
        s.play("ESCAPE")
        self.assertIs(s.app.front, s.app.panels)
        # a copy from the site, and one to it
        s.play(s.to("a.txt"), "F5", "ENTER")
        self.assertEqual(self.read("b", "a.txt"), b"xfrom the server\n")
        s.play("TAB", s.to("other.txt"), "F5", "ENTER")
        self.assertEqual(self.read("served", "other.txt"), b"x" * 5)
        self.assertEqual(self.started, [sys.executable])
        # F8: a server has no trash, the question says so, and Cancel is its first answer
        sent = self.submitted(s)
        s.play("TAB", s.to("other.txt"), "F8", asked(s), s.shot, "ENTER")
        self.assertIsNotNone(s.shots[-1].find(text.t("delete.site")))
        self.assertTrue(self.there("served", "other.txt"))
        self.assertEqual(sent, [])
        s.play(s.to("other.txt"), "F8", asked(s), "LEFT", "ENTER")
        self.assertFalse(self.there("served", "other.txt"))
        self.assertEqual([(kind, sources, more["trash"]) for kind, sources, _to, more in sent],
                         [("delete", ["sftp:box/other.txt"], False)])
        # owner and group are numbers of the server, and no list is offered
        s.play(s.to("a.txt"), "CTRL_A", asked(s), s.shot, "ESCAPE")
        self.assertIsNotNone(s.shots[-1].find(text.t("attr.site")))
        self.assertIsNone(s.shots[-1].find(text.t("attr.directory").replace("&", "")))
        # a command runs on the server (``test_remote_shell``), and the shell of
        # this machine gets none for a folder of a site
        self.assertIsNone(s.app.command_line.why())
        self.assertEqual(why_not(s.app, s.left), "line.remote")

    def test_the_names_of_owners_and_what_the_user_may_do(self):
        self.sites(dict(BOX, user="fern"))
        self.folder(os.path.join("served", "etc"))
        self.data(b"root:x:0:0::/:\nfern:x:501:50::/:\nel\x1b[31mm:x:502:50::/:\n",
                  "served", "etc", "passwd")
        self.data(b"moss:x:50:\n", "served", "etc", "group")
        s = self.screen(size=(240, 40))

        def reached(owner):
            s.app.sites.reach = lambda name, entry: s.app.sites.remote.connect_with(
                name, sys.executable,
                ["-I", STAND_IN, self.path("served"), self.hold, "owner=" + owner],
                start=entry.start, entry=entry)

        reached("501:50")
        self.connected(s)
        s.play("CTRL_5", s.to("a.txt"), shows(s, text.t("may.short", what="rw-")), s.shot)
        frame = s.shots[-1]
        line = next(one for one in frame.text().splitlines() if "a.txt" in one)
        self.assertIn("fern", line)
        self.assertIn("moss", line)
        # the number stands beside the name, and it is what is typed
        s.play("CTRL_A", asked(s), s.shot, "ESCAPE")
        frame = s.shots[-1]
        for said in ("501  (fern)", "50  (moss)", text.t("attr.site"), text.t("attr.yours"),
                     text.t("may.by", what="read, write", who="owner")):
            self.assertIsNotNone(frame.find(said), said)
        s.play("ALT_ENTER", s.when(lambda: s.app.properties.box is not None), s.shot, "ESCAPE")
        for said in ("fern  (501)", "moss  (50)", "read, write (owner; by the mode bits alone)"):
            self.assertIsNotNone(s.shots[-1].find(said), said)
        # another session reads for itself; a name comes without what a terminal obeys
        s.app.sites.disconnect("box")
        s.play()
        reached("502:50")
        self.connected(s)
        s.play(s.to("a.txt"), shows(s, text.t("may.short", what="r--")), s.shot)
        self.assertIsNotNone(s.shots[-1].find(" elm "))
        self.assertNotIn("\x1b", s.shots[-1].text())

    @unittest.skipIf(WINDOWS, "there is no /bin/sh")
    def test_a_panel_on_a_site_over_a_shell(self):
        self.sites(dict(BOX, kind="scp"))
        self.folder("bin")
        s = self.screen()
        s.app.sites.reach = lambda name, entry: s.app.sites.remote.connect_with(
            name, sys.executable,
            ["-I", os.path.join(os.path.dirname(STAND_IN), "scp_stand_in.py"), self.path("served"),
             self.hold, self.path("bin")], start=entry.start, entry=entry)
        top = "scp:box" + self.path("served")
        # a panel that still has a place of the kind the entry had before
        s.left.go("sftp:box" + self.path("served", "sub"))
        s.play()
        self.assertTrue(s.left.held)
        s.play("ENTER")
        self.assertEqual((s.left.location, s.left.held), (top + "/sub", False))
        s.play(self.line(s, "cd .."))
        self.assertEqual((s.left.location, [n for n in s.names(s.left) if n != ".."]),
                         (top, ["sub", "a.txt"]))
        frame = s.play(s.to("a.txt"), "F3")
        self.assertIsNotNone(frame.find("from the server"))
        s.play("ESCAPE", s.to("a.txt"), "F4", "x", "F2")
        self.assertEqual((self.said(s), self.read("served", "a.txt")), ([], b"xfrom the server\n"))
        s.play("ESCAPE", s.to("a.txt"), "F5", "ENTER")
        self.assertEqual(self.read("b", "a.txt"), b"xfrom the server\n")
        self.assertIsNone(s.app.command_line.why())
        s.app.sites.remote.close("box")

    def test_a_session_that_ends_is_said_and_nothing_connects_by_itself(self):
        s = self.connected(self.screen())
        os.kill(s.app.sites.state_of("box").pid, signal.SIGTERM)    # the stand-in of this test
        self.assertTrue(gone(self.hold))
        s.play("CTRL_R")
        s.until(lambda: s.left.held)
        self.assertEqual((s.left.location, s.left.source.site), ("sftp:box/", "box"))
        self.assertEqual(s.left.source.error, text.t("sftp.pane.ended"))
        self.assertTrue(any(said.startswith(text.error("not-connected") + ": box")
                            for said in self.said(s)), self.said(s))
        # reading again connects nothing, a copy to the site says why it cannot be, and the
        # other panel works on
        s.play("CTRL_R", "TAB", s.to("other.txt"), "F5", "ENTER")
        self.assertEqual(self.started, [sys.executable])
        self.assertTrue(s.left.held)
        self.assertTrue(self.said(s)[-1].startswith(text.error("not-connected")), self.said(s))
        self.assertFalse(self.there("served", "other.txt"))
        s.play("F3")
        self.assertEqual(self.window(s).document.state.mode, "source")
        s.play("ESCAPE")
        # Enter says why, and "Connect again" is the answer of the user
        s.play("TAB", "ENTER", asked(s), s.shot, "ESCAPE")
        self.assertIsNotNone(s.shots[-1].find(text.t("sftp.again")))
        self.assertEqual(self.started, [sys.executable])
        s.play("ENTER", asked(s), "ENTER")
        self.assertEqual(self.started, [sys.executable] * 2)
        self.assertEqual((s.left.location, s.left.held), ("sftp:box/", False))
        self.assertIn("a.txt", s.names(s.left))

    def test_a_copy_from_one_site_to_another(self):
        self.folder("other")
        self.sites(BOX, dict(BOX, name="two"))
        s = self.screen()
        s.app.sites.reach = lambda name, entry: s.app.sites.remote.connect_with(
            name, sys.executable,
            ["-I", STAND_IN, self.path("served" if name == "box" else "other"), self.hold],
            start=entry.start)
        s.play(self.line(s, "sftp:box"), "TAB", self.line(s, "sftp:two"), "TAB")
        self.assertEqual((s.left.location, s.right.location), ("sftp:box/", "sftp:two/"))
        s.play(s.to("a.txt"), "F5", "ENTER")
        self.assertEqual(self.read("other", "a.txt"), b"from the server\n")
        self.assertEqual(self.started, [sys.executable] * 2)

    def test_a_folder_that_was_only_named_waits_for_enter(self):
        s = self.screen()
        for at, there in (("sftp:box", "sftp:box/"), ("sftp:box/sub", "sftp:box/sub")):
            s.left.go(at)                               # a history, a hotlist, "Go to folder"
            s.play()
            self.assertEqual((s.left.location, s.left.held), (at, True))
            self.assertEqual(s.left.source.error, text.t("sftp.pane.offline"))
            self.assertEqual(s.app.sites.remote.sites(), [])
            s.play("ENTER")
            self.assertEqual((s.left.location, s.left.held), (there, False))
            s.app.post(s.app.commands["sftp.disconnect"].run, s.app, s.pane)
            s.play()
            s.until(lambda: s.left.held)
        self.assertEqual(self.started, [sys.executable] * 2)

    def test_a_connected_site_keeps_its_server(self):
        self.sites(BOX)
        s = self.connected(self.screen())
        here = s.right.location
        # the form: what the session was opened with does not change while it is open, and
        # what is typed goes to the first field that can be changed, the password
        s.play(lambda s: s.app.post(s.app.commands["sftp.sites"].run, s.app, s.pane), asked(s),
               "F4", "x", s.shot, "ENTER", "ESCAPE")
        self.assertIsNotNone(s.shots[-1].find(text.t("session.note.connected")[:40]))
        self.assertEqual(self.listed(), [dict(BOX, timeout=30)])
        # the file is changed behind ConNAV: the session is on the server it was opened
        # with, and nothing goes on with it before the user has said so
        self.sites(dict(BOX, host="ELSE"))
        s.play("TAB", self.line(s, "sftp:box"), asked(s), s.shot, "ESCAPE")
        self.assertIsNotNone(s.shots[-1].find(text.t("sftp.other.yes")))
        self.assertIsNotNone(s.shots[-1].find("ELSE"))
        self.assertEqual((s.right.location, self.started), (here, [sys.executable]))
        self.assertEqual(s.app.sites.sessions(), ["box"])
        # with a yes the session ends and the entry of the list is connected
        s.play(self.line(s, "sftp:box"), asked(s), "LEFT", "ENTER")
        self.assertEqual(self.started, [sys.executable] * 2)
        self.assertEqual((s.right.location, s.right.held), ("sftp:box/", False))
        self.assertEqual((s.left.location, s.left.held), ("sftp:box/", False))
        # a site that left the list while it is connected: the same question, to disconnect
        self.sites()
        s.play("TAB", lambda s: s.app.sites.connect(s.left, "box"), asked(s), s.shot, "LEFT",
               "ENTER")
        self.assertIsNotNone(s.shots[-1].find(text.t("sftp.other.gone.yes")))
        s.until(lambda: s.left.held and s.right.held)
        self.assertEqual(s.app.sites.sessions(), [])

    def test_a_row_of_a_temp_panel_that_is_on_a_site(self):
        from apps.connav.core import attrs
        self.sites(BOX)
        s = self.connected(self.screen())
        asked_of, sent = [], self.submitted(s)

        def never(name):
            def call(*args, **kw):
                asked_of.append(name)
                raise AssertionError("an account of this machine was looked up: " + name)
            return call

        for name in ("accounts", "own_accounts", "account_name", "account_id"):
            patch = mock.patch.object(attrs, name, never(name))
            patch.start()
            self.addCleanup(patch.stop)
        s.play(s.to("a.txt"), "CTRL_S", "4", lambda s: s.right.go("tmp:4"), "TAB")
        self.assertEqual(s.names(s.right), ["a.txt"])
        # the attributes are those of the server: numbers, no list, and nobody is asked
        s.play("CTRL_A", asked(s), s.shot, "ESCAPE")
        self.assertIsNotNone(s.shots[-1].find(text.t("attr.site")))
        self.assertIsNone(s.shots[-1].find(text.t("attr.directory").replace("&", "")))
        self.assertEqual(asked_of, [])
        # F8, and "the entries": there is no trash there, and the question says so
        s.play("F8", asked(s), "RIGHT", "ENTER", asked(s), s.shot, "ENTER")
        self.assertIsNotNone(s.shots[-1].find(text.t("delete.site")))
        self.assertTrue(self.there("served", "a.txt"))
        self.assertEqual(sent, [])

    def test_a_file_that_is_gone_comes_back_for_its_owner_alone(self):
        self.sites(BOX)
        s = self.connected(self.screen())
        s.play(s.to("a.txt"), "F4", "x")
        os.remove(self.path("served", "a.txt"))
        sent = self.submitted(s)
        # On Windows the stand-in shows one mode for every file, so nothing there is
        # "for its owner alone": a second question, and the file as a new one.
        more = (s.when(lambda: len(sent) == 1), asked(s), s.shot, "LEFT", "LEFT", "ENTER") \
            if WINDOWS else ()
        s.play("F2", asked(s), s.shot, "LEFT", "ENTER", *more)
        self.assertIsNotNone(s.shots[0].find("alone"), text.t("save.gone.alone"))
        self.assertEqual([(kind, options.get("replaces"), options.get("rights"))
                          for kind, _sources, _to, options in sent],
                         [("copy", (), "owner-only")] + [("copy", (), None)] * WINDOWS)
        if WINDOWS:
            self.assertIsNotNone(s.shots[1].find("the server did not make it for you alone"))
        else:
            self.assertEqual(stat.S_IMODE(os.stat(self.path("served", "a.txt")).st_mode), 0o600)
        self.assertEqual(self.read("served", "a.txt"), b"xfrom the server\n")

    def test_escape_gives_the_connecting_up(self):
        s = self.screen()
        self.stand_in(s, "silent")                      # it never answers
        sites = s.app.sites
        s.patient = False

        def runs():
            # (not ``held``: it takes the lock for a moment to find out, and a stand-in that
            # starts in that moment cannot write to its file on Windows, and ends)
            return self.there("hold") and os.path.getsize(self.hold) > 0
        s.play(self.line(s, "sftp:box"), shows(s, text.t("sftp.connecting", site="box")),
               s.when(runs), s.shot, "x", "F8", "ESCAPE")
        s.until(lambda: sites.state_of("box") is None and not s.app.working)
        s.patient = True
        s.play()
        self.assertIsNotNone(s.shots[-1].find(text.t("sftp.connecting", site="box")))
        self.assertTrue(gone(self.hold))
        self.assertEqual(s.left.location, self.loc("a"))
        self.assertEqual(s.app.command_line.value, "")  # what was typed meanwhile is for nobody
        self.assertIn(text.t("sftp.given_up", site="box"), self.said(s))

    def test_disconnect_the_end_and_the_next_start(self):
        s = self.connected(self.screen())
        self.assertTrue(sftp_stand_in.held(self.hold))
        s.app.post(s.app.commands["sftp.disconnect"].run, s.app, s.pane)
        s.play()
        s.until(lambda: s.left.held)
        self.assertTrue(gone(self.hold))
        self.assertEqual(s.left.source.error, text.t("sftp.pane.offline"))
        self.assertIn(text.t("sftp.disconnected", site="box"), self.said(s))
        # Enter is the user's word, so it connects without a question
        s.play("ENTER")
        self.assertFalse(s.left.held)
        self.assertTrue(sftp_stand_in.held(self.hold))
        # the end of ConNAV ends the session and its program
        s.play()
        s.app.close()
        self.assertTrue(gone(self.hold))
        self.assertEqual(s.app.sites.remote.sites(), [])
        self.assertEqual(self.started, [sys.executable] * 2)
        # the next start names the folder and connects nothing
        again = self.again()
        self.stand_in(again)
        self.assertEqual((again.left.location, again.left.held), ("sftp:box/", True))
        self.assertEqual(again.left.source.error, text.t("sftp.pane.offline"))
        self.assertEqual(self.started, [sys.executable] * 2)
        again.play("ENTER")
        self.assertFalse(again.left.held)
        self.assertEqual(self.started, [sys.executable] * 3)


def shows(s, said):
    """A step: ``said`` is on the screen."""
    return s.when(lambda: Frame.from_screen(s.app.screen).find(said) is not None)


class Questions(SiteCase):
    """What ssh asks while it connects."""

    MASTER = "walnut-harbour-master"
    WORD = "copper-kettle-7"
    ITEM = "ssh-password:me@host"
    maxDiff = None

    def setUp(self):
        super().setUp()
        self.sites(dict(BOX, user="me"))
        self.helper = engine.helper_path()
        self.assertTrue(os.path.isfile(self.helper),
                        "the helper program is not built: " + engine.build_script())
        self.data(self.WORD.encode(), "takes")
        self.takes, self.noted = self.path("takes"), self.path("notes")

    def asking(self, s, *steps):
        """The sites of ``s`` are reached through a stand-in that asks
        ``steps`` first, through the helper, as an ssh of version 9.9."""
        def open_(name, entry, **more):
            return s.app.sites.remote.connect_with(
                name, sys.executable,
                ["-I", STAND_IN, self.path("served"), self.hold, "ask=" + ",".join(steps),
                 "takes=" + self.takes, "notes=" + self.noted],
                start=entry.start, helper=self.helper, version=(9, 9), entry=entry, **more)
        s.app.sites.reach = open_

    def store(self, s, word=None):
        """The secret store of the test, open, with the password ``word``."""
        store = secret_store.SecretStore(s.app.engine)
        store.create(self.MASTER)
        if word is not None:
            store.put(self.ITEM, word)
        return store

    def notes(self):
        """What the stand-ins wrote down, and nothing of it stays."""
        if not self.there("notes"):
            return []
        lines = self.read("notes").decode().splitlines()
        os.remove(self.noted)
        return lines

    def connecting(self, s, *steps):
        """Type ``steps`` while a connect is under way, and wait for its end.
        (A screen that waits until nothing works would type nothing into a
        question of ssh: the connect works until it is answered.)"""
        s.patient = False
        try:
            s.play(*steps, s.when(lambda: not s.app.working))
        finally:
            s.patient = True
        s.play()

    def test_a_saved_password_is_given_and_nobody_is_asked(self):
        s = self.screen()
        self.asking(s, "password")
        store = self.store(s, self.WORD)
        s.play(self.line(s, "sftp:box"))
        self.assertEqual((s.left.location, s.left.held), ("sftp:box/", False))
        self.assertEqual(self.notes(), ["asked password right"])
        self.assertEqual(self.said(s), [])
        self.assertIsNone(s.app.sites.state_of("box").question)
        # the end of ConNAV wipes the key of the store
        self.assertEqual(store.state(), "open")
        s.play()
        s.app.close()
        self.assertEqual(store.state(), "locked")

    def test_a_wrong_saved_password_is_given_once_and_the_user_is_asked_once(self):
        s = self.screen()
        self.asking(s, "password", "password")      # this one asks again, as ssh does not
        store = self.store(s, "pebble-lantern")
        asks = text.t("sftp.wrong.saved")[:40]
        self.connecting(s, self.line(s, "sftp:box"), shows(s, asks), s.shot, *self.WORD, "ENTER")
        # the saved one went out once, the second question got no answer, and
        # what the user typed was tried once
        self.assertEqual(self.notes(), ["asked password wrong", "asked password none",
                                        "asked password right"])
        self.assertEqual(self.started, [sys.executable] * 2)
        self.assertEqual((s.left.location, s.left.held), ("sftp:box/", False))
        self.assertIsNone(s.shots[-1].find(self.WORD))
        self.assertIsNone(s.shots[-1].find("pebble"))
        # it worked, and "Save" was ticked: the next connect asks nobody
        s.app.post(s.app.commands["sftp.disconnect"].run, s.app, s.pane)
        s.play()
        s.until(lambda: s.left.held)
        s.play("ENTER")
        self.assertEqual((s.left.held, self.notes()), (False, ["asked password right"]))
        self.assertEqual(store.state(), "open")

    def test_the_key_of_a_host_reaches_the_screen_and_no_ends_the_connect(self):
        s = self.screen()
        self.asking(s, "hostkey", "password")
        self.store(s, self.WORD)
        here = s.left.location
        # Enter is No
        self.connecting(s, self.line(s, "sftp:box"), shows(s, "(yes/no/[fingerprint])?"), s.shot,
                        "ENTER", shows(s, "Host key verification failed."), s.shot, "ENTER")
        asked_, failed = s.shots
        # word for word; a line that is too long for the dialog goes on in the next row
        shown = "".join("".join(inside(asked_)).split())
        for line in sftp_stand_in.QUESTIONS["hostkey"].splitlines():
            self.assertIn("".join(line.split()), shown, asked_.text())
        self.assertIsNotNone(asked_.find(text.t("sftp.ask.said")))
        self.assertIsNotNone(asked_.find("\u25ba %s \u25c4" % text.t("sftp.ask.no")))  # No is ready
        self.assertIsNotNone(failed.find(text.t("sftp.failed.not-connected")[:30]))
        self.assertEqual(self.notes(), ["asked hostkey no"])        # and no password went out
        self.assertEqual((s.left.location, s.app.sites.remote.sites()), (here, []))
        # Escape is No too
        self.connecting(s, self.line(s, "sftp:box"), shows(s, "(yes/no/[fingerprint])?"),
                        "ESCAPE", shows(s, "Host key verification failed."), "ENTER")
        self.assertEqual(self.notes(), ["asked hostkey no"])
        # the user's yes goes back, and ssh goes on
        self.connecting(s, self.line(s, "sftp:box"), shows(s, "(yes/no/[fingerprint])?"),
                        "LEFT", "ENTER")
        self.assertEqual(self.notes(), ["asked hostkey yes", "asked password right"])
        self.assertEqual((s.left.location, s.left.held), ("sftp:box/", False))

    def test_a_typed_password_is_saved_under_a_new_master_password(self):
        s = self.screen()
        self.asking(s, "password")
        store = secret_store.SecretStore(s.app.engine)
        self.assertEqual(store.state(), "none")
        # the password, "Save", and the master password twice
        self.connecting(
            s, self.line(s, "sftp:box"), shows(s, "me@host's password:"), s.shot,
            *self.WORD, s.shot, "TAB", " ", "ENTER",
            shows(s, text.t("secrets.again")), *self.MASTER, "TAB", *"other", "ENTER",
            shows(s, text.t("secrets.differ")), s.shot,
            "BACKSPACE", "BACKSPACE", "BACKSPACE", "BACKSPACE", "BACKSPACE", *self.MASTER, s.shot,
            "ENTER")
        first, typed, differ, master = s.shots
        self.assertIsNotNone(first.find(text.t("sftp.ask.save")))
        for shot in (typed, differ, master):                # nothing typed is on the screen
            self.assertIsNone(shot.find(self.WORD))
            self.assertIsNone(shot.find(self.MASTER))
        self.assertIsNotNone(differ.find(text.t("secrets.differ")))
        self.assertEqual(self.notes(), ["asked password right"])
        self.assertEqual((s.left.location, s.left.held), ("sftp:box/", False))
        self.assertEqual((store.state(), store.has(self.ITEM)), ("open", True))
        self.assertEqual(self.said(s), [])
        # a locked store that has the password: the master password is asked for
        s.app.post(s.app.commands["sftp.disconnect"].run, s.app, s.pane)
        s.play()
        s.until(lambda: s.left.held)
        store.lock()
        self.connecting(s, "ENTER", shows(s, text.t("secrets.unlock")[:30]), *"not-it", "ENTER",
                        s.when(lambda: text.t("secrets.wrong") in self.said(s)),
                        shows(s, text.t("secrets.unlock")[:30]), *self.MASTER, "ENTER")
        self.assertIn(text.t("secrets.wrong"), self.said(s))
        self.assertEqual(self.notes(), ["asked password right"])
        self.assertEqual((s.left.held, store.state()), (False, "open"))

    def test_cancel_in_a_question_gives_the_connect_up(self):
        s = self.screen()
        self.asking(s, "code")
        self.connecting(s, self.line(s, "sftp:box"), shows(s, "Verification code:"), s.shot,
                        *"123", "ESCAPE")
        self.assertIsNone(s.shots[-1].find(text.t("sftp.ask.save")))   # a code is never saved
        s.until(lambda: s.app.sites.state_of("box") is None)
        self.assertTrue(gone(self.hold))
        self.assertIn(text.t("sftp.given_up", site="box"), self.said(s))
        self.assertEqual(s.app.command_line.value, "")
        # ssh sends an empty answer for a helper that gave none: it was gone before that
        self.assertEqual(self.notes(), [])
        # an answer goes to ssh as it was typed
        self.connecting(s, self.line(s, "sftp:box"), shows(s, "Verification code:"), *"123",
                        "ENTER")
        self.assertEqual(self.notes(), ["asked code 123"])
        self.assertEqual((s.left.location, s.left.held), ("sftp:box/", False))

    def test_the_second_ssh_of_a_jump_hears_nothing_either(self):
        s = self.screen()
        self.asking(s, "jump", "code")
        second = self.path("hold2")
        self.connecting(s, self.line(s, "sftp:box"), shows(s, "Verification code:"), "ESCAPE")
        s.until(lambda: s.app.sites.state_of("box") is None)
        # both are gone, and neither heard of an answer, also not of an empty one
        self.assertFalse(sftp_stand_in.held(second))
        self.assertTrue(gone(self.hold))
        self.assertEqual(self.notes(), [])

        # the first one ends by itself while the second one asks
        def end(s):
            os.kill(s.app.sites.state_of("box").pid, signal.SIGTERM)     # the stand-in of this test

        self.connecting(s, self.line(s, "sftp:box"), shows(s, "Verification code:"), end,
                        shows(s, text.t("sftp.failed.not-connected")[:30]), "ENTER")
        self.assertFalse(sftp_stand_in.held(second))
        self.assertEqual(self.notes(), [])
        # an answer reaches the second one as it was typed
        self.connecting(s, self.line(s, "sftp:box"), shows(s, "Verification code:"), *"12", "ENTER",
                        shows(s, "Verification code:"), *"34", "ENTER",
                        shows(s, "Verification code:"), *"56", "ENTER")
        self.assertEqual(self.notes(), ["asked code 12", "asked code 34", "asked code 56"])
        self.assertEqual((s.left.location, s.left.held), ("sftp:box/", False))

    def test_the_login_for_the_names_is_asked_for_and_given_up_alone(self):
        s = self.screen()
        # (it asks a second time, as an ssh does that goes on without an answer)
        names = self.names_login("ask=code,code", "notes=" + self.noted)
        # the entry does not want it: nothing is started for names
        self.asking(s)
        self.connecting(s, self.line(s, "sftp:box"))
        self.assertEqual((self.notes(), self.there("hold2"), s.left.held), ([], False, False))
        s.app.sites.disconnect("box")
        s.play()
        s = self.with_names(names)
        asked_, asked_before = [], s.app.sites.asked
        s.app.sites.asked = lambda *a, **kw: asked_.append(a[1].text) or asked_before(*a, **kw)
        self.connecting(s, self.line(s, "sftp:box"), shows(s, "Verification code:"), s.shot,
                        *"123", "ESCAPE")
        self.assertIsNotNone(s.shots[-1].find("one more login for the names"))
        self.only_the_session(s)
        self.assertEqual(asked_, ["Verification code: "])
        self.assertEqual(self.notes(), [])          # it got no answer, also no empty one

    def test_escape_in_the_box_gives_the_login_for_the_names_up_alone(self):
        s = self.with_names(self.names_login("silent"))
        esc = text.t("sftp.names.esc")
        self.connecting(s, self.line(s, "sftp:box"), shows(s, esc), s.shot, "ESCAPE", "ESCAPE")
        self.assertIsNone(s.shots[-1].find(text.t("sftp.connecting.esc")))
        self.only_the_session(s)

    def test_the_login_for_the_names_goes_with_its_session(self):
        s = self.with_names(self.names_login("ask=code,code", "notes=" + self.noted))
        sites = s.app.sites

        def end(_s):
            os.kill(sites.state_of("box").pid, signal.SIGTERM)      # the stand-in of this test

        self.connecting(s, self.line(s, "sftp:box"), shows(s, "Verification code:"), end,
                        shows(s, text.t("sftp.failed.not-connected")[:30]), s.shot, "ENTER")
        self.assertIsNone(s.shots[-1].find("Verification code:"))
        self.assertTrue(gone(self.hold) and gone(self.path("hold2")))
        self.assertEqual((self.notes(), sites.remote.sites()), ([], []))

    def test_escape_while_the_old_session_is_still_there_gives_the_connect_up(self):
        s = self.with_names(self.names_login("silent"))
        sites = s.app.sites
        self.connecting(s, self.line(s, "sftp:box"), shows(s, text.t("sftp.names.esc")), "ESCAPE")
        self.only_the_session(s)
        # the entry names another server now, and the end of the old session takes a while
        self.sites(dict(BOX, host="ELSE", user="me", names=True))
        go, close, left = threading.Event(), sites.remote.close, []
        self.addCleanup(go.set)

        def slow(name):
            go.wait(LIMIT)
            return close(name)

        leave = sites.remote.leave_names
        sites.remote.leave_names = lambda name: left.append(name) or leave(name)
        sites.remote.close = slow
        self.connecting(s, self.line(s, "sftp:box"), shows(s, text.t("sftp.other.yes")),
                        "LEFT", "ENTER",
                        shows(s, text.t("sftp.connecting.esc")), "ESCAPE",
                        s.when(lambda: text.t("sftp.given_up", site="box") in self.said(s)),
                        # a new connect waits until it has ended, and the user is told
                        self.line(s, "sftp:box"),
                        s.when(lambda: text.t("sftp.leaving", site="box") in self.said(s)),
                        lambda _s: go.set())
        # (the connect went on when the old session was gone, and is ended all the same)
        self.assertEqual((left, sites.state_of("box")), ([], None))
        self.assertTrue(gone(self.hold) and gone(self.path("hold2")))
        self.assertEqual(sites._leaving, set())

    def test_a_site_is_not_left_for_ever_when_its_last_close_does_not_start(self):
        s = self.screen()
        sites, work, go = s.app.sites, s.app.work, threading.Event()
        self.addCleanup(go.set)

        def slow(name, entry):
            go.wait(LIMIT)
            raise s.app.core.EngineError("io")

        def refuses(fn, *args, **kw):
            if fn == sites.remote.close and go.is_set():
                raise RuntimeError("can't start new thread")
            return work(fn, *args, **kw)

        sites.reach, s.app.work = slow, refuses
        with mock.patch.object(sessions, "AGAIN", LIMIT):       # the end of the connect closes
            with self.assertRaisesRegex(RuntimeError, "can't start"):
                self.connecting(s, self.line(s, "sftp:box"),
                                shows(s, text.t("sftp.connecting.esc")), "ESCAPE",
                                s.when(lambda: sites._leaving == {"box"} and s.app.working == 1),
                                lambda _s: go.set())
        self.assertEqual(sites._leaving, set())
        # a call that did not start is none that works
        before = s.app.working
        with mock.patch.object(s.app, "run_worker", side_effect=RuntimeError("can't start")):
            with self.assertRaises(RuntimeError):
                work(len, "")
        self.assertEqual(s.app.working, before)

    def test_escape_ends_the_box_when_the_login_for_the_names_does_not_end(self):
        s = self.with_names(self.names_login("silent"))
        remote, tries = s.app.sites.remote, []
        leave = remote.leave_names

        def fails_once(name):
            tries.append(name)
            if len(tries) == 1:
                raise s.app.core.EngineError("io")
            return leave(name)

        remote.leave_names = fails_once
        esc = shows(s, text.t("sftp.names.esc"))
        self.connecting(s, self.line(s, "sftp:box"), esc, "ESCAPE",
                        s.when(lambda: len(tries) == 1 and s.app.working < 3), "ESCAPE",
                        s.when(lambda: len(tries) == 2))
        self.only_the_session(s)
        # it is said to be over and goes on: Escape gives all of it up then
        s.app.sites.disconnect("box")
        s.play()
        remote.leave_names = lambda name: tries.append(name)
        gives_up = text.t("sftp.connecting.esc")
        with mock.patch.object(sessions, "WAY_OUT", 0.5):
            # (the box says what Escape does, before that time and after it)
            self.connecting(s, "ENTER", esc, s.shot, "ESCAPE", s.when(lambda: len(tries) == 3),
                            shows(s, gives_up), s.shot, "ESCAPE")
        before, after = s.shots[-2:]
        self.assertIsNone(before.find(gives_up))
        self.assertIsNone(after.find(text.t("sftp.names.esc")))
        self.assertIn(text.t("sftp.given_up", site="box"), self.said(s))
        s.until(lambda: s.app.sites.state_of("box") is None)

    def names_login(self, *switches):
        """One more login for the names, by a stand-in of its own."""
        self.addCleanup(lambda: self.assertTrue(gone(self.path("hold2")), "a stand-in stays"))
        return (sys.executable,
                ["-I", STAND_IN, self.path("served"), self.path("hold2")] + list(switches), (9, 9))

    def with_names(self, names):
        """A screen whose session wants the names by command, and gets ``names``
        for it. The server has a file with a name for the user ``me``."""
        self.sites(dict(BOX, user="me", names=True))
        self.folder(os.path.join("served", "etc"))
        self.data(b"me:x:%d:0::/:\n" % os.stat(self.path("served", "a.txt")).st_uid,
                  "served", "etc", "passwd")
        s = self.screen()
        self.asking(s)
        plain = s.app.sites.reach
        s.app.sites.reach = lambda name, entry: plain(
            name, entry, names=names if entry.names else None)
        return s

    def only_the_session(self, s):
        """The login for the names has ended, the session has not, and the
        file says the names."""
        self.assertTrue(gone(self.path("hold2")))
        self.assertEqual((s.left.location, s.left.held), ("sftp:box/", False))
        self.assertTrue(s.app.sites.state_of("box").connected)
        self.assertNotIn(text.t("sftp.given_up", site="box"), self.said(s))
        uid = os.stat(self.path("served", "a.txt")).st_uid
        self.assertEqual(s.app.engine.people("sftp:box/a.txt", uid, None, None)[0], "me")

    def test_a_question_closes_when_its_ssh_has_ended(self):
        s = self.screen()
        self.asking(s, "code")
        sites = s.app.sites

        def end(_s):
            os.kill(sites.state_of("box").pid, signal.SIGTERM)      # the stand-in of this test

        self.connecting(s, self.line(s, "sftp:box"), shows(s, "Verification code:"), end,
                        shows(s, text.t("sftp.failed.not-connected")[:30]), s.shot, "ENTER")
        self.assertIsNone(s.shots[-1].find("Verification code:"))
        self.assertTrue(gone(self.hold))
        self.assertEqual(sites.remote.sites(), [])

    def test_an_ssh_that_can_ask_nothing_says_why(self):
        s = self.screen()
        s.app.sites.reach = s.app.sites.remote.connect   # the program's own way
        find = programs.find

        def found(eng, name):
            # what stands in for ssh here is the interpreter: it knows none of
            # the arguments, says so and ends, and with -V it names no OpenSSH
            return sys.executable if name == "ssh" else find(eng, name)

        with mock.patch.object(programs, "find", found):
            self.connecting(s, self.line(s, "sftp:box"), shows(s, "OpenSSH 8.5"), s.shot, "ENTER")
            self.assertIsNotNone(s.shots[-1].find("Python %d.%d" % sys.version_info[:2]))
            with mock.patch.object(engine, "helper_path", lambda: self.path("no-helper")):
                self.connecting(s, self.line(s, "sftp:box"),
                                shows(s, engine.build_script()), s.shot, "ENTER")
            # OpenSSH 8.4 can hand its questions to a program, but it does not
            # mark what a server asks: it is asked nothing either
            remote = s.app.sites.remote
            with mock.patch.object(remote, "version", lambda program: ("OpenSSH_8.4p1 of a test", (8, 4))):
                self.connecting(s, self.line(s, "sftp:box"),
                                shows(s, "OpenSSH_8.4p1 of a test"), s.shot, "ENTER")
            self.assertIsNotNone(s.shots[-1].find("OpenSSH 8.5"))
            self.assertEqual(list(remote.mute.values()), [("version", "OpenSSH_8.4p1 of a test")])
            self.assertEqual(remote.core.SSH_OLDEST, (8, 5))
        self.assertEqual(self.started, [sys.executable] * 3)
        self.assertEqual(s.app.sites.remote.sites(), [])


@unittest.skipUnless(not WINDOWS and os.path.isfile(SERVER), "no sftp-server of the system here")
class Server(SiteCase):
    """With the SFTP server of OpenSSH in the place of the stand-in: what the
    stand-in cannot do."""

    def screen(self, *args, **kw):
        s = super().screen(*args, **kw)
        s.app.sites.reach = lambda name, entry: s.app.sites.remote.connect_with(
            name, SERVER, ["-e"], start=entry.start)
        return s

    def gone(self, pid):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        return False

    def test_a_save_keeps_the_mode_and_a_folder_is_deleted_for_good(self):
        self.sites(dict(BOX, start=self.path("served")))
        os.chmod(self.path("served", "a.txt"), 0o640)
        s = self.screen()
        s.play(self.line(s, "sftp:box"))
        here = "sftp:box" + self.path("served")
        self.assertEqual((s.left.location, s.left.held), (here, False))
        self.assertEqual(self.started, [SERVER])
        pid = s.app.sites.state_of("box").pid
        s.play(s.to("a.txt"), "F4", "x", "F2")
        self.assertEqual(self.said(s), [])
        self.assertEqual(self.read("served", "a.txt"), b"xfrom the server\n")
        self.assertEqual(stat.S_IMODE(os.stat(self.path("served", "a.txt")).st_mode), 0o640)
        s.play("ESCAPE", s.to("sub"), "F8", asked(s), s.shot, "LEFT", "ENTER")
        self.assertIsNotNone(s.shots[-1].find(text.t("delete.site")))
        self.assertFalse(self.there("served", "sub"))
        s.play()
        s.app.close()
        self.assertTrue(self.gone(pid))

    def test_a_file_that_is_gone_comes_back_with_its_mode_for_its_owner(self):
        self.sites(dict(BOX, start=self.path("served")))
        os.chmod(self.path("served", "a.txt"), 0o600)
        s = self.screen()
        s.play(self.line(s, "sftp:box"), s.to("a.txt"), "F4", "x")
        os.remove(self.path("served", "a.txt"))
        s.play("F2", asked(s), s.shot, "LEFT", "ENTER")
        self.assertIsNotNone(s.shots[-1].find("alone"), text.t("save.gone.alone"))
        self.assertEqual(self.said(s), [])
        self.assertEqual(self.read("served", "a.txt"), b"xfrom the server\n")
        self.assertEqual(stat.S_IMODE(os.stat(self.path("served", "a.txt")).st_mode), 0o600)

    def test_a_folder_is_moved_from_one_site_to_another(self):
        self.folder("other")
        self.sites(dict(BOX, start=self.path("served")),
                   dict(BOX, name="two", start=self.path("other")))
        s = self.screen()
        s.play(self.line(s, "sftp:box"), "TAB", self.line(s, "sftp:two"), "TAB")
        self.assertEqual(s.right.location, "sftp:two" + self.path("other"))
        s.play(s.to("sub"), "F6", "ENTER")
        self.assertEqual(self.said(s), [])
        self.assertEqual(self.read("other", "sub", "inner.txt"), b"inside\n")
        self.assertFalse(self.there("served", "sub"))


if __name__ == "__main__":
    unittest.main()
