"""Tests of commands and a shell on the server of a site.

No test starts ssh, and none names a server. ``remote_stand_in.py`` plays ssh
in the terminal and the shell of the server behind it (``RemoteShells.start``
is the seam); the session of the site itself is ``sftp_stand_in.py``. On Linux
the line for the login shell is also read by the real ``sh`` of this machine,
in folders of the test."""
import json
import os
import subprocess
import sys
import time
from unittest import mock

import remote_stand_in
from connav_support import LIMIT, WINDOWS
from screen_support import core, unittest
from test_sftp_screens import BOX, SiteCase, shows
from test_view_edit import asked

from apps.connav import text
from apps.connav.core import engine, places, programs, remote, secret_store
from apps.connav.features import shell
from apps.connav.ui.shellview import RemoteSession

STAND_IN = os.path.abspath(remote_stand_in.__file__)


def alive(pid):
    """Does the process ``pid``, one a test started, run?"""
    if WINDOWS:
        import ctypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.restype = ctypes.c_void_p
        handle = kernel.OpenProcess(0x00100000, False, pid)     # SYNCHRONIZE
        if not handle:
            return False
        try:
            return kernel.WaitForSingleObject(ctypes.c_void_p(handle), 0) == 0x102
        finally:
            kernel.CloseHandle(ctypes.c_void_p(handle))
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


class RemoteCase(SiteCase):
    SIZE = (100, 30)
    USER = None

    def setUp(self):
        super().setUp()
        self.sites(dict(BOX, user=self.USER))
        self.log, self.takes, self.noted = (self.path(n) for n in ("runs", "takes", "notes"))
        self.steps, self.helper, self.version = (), None, None
        self.saved = []                 # for each start: may what is saved be given?
        self.addCleanup(self.nothing_stays)

    def nothing_stays(self):
        """No child of a test is there after it."""
        end = time.monotonic() + LIMIT
        while any(alive(run["pid"]) for run in self.runs()):
            self.assertLess(time.monotonic(), end, "a stand-in stays")
            time.sleep(0.01)

    def runs(self):
        try:
            with open(self.log, encoding="utf-8") as f:
                return [json.loads(line) for line in f if line.endswith("\n")]
        except FileNotFoundError:
            return []

    def screen(self, *args, **kw):
        s = super().screen(*args, **kw)

        def start(entry, folder, line, saved):
            self.saved.append(saved)
            command = [sys.executable, "-I", STAND_IN, self.path("served"), self.log]
            if self.steps:
                command += ["ask=" + ",".join(self.steps), "takes=" + self.takes,
                            "notes=" + self.noted]
            return s.app.sites.remote.terminal_with(
                command + ["--"], entry, folder, line, helper=self.helper, version=self.version,
                saved=saved)
        s.app.remote_shells.start = start
        return s

    def on_site(self):
        s = self.connected(self.screen())
        self.addCleanup(s.app.remote_shells.clear)
        return s

    def typed(self, s, said):
        s.play(self.line(s, said))
        return s

    def see(self, s, said):
        """Wait until ``said`` is on the screen; no message covers it."""
        def there():
            del s.app._toasts[:]
            return s.frames[-1].find(said) is not None
        s.until(there)

    def over(self, s):
        """Wait until the program behind the panels has ended."""
        s.until(lambda: s.app.remote_shells.runner.over)

    def run_command(self, s, name):
        cmd = s.app.commands[name]
        s.app.post(cmd.run, s.app, s.app.front if isinstance(cmd.scope, type) else s.pane)


