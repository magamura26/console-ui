"""Where a shell or a program is started: the way to the folder is looked at
right before the start, so a link that was made since the panel went there is
not gone through. The shells of these tests never run: the terminal is one
that notes the folder it was given."""
import ast
import glob
import os
import sys
import threading
import unittest
from unittest import mock

import connav_support as support
import test_save_ways
from screen_support import core
from test_no_files import modules
from test_trust import called, nodes

from apps.connav import text
from apps.connav.core import places, programs, shells, state
from apps.connav.features import _console, deskmode
from apps.connav.ui.shellview import WaitingView


class Starts(test_save_ways.Case):
    def setUp(self):
        super().setUp()
        self.home = self.folder("home")
        support.own_home(self, self.home)
        os.makedirs(self.path("a", "in", "sub"))
        os.makedirs(self.path("far", "sub"))
        self.given = given = []         # the folders the system got

        def terminal(*_args, cwd=None, **_kw):
            given.append(cwd)
            raise OSError("no terminal in this test")
        patch = mock.patch.object(
            _console, "ShellTerminal" if support.WINDOWS else "LocalTerminal", terminal)
        patch.start()
        self.addCleanup(patch.stop)

    def there(self, *more, desk=False):
        """A screen with the panel in a/in or below."""
        s = self.screen(desk=desk)
        s.play(lambda s: s.left.go(self.loc("a", "in", *more)))
        self.assertEqual((s.left.location, s.left.away), (self.loc("a", "in", *more), ()))
        return s

    def ways(self):
        """What starts a shell for the panel."""
        return (("console", lambda s: s.app.console.start(s.left)),
                ("window", lambda s: deskmode.open_session(s.app, s.left)))

    def start(self, s, way):
        del self.given[:]
        s.app._toasts.clear()
        s.play(way)
        said = self.said(s)
        return self.given[:], " ".join(said)

    def test_it_starts_in_the_folder_of_the_panel(self):
        self.counting()
        for name, way in self.ways():
            with self.subTest(name):
                given, _said = self.start(self.there(), way)
                self.assertEqual(given, [self.path("a", "in"), self.home])      # it did not start there
                self.assertIs(type(given[0]), places.Here)

    def test_a_link_that_was_made_anew(self):
        eng = self.counting()
        screens = [(name, way, self.there(*more)) for name, way in self.ways()
                   for more in ((), ("sub",))]
        self.away(eng, "a", "in")
        for name, way, s in screens:
            with self.subTest(name, at=s.left.location):
                self.assertEqual(s.left.away, ())
                given, said = self.start(s, way)
                self.assertEqual(given, [self.home])
                self.assertIn(text.t("shell.home", why="")[:30], said)

    def test_a_panel_that_says_so_gives_its_folder_to_nothing(self):
        eng = self.counting()
        s = self.there()
        self.away(eng, "a", "in")
        s.play("CTRL_R", "ESCAPE")
        self.assertTrue(s.left.held)
        for name, way in self.ways():
            with self.subTest(name):
                self.assertEqual(self.start(s, way)[0], [self.home])
        # and not when the walk would find nothing
        eng.away.clear()
        for name, way in self.ways():
            with self.subTest(name):
                self.assertEqual(self.start(s, way)[0], [self.home])

    def test_an_answer_that_is_not_here(self):
        """A walk that gave up, an error, and a disk that does not answer."""
        eng = self.counting()
        s = self.there()
        gate = threading.Event()
        self.addCleanup(gate.set)

        def broken(*_args, **_kw):
            raise core.EngineError("io", 5, self.loc("a", "in"), "", "io")
        for what, answer in (("gave up", lambda *_a, **_kw: "unknown"), ("error", broken),
                             ("silent", lambda *_a, **_kw: gate.wait(support.LIMIT) and None)):
            for name, way in self.ways():
                with self.subTest(what, way=name), mock.patch.object(places, "PATIENCE", 0.1), \
                        mock.patch.object(eng, "away_reason", answer):
                    self.assertEqual(self.start(s, way)[0], [self.home])

    def test_a_folder_that_is_gone(self):
        self.counting()
        s = self.there("sub")
        os.rmdir(self.path("a", "in", "sub"))
        given, said = self.start(s, self.ways()[0][1])
        self.assertEqual(given, [self.home])
        self.assertIn(text.error("not-found"), said)

    def test_the_look_is_no_work_of_the_loop(self):
        eng = self.counting()
        s = self.there()
        del eng.walks[:]
        for _name, way in self.ways():
            self.start(s, way)
        self.assertEqual(len(eng.walks), 2)
        self.assertNotIn(threading.current_thread(), eng.walks)

    def test_a_command_goes_through_no_new_link(self):
        eng = self.counting()
        s = self.there()
        self.away(eng, "a", "in")
        frame = s.play(*"echo x", "ENTER")
        self.assertEqual(self.given, [])
        self.assertIsNone(s.app.console._line)
        self.assertEqual(s.app.command_line.value, "echo x")
        self.assertTrue(s.left.held)
        self.assertIsNotNone(frame.find("The way to this folder has changed"), frame.text())

    def test_who_gets_what_was_typed_for_a_folder(self):
        """A shell in that folder and no other: one that starts in the home
        folder, because the look said no or the system did, gets nothing."""
        eng = self.counting()
        for how in ("there", "refused", "falls back", "no folder"):
            for name in ("console", "window"):
                with self.subTest(how, way=name):
                    eng.gate.set()
                    # no screen begins with the windows of the one before
                    for kept in glob.glob(os.path.join(state.state_dir(), "*.json")):
                        os.remove(kept)
                    s = self.there(desk=name == "window")
                    got, folder = [], self.path("a", "in")
                    app, pane = s.app, None if how == "no folder" else s.left

                    def begin(runner, at, ended, how=how, got=got):
                        """``Runner.begin`` with a terminal that runs nothing."""
                        if at is None or how == "falls back":
                            at = self.home
                        runner._went = str(at)
                        runner.term = mock.Mock(running=True, reaped=True)
                        runner.term.view = WaitingView(got.append)
                        return True
                    eng.gate.clear()
                    s.patient = False
                    with mock.patch.object(_console.Runner, "begin", begin), \
                            mock.patch.object(_console.Runner, "state", "busy"), \
                            mock.patch.object(_console.Runner, "cwd", None):
                        s.play(lambda s: app.console.open(pane) if name == "console" else
                               deskmode.open_session(app, pane))
                        s.play("x", "F8", ("PASTE", "y"))
                        if how == "no folder":      # there is nothing to look at
                            wins = [app.console] if name == "console" else [
                                w.child.runner for w in app.desk.wins if hasattr(w.child, "runner")]
                            self.assertEqual([win._went for win in wins], [self.home])
                        else:
                            self.assertEqual(got, [])
                        if how == "refused":
                            eng.away.add(self.loc("a", "in"))
                        app._toasts.clear()
                        eng.gate.set()
                        s.until(lambda: not app.working)
                        s.play()
                        gets = how in ("there", "no folder")
                        self.assertEqual(got, ["x", "F8", ("PASTE", "y")] if gets else [])
                        self.assertEqual(text.t("shell.dropped.home") in self.said(s), not gets)
                        self.assertIsNone(app.overlay)
                        if name == "window":
                            win, = [w.child for w in app.desk.wins if hasattr(w.child, "runner")]
                            self.assertEqual(win.folder, core.loc_local(
                                folder if how == "there" else self.home))
                            app.desk_mode.remove(win)
                        else:
                            app.console.end()
                    if how == "refused":
                        eng.away.clear()

    def test_a_program_that_was_asked_for_no_folder(self):
        """It starts at home, as it was asked to, and gets what was typed while
        it was looked up."""
        eng, got, gate = self.counting(), [], threading.Event()
        self.addCleanup(gate.set)
        s = self.screen(desk=True)

        def begin(runner, _at, _ended):
            runner._went = self.home
            runner.term = mock.Mock(running=True, reaped=True)
            runner.term.view = WaitingView(got.append)
            return True
        s.patient = False
        with mock.patch.object(programs, "check", lambda *_a: gate.wait(support.LIMIT) and None), \
                mock.patch.object(_console.Runner, "begin", begin), \
                mock.patch.object(_console.Runner, "state", "busy"), \
                mock.patch.object(_console.Runner, "cwd", None):
            s.play(lambda s: deskmode.open_session(s.app, None, [sys.executable], "main"), "x", "F8")
            self.assertEqual(got, [])
            gate.set()
            s.until(lambda: not s.app.working)
            s.play()
            self.assertEqual(got, ["x", "F8"])
            self.assertNotIn(text.t("shell.dropped.home"), self.said(s))
            win, = [w.child for w in s.app.desk.wins if hasattr(w.child, "runner")]
            s.app.desk_mode.remove(win)
        self.assertEqual(eng.walks, [])

    def test_a_shell_that_is_ended_before_it_began(self):
        """The command comes back to its line, and no shell starts after."""
        eng = self.counting()
        s = self.there()
        eng.gate.clear()
        s.patient = False
        s.play(*"echo x", "ENTER")
        self.assertIsNotNone(s.app.console._line)
        self.assertEqual(s.app.command_line.value, "")
        s.app.console.end()
        self.assertIsNone(s.app.console._line)
        eng.gate.set()
        s.patient = True
        s.play()
        self.assertEqual((self.given, s.app.command_line.value), ([], "echo x"))

    def test_two_that_wait_for_one_start(self):
        """Both hear how it ended, also when it is ended before it began."""
        eng = self.counting()
        for end in (False, True):
            with self.subTest(end=end):
                s, heard = self.there(), []
                del self.given[:]
                eng.gate.clear()
                s.patient = False
                for name in "ab":
                    s.play(lambda s, name=name: s.app.console.start(
                        s.left, lambda: heard.append(name), lambda: heard.append("no " + name)))
                self.assertEqual((heard, self.given), ([], []))
                if end:
                    s.app.console.end()
                    self.assertEqual(heard, ["no a", "no b"])
                eng.gate.set()
                s.patient = True
                s.play()
                self.assertEqual(heard, ["no a", "no b"])       # this terminal never starts
                self.assertEqual(len(self.given), 0 if end else 2)

    def test_a_window_of_a_stored_desk(self):
        eng = self.counting()
        s = self.there()
        kept = {"folder": self.loc("a", "in")}
        self.assertEqual(deskmode.look_session(s.app, kept), (self.path("a", "in"), self.loc("a", "in")))
        real = places.stored

        def stored(*args):              # the link is made after the first look
            found = real(*args)
            self.away(eng, "a", "in")
            return found
        with mock.patch.object(places, "stored", stored):
            self.assertIsNone(deskmode.look_session(s.app, kept))

    def test_the_output_of_a_command_for_a_temporary_panel(self):
        eng = self.counting()
        s = self.there()
        self.away(eng, "a", "in")
        with mock.patch.object(programs.subprocess, "Popen", side_effect=AssertionError) as started:
            s.play(lambda s: s.app.temp.prefix(s.app, s.left, "5<anything"), "ESCAPE")
        started.assert_not_called()
        self.assertTrue(s.left.held)
        self.assertEqual(len(s.app.temp.panels.rows(5)), 0)

    def test_only_a_folder_that_was_looked_at_is_taken(self):
        s = self.there()
        self.assertRaises(TypeError, s.app.console.begin, self.path("a"), None)
        self.assertRaises(TypeError, programs.output, shells.here(), "x", self.path("a"), 1, 1, bool)
        self.assertEqual(self.given, [])

    def test_the_look_itself(self):
        """What the panel has a yes for is passed, and nothing else; a disk
        that says nothing is no place to start in."""
        eng = self.counting()
        at, here = self.loc("a", "in"), self.path("a", "in")
        self.assertEqual(places.start_in(eng, core, at), (here, None))
        self.away(eng, "a", "in")
        held = ((at, eng.texts.get(at, eng.HELD)),)
        self.assertEqual(places.start_in(eng, core, at), (None, "network-link"))
        self.assertEqual(places.start_in(eng, core, at, ()), (None, "network-link"))
        self.assertEqual(places.start_in(eng, core, at, held), (here, None))
        eng.gate.clear()
        with mock.patch.object(places, "PATIENCE", 0.1):
            self.assertEqual(places.reach(eng, core, at, held), "timed-out")
            self.assertEqual(places.start_in(eng, core, at, held), (None, "timed-out"))
        eng.gate.set()

    def test_a_program_that_is_swapped_after_it_was_found(self):
        eng = self.counting()
        s = self.there()
        self.data(b"", "a", "in", "prog.exe")
        os.chmod(self.path("a", "in", "prog.exe"), 0o755)
        prog = self.path("a", "in", "prog.exe")
        programs.check(eng, prog)
        self.away(eng, "a", "in")
        self.assertRaises(programs.NoProgram, programs.check, eng, prog)
        out = s.app.outside
        with mock.patch.object(programs, "start", side_effect=AssertionError) as start, \
                mock.patch.object(programs, "answer", side_effect=AssertionError) as answer, \
                mock.patch.object(s.app, "run_external", side_effect=AssertionError) as run:
            for begin in (out._detached, out._soon):
                s.app._toasts.clear()
                s.play(lambda s: begin(self.loc("a", "one.txt"), self.loc("a", "one.txt"), None, [prog], ()))
                self.assertIn(text.t("outside.missing", name=prog)[:20], " ".join(self.said(s)))
            with mock.patch.object(programs, "find", return_value=prog):
                # (it is asked for its sessions before a name is: not this one)
                s.app._toasts.clear()
                s.play(lambda s: s.app.post(s.app.run_action, "desk.conmux"))
                if not support.WINDOWS:
                    self.assertIn(text.t("outside.missing", name=prog)[:20], " ".join(self.said(s)))
                self.assertIsNone(s.app.overlay)
            s.app._toasts.clear()
            s.play(lambda s: deskmode.open_session(s.app, s.right, [prog, "attach"], "main"))
            self.assertIn(text.t("outside.missing", name=prog)[:20], " ".join(self.said(s)))
        start.assert_not_called()
        answer.assert_not_called()
        run.assert_not_called()
        self.assertEqual(self.given, [])


    # ---- the answers nobody has seen yet ------------------------------------------------
    #: Codes of the engine and of ConNAV that are no "it is not there", and one
    #: that does not exist.
    CODES = ("network-link", "unreadable-link", "timed-out", "permission", "io", "unsupported",
             "too-many-links", "subsystem-link", "away-junction", "invalid-name", "never-seen")

    def broken(self, eng, at, code):
        """The engine answers ``code`` for the folder ``at``."""
        real = eng.stat

        def stat(location, follow=False, *, away=()):
            if location == at:
                raise core.EngineError(code, 0, at, "", code)
            return real(location, follow, away=away)
        return mock.patch.object(eng, "stat", stat)

    def test_every_other_answer_is_a_no(self):
        """Whoever has a folder looked at goes on after "it is there", and no
        code is that one, known or not."""
        eng, at = self.counting(), self.loc("a", "in")
        kept = {"folder": at}
        for code in self.CODES:
            with self.subTest(code), mock.patch.object(programs.subprocess, "Popen",
                                                       side_effect=AssertionError) as started:
                s, other, told = self.there(), self.there(), []
                for pane in (s.left, other.left):
                    pane.refused = lambda code, real=pane.refused, told=told: (told.append(code), real(code))
                with self.broken(eng, at, code):
                    self.assertEqual(places.reach(eng, core, at, ()), code)
                    self.assertEqual(places.folder_at(eng, core, at, ()), (code, None))
                    self.assertEqual(places.stands(eng, core, at, (), (1, 1), self.path("a", "in")), code)
                    self.assertEqual(places.start_in(eng, core, at), (None, code))
                    self.assertIsNone(deskmode.look_session(s.app, kept))
                    # a command: nothing is started for it, and the line has it again
                    del self.given[:]
                    s.app._toasts.clear()
                    line = []
                    s.play(*"echo x", "ENTER", lambda s, line=line: line.append(s.app.command_line.value),
                           "ESCAPE")            # the question about a link
                    self.assertEqual((self.given, line), ([], ["echo x"]))
                    self.assertIsNone(s.app.console._line)
                    self.assertEqual(told, [code])
                    self.assertIn(text.error(code)[:20], " ".join(self.said(s)))
                    s.app.command_line.set("")
                    # a command for a temporary panel
                    other.play(lambda s: s.app.temp.prefix(s.app, s.left, "5<anything"), "ESCAPE")
                    self.assertEqual(told, [code] * 2)
                    # a shell starts in the home folder
                    for _name, way in self.ways():
                        self.assertEqual(self.start(s, way)[0], [self.home])
                started.assert_not_called()

    def test_a_folder_that_is_not_there_is_for_the_shell_to_say(self):
        eng = self.counting()
        for code in places.GONE:
            with self.subTest(code):
                s = self.there()
                del self.given[:]
                with self.broken(eng, self.loc("a", "in"), code):
                    s.play(*"echo x", "ENTER")
                self.assertEqual(self.given, [self.home])

    # ---- a path that Windows reads as another one ------------------------------------------
    def made(self, *parts):
        """A folder with a name that the engine makes for nobody: in the form
        in which Windows takes a name as it is written."""
        path, at = "\\\\?\\" + self.path(*parts), self.loc(*parts)
        os.mkdir(path)
        self.addCleanup(support.patient, os.rmdir, path)
        for name in ("prog.exe", "f.txt"):
            with open(path + "\\" + name, "wb"):
                self.addCleanup(support.patient, os.remove, path + "\\" + name)
        self.assertTrue(self.engine.stat(at)[4] & places.DIR)
        return at

    @unittest.skipUnless(support.WINDOWS, "names like any other")
    def test_a_folder_beside_the_link_windows_takes_it_for(self):
        """``x.`` is a folder, ``x`` a link, and Windows has the link for both
        of them. The engine looks at the first one and finds nothing wrong."""
        self.counting()
        self.data(b"", "far", "prog.exe")
        if not self.link(self.path("far"), os.path.join("a", "x"), True):
            self.skipTest("no symbolic links here")
        for name in ("x.", "x ", "NUL", "nul.txt", "COM1", "x. ."):
            at = self.made("a", name)
            path = core.loc_path(at)
            with self.subTest(name), mock.patch.object(programs.subprocess, "Popen",
                                                       side_effect=AssertionError) as started, \
                    mock.patch.object(programs.os, "startfile", side_effect=AssertionError) as opened:
                self.assertIsNone(places.reach(self.engine, core, at, ()))
                self.assertEqual(places.start_in(self.engine, core, at), (None, "invalid-name"))
                self.assertEqual(places.start_in(self.engine, core, at, ()), (None, "invalid-name"))
                self.assertIsNone(places.stored(self.engine, core, at, True))
                s = self.screen()
                s.play(lambda s: s.left.go(at))
                self.assertEqual(s.left.location, at)
                self.assertIsNone(deskmode.look_session(s.app, {"folder": at}))
                # a command, one for a temporary panel, the two ways to a shell
                del self.given[:]
                s.play(*"echo x", "ENTER")
                self.assertEqual((self.given, s.app.command_line.value), ([], "echo x"))
                s.app.command_line.set("")
                for rest in ("<dir /b", "5<dir /b"):
                    s.app._toasts.clear()
                    s.play(lambda s: s.app.temp.prefix(s.app, s.left, rest))
                    self.assertIn(text.error("invalid-name"), " ".join(self.said(s)))
                for _name, way in self.ways():
                    self.assertEqual(self.start(s, way)[0], [self.home])
                # a program in it, by its name in ``PATH`` and by its whole path
                prog = path + "\\prog.exe"
                self.assertRaises(programs.NoProgram, programs.find, self.engine, prog)
                self.assertRaises(programs.NoProgram, programs.check, self.engine, prog)
                if not path.endswith(" "):      # a blank there is none of the folder
                    with mock.patch.dict(os.environ, PATH=path):
                        self.assertRaises(programs.NoProgram, programs.find, self.engine, "prog")
                self.assertRaises(programs.NoProgram, programs.open_system, path + "\\f.txt")
                # and a file in it, for a program of the user's and for that of the system
                for command in (None, '"%s"' % sys.executable):
                    s.app._toasts.clear()
                    s.play(lambda s: s.app.outside.run(core.loc_join(at, "f.txt"), command))
                    self.assertTrue(self.said(s))
            started.assert_not_called()
            opened.assert_not_called()
        # the name without the dot is the link, and a program is found behind it
        self.assertEqual(programs.find(self.engine, self.path("a", "x", "prog.exe")),
                         self.path("a", "x", "prog.exe"))

    # ---- a start that was put off ---------------------------------------------------------
    def test_the_way_to_the_file_is_looked_at_right_before_the_start(self):
        """A dialog was open, or a worker had something else to do: the file is
        behind a link that leads away by now, and no program gets its path."""
        eng = self.counting()
        s = self.there()
        prog, out = sys.executable, s.app.outside
        at = self.loc("a", "in", "f.txt")
        with mock.patch.object(programs, "start", side_effect=AssertionError) as start, \
                mock.patch.object(programs, "open_system", side_effect=AssertionError) as system, \
                mock.patch.object(s.app, "run_external", side_effect=AssertionError) as run:
            # the program found and the file seen, then a dialog that stays open
            waits = []
            real = s.app.when_free

            def when_free(fn, *args):
                if fn == out._soon:
                    waits.append(1)
                real(fn, *args)
            s.app.when_free = when_free
            eng.gate.clear()
            s.play(lambda s: (out.run(at, '"%s"' % prog, False), eng.gate.set(),
                              s.app.post(s.app.ask_yes, "A", "dialog")),
                   s.when(lambda: waits and s.app.overlay is not None),
                   lambda s: self.away(eng, "a", "in"), "ESCAPE")
            self.assertIn(text.error("network-link")[:20], " ".join(self.said(s)))
            # the last look of each of them
            for begin, argv in ((out._soon, [prog]), (out._detached, [prog]), (out._detached, None)):
                s.app._toasts.clear()
                s.play(lambda s: begin(at, at, None, argv, ()))
                self.assertIn(text.error("network-link")[:20], " ".join(self.said(s)))
        for one in (start, system, run):
            one.assert_not_called()

    def test_what_the_program_found_is_what_changes_count_from(self):
        """The file was written while the dialog was open: that is no change of
        the program."""
        s = self.there()
        out, looks = s.app.outside, []
        with mock.patch.object(s.app, "run_external", return_value=0), \
                mock.patch.object(out, "_look", lambda run, final: looks.append(run.facts)):
            self.data(b"longer than it was", "a", "in", "f.txt")
            s.play(lambda s: out._soon(self.loc("a", "in", "f.txt"), self.loc("a", "in", "f.txt"),
                                       None, [sys.executable], ()))
        self.assertEqual([facts[0] for facts in looks], [18])