class Lines(RemoteCase):
    def test_a_line_runs_there_and_its_output_is_behind_the_panels(self):
        s = self.on_site()
        self.assertIsNone(s.app.command_line.why())
        s.play()
        self.assertIsNotNone(s.frames[-1].find("box:/>"))
        s.play(s.to("sub"), "ENTER")
        said = "echo \"$HOME\" 'a b' !x `y` ; ls | wc"
        self.typed(s, said)
        self.see(s, "ran %s in /sub" % said)
        self.over(s)
        run = self.runs()[0]
        self.assertTrue(run["tty"])
        self.assertEqual(run["args"], core.ssh_exec_args("HOST", "/sub", said))
        self.assertEqual(run["env"], [])
        self.assertIsNone(s.app.console.term)           # no shell of this machine for it
        self.assertEqual(s.app.command_line.value, "")
        # Ctrl+O hides it and shows it again; Enter takes it away
        s.play("CTRL_O")
        self.assertIs(s.app.front, s.app.panels)
        s.play("CTRL_O")
        self.see(s, "ran ")
        s.play("ENTER")
        self.assertIs(s.app.front, s.app.panels)
        self.assertIsNone(s.app.remote_shells.runner)
        self.assertEqual(s.left.location, "sftp:box/sub")
        self.assertEqual(s.app.sites.remote.core.ssh_ask_question(s.app.engine, 1), (False, None))

    def test_a_plain_cd_moves_the_panel_and_runs_nothing(self):
        self.folder(os.path.join("served", "sub", "a b"))
        self.folder(os.path.join("served", "sub", "~"))
        self.folder(os.path.join("served", "sub", "~", "x"))
        s = self.on_site()
        for said, at in (("cd sub", "sub"), ("cd ..", ""), ("cd -", "sub"), ("cd 'a b'", "sub/a b"),
                         ("cd", ""), ("cd sub/a\\ b/../a\\ b", "sub/a b"), ("cd ~", ""),
                         ("cd ~//sub", "sub"), ("cd ~//", ""), ("cd ~/sub", "sub"), ('cd "~/x"', "sub/~/x"), ("cd /sub/", "sub")):
            with self.subTest(said=said):
                self.typed(s, said)
                s.until(lambda: s.left.location == "sftp:box/" + at and s.left.move is None)
                self.assertEqual(s.app.command_line.value, "")
        # a folder that is not there is a message, as with any other
        self.typed(s, "cd none")
        s.until(lambda: s.left.move is None)
        self.assertEqual(s.left.location, "sftp:box/sub")
        self.assertIsNone(s.app.remote_shells.runner)
        self.assertEqual(self.runs(), [])
        # what only the shell there can read goes to it
        self.typed(s, "cd $HOME; pwd")
        self.see(s, "ran cd $HOME; pwd in /sub")
        self.over(s)

    def test_a_cd_on_a_site_names_a_folder_there_and_nothing_else(self):
        for said, goes in (("cd", ""), ("cd -", "-"), ("cd\t..", ".."), ("cd -- -x", "-x"),
                           ("cd ~/a", "~/a"), ("cd '~/a'", "./~/a"), ("cd it\\'s", "it's"),
                           ("cd a b", None), ("cd -P a", None), ("cd ~me", None), ("cd *", None),
                           ("cd a; ls", None), ("cd a && ls", None), ("cd `a`", None),
                           ("cdx", None), ("ls", None), ("cd ''", None),
                           ("cd ~//x", "~/x"), ("cd ~//", ""), ("cd ~/", ""), ("cd ~/ x", None),
                           ("cd ~// x", None), ("cd ~/\\ x", "~/ x"), ("cd ~/'/x'", "~/x")):
            self.assertEqual(shell.site_cd(said), goes, said)
        s = self.on_site()
        for said in ("cd sftp:other/sub", "cd 'zip:sftp:box/a.zip!/'", "cd 'C:\\'"):
            asked_for = []
            with mock.patch.object(s.left, "go", lambda at, **_kw: asked_for.append(at)):
                self.typed(s, said)
            self.assertEqual([places.site_of(core, at) for at in asked_for], ["box"], said)
            self.assertTrue(asked_for[0].startswith("sftp:box/"), said)

    def test_a_terminal_whose_emulator_failed_has_ended(self):
        self.helper, self.version = engine.helper_path(), (9, 9)
        s = self.on_site()
        self.typed(s, "hold")
        self.see(s, "holding")
        runner, pid = s.app.remote_shells.runner, self.runs()[0]["pid"]
        ask, sessions = runner.ask, s.app.sites.remote
        self.assertTrue(sessions.ask_question(ask)[0])
        # what a failed emulator does (``_pane_failed``): it closes, and tells nobody
        s.app.post(runner.term.close)
        self.over(s)
        self.assertFalse(alive(pid))
        s.until(lambda: not sessions.ask_question(ask)[0])
        self.assertIsNone(runner.ask)
        self.assertFalse(sessions.ask_end(ask))         # the channel has gone
        s.play("ENTER")
        self.typed(s, "id")
        self.see(s, "ran id in /")
        self.over(s)

    def test_an_ssh_with_rules_of_its_own_is_said(self):
        s = self.on_site()

        def start(*_said):
            raise programs.NoProgram("C:\\tools\\ssh.exe", "own_rules")
        s.app.remote_shells.start = start
        s.play(self.line(s, "ls"), asked(s), s.shot, "ENTER")
        self.assertIsNotNone(s.shots[-1].find("MSYS2"))
        self.assertIsNotNone(s.shots[-1].find("C:\\tools\\ssh.exe"))
        s.until(lambda: s.app.command_line.value == "ls")
        self.assertIsNone(s.app.remote_shells.runner)

    def test_the_panel_reads_its_folder_again(self):
        s = self.on_site()
        self.typed(s, "touch new.txt")
        self.over(s)
        s.until(lambda: "new.txt" in s.names(s.left))
        self.typed(s, "fail")                           # its window was in front: these are its keys
        s.play("ENTER")
        self.typed(s, "fail")
        self.over(s)
        self.assertIn(text.t("remote.ended", site="box", code=3), self.said(s))

    def test_one_line_at_a_time_and_the_question_before_the_end(self):
        s = self.on_site()
        self.typed(s, "hold")
        self.see(s, "holding")
        first = self.runs()[0]["pid"]
        s.play("CTRL_O")
        self.typed(s, "second")
        self.assertEqual(s.app.command_line.value, "second")
        self.assertIn(text.t("remote.busy", site="box", key="Ctrl+O"), self.said(s))
        # the user wants to leave ConNAV: No is the first answer
        self.assertEqual(len(self.runs()), 1)
        s.play("ESCAPE", "F10", asked(s), s.shot, "ESCAPE")
        self.assertTrue(alive(first))
        # "Disconnect" ends it too, after a question
        self.run_command(s, "sftp.disconnect")
        s.play(asked(s), s.shot, "ENTER")
        self.assertIsNotNone(s.shots[-1].find(text.t("shell.leave.title")))
        self.assertFalse(s.left.held)
        self.run_command(s, "sftp.disconnect")
        s.play(asked(s), "LEFT", "ENTER")
        s.until(lambda: s.left.held)
        s.until(lambda: not alive(first))
        self.assertIsNone(s.app.remote_shells.runner)

    def test_leaving_the_site_ends_it_or_goes_back(self):
        s = self.on_site()
        self.typed(s, "hold")
        self.see(s, "holding")
        pid = self.runs()[0]["pid"]
        s.play("CTRL_O")
        s.left.go(self.loc("a"))
        s.until(lambda: s.left.location == self.loc("a"))
        # the first answer goes back, and it runs on
        s.play(asked(s), s.shot, "ENTER")
        self.assertIsNotNone(s.shots[-1].find(text.t("remote.left.title")))
        s.until(lambda: s.left.location == "sftp:box/")
        self.assertTrue(alive(pid))
        s.left.go(self.loc("a"))
        s.until(lambda: s.left.location == self.loc("a"))
        s.play(asked(s), "RIGHT", "ENTER")
        s.until(lambda: not alive(pid))
        self.assertIsNone(s.app.remote_shells.runner)
        self.assertEqual(s.left.location, self.loc("a"))

    def test_the_end_of_connav_ends_it(self):
        s = self.on_site()
        self.typed(s, "hold")
        self.see(s, "holding")
        pid = self.runs()[0]["pid"]
        s.app.close()
        end = time.monotonic() + LIMIT
        while alive(pid):
            self.assertLess(time.monotonic(), end)
            time.sleep(0.01)

    def test_a_site_without_a_shell_takes_no_command(self):
        with mock.patch.dict(places.CAN, sftp=frozenset(("site",))):
            s = self.on_site()
            s.play(*"ls")
            self.assertEqual(s.app.command_line.value, "")
            self.assertEqual(s.app.command_line.why(), "line.site")
            s.play()
            self.assertIsNotNone(s.frames[-1].find(text.t("line.site")))
            s.play("SHIFT_F11")
            self.assertIsNone(s.app.remote_shells.runner)
            self.assertFalse(s.app.remote_shells.run("ls", s.left))
        self.assertEqual(self.runs(), [])

    def test_names_for_the_local_shell_stay_out_of_the_line(self):
        s = self.on_site()
        s.play(s.to("a.txt"), "CTRL_P", "CTRL_F", "CTRL_[")
        self.assertEqual(s.app.command_line.value, "")
        s.play("TAB")
        self.assertEqual(s.pane, s.right)
        s.play("TAB", "CTRL_]")                         # the folder of the other panel
        self.assertEqual(s.app.command_line.value, "")
        # and what goes into no command is refused before anything starts
        s.app.command_line.set("a\nb")
        s.play("ENTER")
        s.until(lambda: s.app.remote_shells.runner is None)
        self.assertEqual(self.runs(), [])


class Shells(RemoteCase):
    def test_a_shell_behind_the_panels(self):
        s = self.on_site()
        s.play("SHIFT_F11")
        self.see(s, "shell in /")
        self.assertEqual(self.runs()[0]["args"], core.ssh_shell_args("HOST", "/"))
        s.play(*"hello", "ENTER")
        self.see(s, "got hello")
        s.play(*"exit", "ENTER")
        self.over(s)
        s.play("ESCAPE")
        self.assertIs(s.app.front, s.app.panels)

    def test_a_shell_in_a_window_of_the_desk(self):
        s = self.on_site()
        s.play("ALT_F9", "SHIFT_F11")
        self.see(s, "shell in /")
        win = s.app.front
        self.assertIsInstance(win, RemoteSession)
        self.assertIsNone(s.app.remote_shells.runner)   # the place behind the panels is free
        pid = self.runs()[0]["pid"]
        # a layout does not have it: nothing connects by itself
        self.assertNotIn("session", [w["kind"] for w in s.app.desk_mode.layout()["windows"].values()])
        s.app.post(win.close)
        s.play(asked(s), "ESCAPE")
        self.assertTrue(alive(pid))
        s.app.post(win.close)
        s.play(asked(s), "LEFT", "ENTER")
        self.assertIsNone(s.app.desk_mode.window_of(win))
        s.until(lambda: not alive(pid))