class Guards(unittest.TestCase):
    """The syntax trees: a folder goes to the system in one form only."""

    #: Where a program is started in a folder: both take a ``places.Here``.
    STARTS = {("features/_console.py", "Runner.begin"), ("core/programs.py", "output")}
    #: Who reads the folders of ``PATH``: the search, which looks at each, and
    #: what takes the relative ones away from the shell.
    PATHS = {("core/programs.py", "_folders"), ("core/shells.py", "_Shell.env")}

    #: Who has a folder looked at for a program: the console and the windows
    #: of the desk by one function, a stored window, the command that fills a
    #: temporary panel. A command of the user, also one of his menu, goes to a
    #: shell that runs, in the folder ``Console.run`` has looked at. Every other
    #: program (a viewer, an editor, what the system has for a file) gets no
    #: folder: it runs in the one ConNAV was started in. ``there`` starts nothing:
    #: it looks where the file dialog may begin.
    LOOKS = {"start_folder": {("features/_console.py", "Console.start"),
                              ("features/deskmode.py", "open_session.begin")},
             "folder_at": {("core/places.py", "reach"), ("core/places.py", "stands"),
                           ("core/places.py", "_seated"), ("core/places.py", "there"),
                           ("features/_console.py", "Console._look_again")},
             "stands": {("features/_console.py", "Console._came")},
             "start_in": {("features/_console.py", "start_folder"),
                          ("features/deskmode.py", "look_session"),
                          ("features/temp.py", "TempList.prefix.run")},
             "reach": {("core/places.py", "start_in"), ("features/_console.py", "Console.run")}}
    #: Who starts a program at all.
    PROGRAMS = {"Popen": {("core/programs.py", "start"), ("core/programs.py", "output"),
                          ("core/programs.py", "answer")},
                "run": {("core/programs.py", "_end")},
                "startfile": {("core/programs.py", "open_system")},
                "LocalTerminal": {("features/_console.py", "Runner.begin")},
                "ShellTerminal": {("features/_console.py", "Runner.begin")},
                "output": {("features/temp.py", "TempList.prefix.run")},
                # conmux is asked for its sessions, in no folder of a panel
                "answer": {("features/deskmode.py", "_running")}}

    def test_who_has_a_folder_looked_at(self):
        """A new caller belongs in the table, and starts nothing without a
        look."""
        self.maxDiff = None
        looks, started = {}, {}
        for module, tree in modules():
            for within, node in nodes(tree):
                for name in self.LOOKS:
                    if (isinstance(node, ast.Name) and node.id == name
                            and (name == "start_folder" or module == "core/places.py")
                            and isinstance(node.ctx, ast.Load) or isinstance(node, ast.Attribute) and node.attr == name
                            and getattr(node.value, "id", "") == "places"):
                        looks.setdefault(name, set()).add((module, within))
                name = called(node)
                if isinstance(node, ast.Name) and node.id.endswith("Terminal"):
                    name = node.id              # one of the two, by the system
                if name in self.PROGRAMS and (name not in ("run", "output", "answer") or getattr(
                        getattr(node.func, "value", None), "id", "") in ("subprocess", "programs")):
                    started.setdefault(name, set()).add((module, within))
        self.assertEqual(looks, self.LOOKS)
        self.assertEqual(started, self.PROGRAMS)

    def test_who_gives_a_folder_to_the_system(self):
        starts, made, paths = set(), set(), set()
        guard = test_save_ways.Paths()
        for at, tree in guard.files():
            for where, name, node in guard.calls(tree):
                self.assertNotIn(name.rpartition(".")[2], ("chdir", "fchdir"), (at, where))
                if any(k.arg == "cwd" for k in node.keywords):
                    starts.add((at, where))
                if name.rpartition(".")[2] == "Here":
                    made.add((at, where))
                if any(isinstance(a, ast.Constant) and a.value == "PATH" for a in node.args):
                    paths.add((at, where))
        self.assertEqual(starts, self.STARTS)
        self.assertEqual(made, {("core/places.py", "start_in")})
        self.assertEqual(paths, self.PATHS)


if __name__ == "__main__":
    unittest.main()