class Asked(RemoteCase):
    """What ssh asks for a terminal."""

    USER = "me"
    WORD = "copper-kettle-7"

    def setUp(self):
        super().setUp()
        self.helper, self.version = engine.helper_path(), (9, 9)
        self.data(self.WORD.encode(), "takes")

    def notes(self):
        return self.read("notes").decode().splitlines() if self.there("notes") else []

    def test_a_saved_password_is_given_and_the_channel_goes_at_the_end(self):
        s = self.on_site()
        store = secret_store.SecretStore(s.app.engine)
        store.create("walnut-harbour-master")
        store.put("ssh-password:me@host", self.WORD)
        self.steps = ("password",)
        self.typed(s, "id")
        self.see(s, "ran id in /")
        self.over(s)
        self.assertEqual(self.notes(), ["asked password right"])
        run = self.runs()[0]
        self.assertEqual(run["env"], ["CONNAV_ASKPASS_CHANNEL", "CONNAV_ASKPASS_TOKEN",
                                      "SSH_ASKPASS", "SSH_ASKPASS_REQUIRE"])
        self.assertNotIn(self.WORD, json.dumps(run))

    def wrong_once(self, s, saved):
        """The store has ``saved``; a line gets it, and the server says no."""
        store = secret_store.SecretStore(s.app.engine)
        store.create("walnut-harbour-master")
        store.put("ssh-password:me@host", saved)
        self.steps = ("password",)
        self.typed(s, "one")
        self.over(s)
        self.assertEqual(self.notes(), ["asked password wrong"])
        self.assertIn(text.t("remote.password", site="box"), self.said(s))
        return store

    def with_password(self, s, line, word):
        """Run ``line`` and type ``word`` when it is asked for."""
        s.patient = False
        try:
            s.play("ENTER", self.line(s, line), shows(s, "me@host's password:"), *word, "ENTER",
                   s.when(lambda: s.app.remote_shells.runner.over))
        finally:
            s.patient = True

    def test_a_saved_password_that_was_not_taken_is_given_once(self):
        s = self.on_site()
        store = self.wrong_once(s, "amber-thimble-3")
        # the next one is the user's, and the right one there does not make the
        # saved one right
        self.with_password(s, "two", self.WORD)
        self.see(s, "ran two in /")
        self.with_password(s, "three", self.WORD)
        self.see(s, "ran three in /")
        # the user types what is saved, and it works: it may be given again
        store.put("ssh-password:me@host", self.WORD)
        self.with_password(s, "four", self.WORD)
        self.see(s, "ran four in /")
        s.play("ENTER")
        self.typed(s, "five")
        self.see(s, "ran five in /")
        self.over(s)
        self.assertEqual(self.saved, [True, False, False, False, True])
        self.assertEqual(self.notes(), ["asked password wrong"] + ["asked password right"] * 4)

    def test_connecting_anew_gives_the_saved_password_again(self):
        s = self.on_site()
        self.wrong_once(s, "amber-thimble-3")
        s.play("ENTER")
        self.run_command(s, "sftp.disconnect")
        s.until(lambda: s.left.held)
        self.connected(s)
        self.typed(s, "two")
        self.over(s)
        self.assertEqual(self.saved, [True, True])
        # connected with a typed password after the saved one was not taken
        s.app.remote_shells.connected("box", True)
        self.steps = ()
        s.play("ENTER")
        self.typed(s, "three")
        self.over(s)
        self.assertEqual(self.saved, [True, True, False])

    def test_the_title_says_what_asks(self):
        s = self.on_site()
        self.steps = ("hostkey",)
        s.patient = False
        try:
            s.play(self.line(s, "id"), shows(s, "(yes/no/[fingerprint])?"), s.shot, "ENTER",
                   s.when(lambda: s.app.remote_shells.runner.over))
            s.play("ENTER", "SHIFT_F11", shows(s, "(yes/no/[fingerprint])?"), s.shot, "ENTER",
                   s.when(lambda: s.app.remote_shells.runner.over))
        finally:
            s.patient = True
        for shot, title in zip(s.shots, ("remote.line.title", "remote.title")):
            self.assertIsNotNone(shot.find(text.t(title, site="box")))
            # (the key bar names the site that is connected, in the last row)
            found = shot.find(text.t("sftp.title", site="box"))
            self.assertTrue(found is None or found[1] == self.SIZE[1] - 1, found)

    def test_the_key_of_a_host_is_a_dialog_and_no_ends_it(self):
        s = self.on_site()
        self.steps = ("hostkey",)
        s.patient = False
        try:
            s.play(self.line(s, "id"), shows(s, "(yes/no/[fingerprint])?"), s.shot, "ENTER",
                   s.when(lambda: s.app.remote_shells.runner.over))
        finally:
            s.patient = True
        self.assertIsNotNone(s.shots[0].find("\u25ba %s \u25c4" % text.t("sftp.ask.no")))
        self.assertEqual(self.notes(), ["asked hostkey no"])
        self.see(s, "Host key verification failed.")
        s.play("ENTER")
        # the user's yes
        s.patient = False
        try:
            s.play(self.line(s, "id"), shows(s, "(yes/no/[fingerprint])?"), "LEFT", "ENTER",
                   s.when(lambda: s.app.remote_shells.runner.over))
        finally:
            s.patient = True
        self.see(s, "ran id in /")

    def test_cancel_ends_the_ssh_before_it_hears_of_it(self):
        s = self.on_site()
        self.steps = ("code", "code")
        shells = s.app.remote_shells
        s.patient = False
        try:
            s.play(self.line(s, "id"), shows(s, "Verification code:"), s.shot, "ESCAPE",
                   s.when(lambda: shells.runner is None and not shells._ending))
            self.assertIsNone(s.shots[0].find(text.t("sftp.ask.save")))
            # in a window of the desk
            s.play("ALT_F9", "SHIFT_F11", shows(s, "Verification code:"), "ESCAPE",
                   s.when(lambda: not shells._runners and not shells._ending))
        finally:
            s.patient = True
        self.nothing_stays()
        self.assertEqual(len(self.runs()), 2)
        self.assertFalse([win for win in s.app.desk.wins if getattr(win.child, "runner", None)])
        # ssh sends an empty answer for a helper that gave none: both got nothing
        self.assertEqual(self.notes(), [])


class Reads(SiteCase):
    """The calls of ``core.remote``."""

    def test_an_ssh_that_cannot_ask_gets_none_of_the_variables(self):
        sessions = remote.Remote(self.engine)
        entry = remote.Site("HOST", user="me", port=22)
        got = sessions.terminal_with([sys.executable], entry, "/srv", "ls")
        self.assertEqual(got.argv, [sys.executable] + core.ssh_exec_args("HOST", "/srv", "ls",
                                                                         user="me", port=22))
        self.assertNotIn("NumberOfPasswordPrompts=1", got.argv)
        self.assertIsNone(got.ask)
        self.assertEqual(got.env, {"SSH_ASKPASS": None, "SSH_ASKPASS_REQUIRE": None,
                                   "SSH_ASKPASS_PROMPT": None})

    def test_a_question_and_its_answer(self):
        sessions = remote.Remote(self.engine)
        entry = remote.Site("HOST", user="me")
        got = sessions.terminal_with([sys.executable], entry, "/", None,
                                     helper=engine.helper_path(), version=(9, 9))
        self.assertIn("NumberOfPasswordPrompts=1", got.argv)
        env = {k: v for k, v in dict(os.environ, **got.env).items() if v is not None}
        child = subprocess.Popen([got.env["SSH_ASKPASS"], "Verification code: "], env=env,
                                 stdin=subprocess.DEVNULL, stdout=subprocess.PIPE)
        try:
            listens, question = True, None
            while listens and question is None:
                listens, question = sessions.ask_question(got.ask, wait=1.0)
            self.assertEqual((question.kind, question.text.strip(), question.save),
                             ("other", "Verification code:", False))
            self.assertTrue(sessions.ask_answer(got.ask, question.id, "123"))
            self.assertEqual(child.communicate(timeout=LIMIT)[0].strip(), b"123")
        finally:
            child.kill()
            child.wait()
        sessions.ask_hang_up(got.ask)
        self.assertEqual(sessions.ask_question(got.ask), (False, None))
        self.assertTrue(sessions.ask_end(got.ask))
        self.assertFalse(sessions.ask_end(got.ask))

    @unittest.skipIf(WINDOWS, "no sh")
    def test_the_real_shells_of_this_machine_read_the_line(self):
        """The whole line, as a login shell gets it: ``<shell> -c <line>``."""
        shells = [path for path in ("/bin/sh", "/bin/bash", "/bin/dash", "/bin/zsh", "/bin/ksh",
                                    "/bin/tcsh", "/bin/csh", "/usr/bin/fish")
                  if os.path.exists(path)]
        self.assertIn("/bin/sh", shells)
        names = ["it's", "a\\'; touch HERE; '", "$HOME", "`touch HERE`", "a!b!!", "~", "*", "-rf",
                 "a b\tc", "\"q\"", "end\\", "'", "a; touch HERE", "x\x1b[31m"]
        self.folder("home")
        typed = "printf '%s|' \"$PWD\" 'a\\b' \"it's\" \\! ; echo \"$0\" | wc -l"
        for shell in shells:
            env = {"PATH": "/usr/bin:/bin", "HOME": self.path("home"), "SHELL": "/bin/sh",
                   "HISTFILE": "/dev/null"}
            for name in names:
                folder = os.path.join(self.path("real"), name)
                os.makedirs(folder, exist_ok=True)
                line = core.ssh_exec_args("HOST", folder, typed)[-1]
                got = subprocess.run([shell, "-c", line], env=env, cwd="/", stdin=subprocess.DEVNULL,
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=LIMIT)
                self.assertEqual(got.stdout.decode().split("\n")[0].strip(),
                                 "%s|a\\b|it's|!|1" % folder, (shell, name))
                # and a folder that is not there runs nothing of the line
                line = core.ssh_exec_args("HOST", folder + "/none", "true; touch HERE")[-1]
                got = subprocess.run([shell, "-c", line], env=env, cwd=self.path("real"),
                                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL, timeout=LIMIT)
                self.assertNotEqual(got.returncode, 0)
            self.assertFalse(any("HERE" in files for _at, _dirs, files in
                                 os.walk(self.path("real"))), shell)


if __name__ == "__main__":
    unittest.main()
