"""The commander screen, part two: every way to a folder is looked at before the
folder is listed; steps back and forward; panels nobody sees; names that are
no text; dialogs over panels that move; what is saved, when and where."""
import ast
import getpass
import json
import os
import re
import shutil
import signal
import subprocess
import threading
import time
import unittest
import zipfile
from unittest import mock

from connav_support import WINDOWS, core
from screen_support import Screen, ScreenCase

from test_fileops import typed

from apps.connav import text
from apps.connav.core import engine, jobs, places, shells, state
from apps.connav.features import _console, dnd, fileops, shell
from apps.connav.features import hotlist
from apps.connav.ui.ask_rows import ask_rows
from apps.connav.ui.fit import cut_left
from apps.connav.ui.pane import Pane, PaneSource, Tab
from apps.connav.ui.quickview import QuickView
from apps.connav.ui.screen import PaneHost

#: A name with a lone surrogate: half a UTF-16 pair, or a byte that is no UTF-8.
ODD = "x\ud800y" if WINDOWS else "x\udcffy"


def run(aid):
    """A step of ``play``: the action ``aid``, which may open a dialog."""
    return lambda s: s.app.post(s.app.run_action, aid)


class Ways(ScreenCase):
    """Nothing behind a link that leads to a server is listed before the user
    said yes, on whatever way ConNAV gets there. ``a/sub`` plays the link
    (``Counting.away``); a listing or a second reading of it, or of anything
    below, counts."""

    ASKS = "is a link that leads to a"
    YES = ("LEFT", "ENTER")                     # the question begins on No
    HELD = "Behind a link"                      # the line of a panel that waits for it

    def setUp(self):
        super().setUp()
        self.a, self.sub, self.deep = self.loc("a"), self.loc("a", "sub"), self.loc("a", "sub", "deep")
        self.eng = self.counting()

    def behind(self):
        return [x for x in self.eng.listed if x == self.sub or x.startswith(self.sub + os.sep)]

    def away(self, _screen=None):
        """From now on ``a/sub`` is a link that leads away."""
        self.eng.away.add(self.sub)
        del self.eng.listed[:]

    def asked(self, s, *keys):
        """``keys`` lead to the question; answered with no, nothing is listed."""
        del s.shots[:]
        s.play(*keys + (s.shot, "ESCAPE"))
        self.assertIsNotNone(s.shots[0].find(self.ASKS), s.shots[0].text())
        self.assertEqual(self.behind(), [])

    def kept(self, location, **more):
        """A state file whose left panel is at ``location``."""
        tab = dict(Tab(location).state(), **more)
        state.save("panels", {"version": 1, "ratio": 0.5, "active": 0, "left_on": True, "right_on": True,
                              "panes": [{"tabs": [tab], "tab": 0},
                                        {"tabs": [Tab(self.loc("b")).state()], "tab": 0}]})

    def held(self):
        """A screen whose left panel shows ``a/sub/deep`` by name only."""
        self.away()
        self.kept(self.deep)
        s = self.again()
        self.assertTrue(s.left.held)
        self.assertEqual((s.left.location, self.behind()), (self.deep, []))
        return s

    # ---- nobody pressed a key ----------------------------------------------------------
    def test_a_kept_folder_below_the_link(self):
        s = self.held()
        self.assertIsNotNone(s.frames[-1].find(self.HELD))
        s.play("ENTER", *self.YES)
        self.assertEqual((s.left.held, self.behind()), (False, [self.deep]))

    def test_a_kept_folder_below_one_that_cannot_be_looked_at(self):
        self.away()
        self.eng.denied.add(self.a)
        self.kept(self.deep)
        s = self.again()
        self.assertTrue(s.left.held)
        self.assertEqual([x for x in self.eng.listed if x.startswith(self.a)], [])
        self.assertEqual([x for x in self.eng.reached if x.startswith(self.sub)], [])
        self.assertIsNotNone(s.frames[-1].find(text.error("permission")[:30]))
        s.play("ENTER")                             # looks again, and that is no yes
        self.assertTrue(s.left.held)
        self.eng.denied.clear()
        self.asked(s, "ENTER")

    def test_every_error_but_missing_stops_the_way(self):
        for code in ("permission", "timed-out", "io", "loop", "internal", "not-ready"):
            with mock.patch.object(self.eng, "stat", side_effect=core.EngineError(code, 1, "", "", code)):
                found = places.way(self.eng, core, self.deep)
            self.assertEqual((found.block, found.error, found.away), (None, code, ()), code)
        self.eng.away.add(self.a)
        found = places.way(self.eng, core, self.loc("a", "none"))
        self.assertEqual(found.block, (self.a, "network-link", self.eng.HELD))
        self.assertEqual(found.away, ())
        found = places.way(self.eng, core, self.loc("b", "none", "x"))
        self.assertEqual((found.block, found.missing), (None, self.loc("b", "none")))

    def test_the_climb_when_the_listing_fails(self):
        self.kept(self.deep)

        def before(location):
            if location == self.deep:           # it goes, and the folder above is a link now
                self.eng.away.add(self.sub)
                return core.loc_join(location, "gone")
        self.eng.before = before
        s = self.again()
        self.assertEqual(self.behind(), [self.deep])
        self.assertTrue(s.left.held)
        self.assertEqual(s.left.location, self.sub)

    def test_the_climb_when_the_shown_folder_goes_away(self):
        s = self.screen(self.deep, self.loc("b"))
        self.away()
        shutil.rmtree(self.path("a", "sub", "deep"))
        s.until(lambda: s.left.held)
        self.assertEqual((s.left.location, self.behind()), (self.sub, []))
        self.assertIsNotNone(s.frames[-1].find(self.HELD))

    # ---- a key that does not name the folder ---------------------------------------------
    def test_up_and_the_segments_of_a_held_panel(self):
        s = self.held()
        self.asked(s, "CTRL_PGUP")
        self.assertEqual((s.left.location, s.left.held), (self.deep, True))
        lst = s.left.list
        for place in (self.sub, self.deep):
            x0 = [x0 for x0, _x1, at in lst._st.crumbs if at == place][0]
            self.asked(s, ("MOUSE_DOWN", lst.x + x0, lst.y, 0), ("MOUSE_UP", lst.x + x0, lst.y, 0))
        # a folder in front of the link is only opened
        x0 = [x0 for x0, _x1, at in lst._st.crumbs if at == self.a][0]
        s.play(("MOUSE_DOWN", lst.x + x0, lst.y, 0), ("MOUSE_UP", lst.x + x0, lst.y, 0))
        self.assertEqual((s.left.location, s.left.held), (self.a, False))
        # and back to the one that was never opened
        self.asked(s, "ALT_LEFT")
        self.assertEqual(s.left.location, self.a)

    def test_enter_and_ctrl_r_on_a_held_panel_ask(self):
        """The panel does not say what the link holds, so Enter is no yes."""
        for key in ("ENTER", "CTRL_R", "CTRL_PGDN"):
            with self.subTest(key=key):
                s = self.held()
                self.asked(s, key)
                self.assertEqual((s.left.location, s.left.held), (self.deep, True))
                s.play(key, *self.YES)
                self.assertEqual((s.left.location, s.left.held, self.behind()), (self.deep, False, [self.deep]))

    def test_steps_and_tabs_to_a_folder_that_became_a_link(self):
        s = self.screen()
        s.play(s.to("sub"), "ENTER", "CTRL_PGUP", self.away)
        self.assertEqual(s.left.tab.back[-1][0], self.sub)
        self.asked(s, "ALT_LEFT")
        # after a no the entry is gone: it would be in the way of those below it
        self.assertNotEqual((s.left.tab.back or [(None,)])[-1][0], self.sub)
        self.eng.away.clear()
        s.play(s.to("sub"), "ENTER", "CTRL_PGUP", "ALT_LEFT", "ALT_LEFT", self.away)
        self.assertEqual(s.left.location, self.a)
        self.asked(s, "ALT_RIGHT")
        self.eng.away.clear()
        s.play(s.to("sub"), "ENTER", "CTRL_N", "CTRL_PGUP", self.away)
        self.assertEqual([t.location for t in s.left.tabs], [self.sub, self.a])
        self.asked(s, "ALT_PGUP")
        self.assertEqual((s.left.tab_index, s.left.held), (1, False))
        self.asked(s, "ALT_PGDN")
        self.asked(s, "CTRL_W")
        self.assertEqual((len(s.left.tabs), s.left.held, s.left.location), (1, True, self.sub))

    def test_reading_again_a_folder_that_became_a_link(self):
        for key in ("CTRL_R", "CTRL_H"):
            with self.subTest(key=key):
                self.eng.away.clear()
                s = self.screen(self.sub, self.loc("b"))
                self.away()
                self.asked(s, key)
                self.assertTrue(s.left.held)

    def test_enter_on_the_row_of_a_folder_that_became_a_link(self):
        s = self.screen()
        self.away()
        self.asked(s, s.to("sub"), "ENTER")
        self.assertEqual(s.left.location, self.a)

    def test_a_panel_held_for_an_error_tries_again_and_that_is_no_yes(self):
        """The line of such a panel says nothing of a server."""
        def refuse(_location):
            raise core.EngineError("permission", 5, _location, "", "permission")
        for key in ("ENTER", "CTRL_R", "CTRL_PGDN"):
            with self.subTest(key=key):
                self.eng.away.clear()
                self.kept(self.deep)
                self.eng.before = refuse
                s = self.again()
                self.assertTrue(s.left.held)
                self.eng.before = None
                self.away()
                self.asked(s, key)
                self.assertEqual((s.left.location, s.left.held), (self.deep, True))
                self.eng.away.clear()
                self.eng.before = refuse
                s = self.again()
                self.eng.before = None
                s.play(key)
                self.assertFalse(s.left.held)

    def test_a_yes_is_for_one_link_with_one_text(self):
        self.eng.away.update((self.sub, self.deep))
        self.eng.texts[self.deep] = "\\\\.\\connav-none\\deep"
        first = (self.sub, "network-link", self.eng.HELD)
        found = places.way(self.eng, core, self.deep, {first})
        self.assertEqual(found.block, (self.deep, "network-link", self.eng.texts[self.deep]))
        self.assertEqual(found.away, ())            # nothing is asked about it now
        pairs = (self.sub, self.eng.HELD), (self.deep, self.eng.texts[self.deep])
        found = places.way(self.eng, core, self.deep, {first, found.block})
        self.assertEqual((found.block, found.away), (None, pairs))
        # the link was made anew: the yes was for another place
        self.eng.texts[self.sub] = "\\\\.\\connav-none\\y"
        found = places.way(self.eng, core, self.deep, {first})
        self.assertEqual(found.block, (self.sub, "network-link", self.eng.texts[self.sub]))
        # nobody can say what a link holds that is not to be read: there is no
        # question, and no yes opens the way
        self.eng.texts[self.sub] = None
        unread = (self.sub, "network-link", None)
        for more in ({"allowed": {unread}}, {"trust": places.PICKED}, {"trust": places.NAMED}):
            found = places.way(self.eng, core, self.deep, **more)
            self.assertEqual((found.block, found.error, found.at, found.away),
                             (None, "unreadable-link", self.sub, ()), more)
        del self.eng.texts[self.sub]
        # typed: every link on the way was meant
        found = places.way(self.eng, core, self.deep, trust=places.NAMED)
        self.assertEqual((found.block, [at for at, _c, _t in found.passed]), (None, [self.sub, self.deep]))

    @unittest.skipUnless(WINDOWS, "the device form is one of Windows")
    def test_the_way_has_what_the_engine_takes(self):
        """On the disk: what the look at the way finds opens it."""
        if not self.link("\\\\.\\connav-none\\x", os.path.join("a", "far"), True):
            self.skipTest("no symbolic links here")
        eng, link = engine.get(), self.loc("a", "far")
        below, pair = core.loc_join(link, "below"), (link, eng.link_text(link))
        block = link, "network-link", pair[1]
        found = places.way(eng, core, below)
        self.assertEqual((found.block, found.away), (block, ()))
        for more in ({"allowed": {block}}, {"trust": places.NAMED}):
            found = places.way(eng, core, below, **more)
            self.assertEqual((found.block, found.away), (None, (pair,)), more)
        for away, code in (((), "network-link"), (found.away, "not-found")):
            with self.assertRaises(core.EngineError) as c:
                eng.stat(below, follow=True, away=away)
            self.assertEqual(c.exception.code, code)

    def test_a_link_that_cannot_be_read_is_not_entered(self):
        """Nobody could say what a yes would be to: it is an error, and no
        question."""
        self.eng.texts[self.sub] = None
        s = self.screen()
        self.away()
        frame = s.play(s.to("sub"), "ENTER")
        self.assertIsNotNone(frame.find(text.error("unreadable-link")[:30]), frame.text())
        self.assertEqual((s.left.location, s.left.held, self.behind()), (self.a, False, []))
        self.kept(self.sub)
        s = self.again()
        self.assertTrue(s.left.held)
        s.play("ENTER")
        self.assertEqual((s.left.held, self.behind()), (True, []))

    def test_a_shown_folder_whose_link_cannot_be_read_is_not_kept(self):
        """Its rows came by another way."""
        s = self.screen(self.sub, self.loc("b"))
        self.eng.texts[self.sub] = None
        self.away()
        frame = s.play("CTRL_R")
        self.assertEqual((s.left.location, s.left.held, self.behind()), (self.sub, True, []))
        self.assertIsNotNone(frame.find(text.error("unreadable-link")[:30]))

    def test_the_question_says_where_the_link_leads(self):
        self.eng.away.add(self.sub)
        said = {}
        for reason in engine.AWAY_REASONS:
            if reason == "unreadable":          # that is no question
                continue
            self.eng.reasons[self.sub] = reason
            found = places.way(self.eng, core, self.deep)
            self.assertEqual((found.block, found.block.reason),
                             ((self.sub, "network-link", self.eng.HELD), reason))
            said[reason], rows = places.question(found.block)
            self.assertIn("is a link that leads " + text.t("pane.ask.link." + reason), said[reason])
            self.assertEqual(rows, (("", self.eng.HELD),))
        self.assertEqual(len(set(said.values())), 5)
        self.assertIn("from a server back to this machine", said["back"])
        # the reason is no part of the yes
        self.assertIsNone(places.way(self.eng, core, self.deep, {found.block}).block)
        self.eng.reasons[self.sub] = "server"
        self.assertIsNone(places.way(self.eng, core, self.deep, {found.block}).block)
        with self.assertRaises(core.EngineError) as e:
            places.mode(self.eng, core, self.deep, ())
        self.assertEqual((e.exception.code, e.exception.reason), ("network-link", "server"))

    def test_a_link_that_changes_during_the_look(self):
        """What was said to one text, typed or not, does not count for the
        next, and the look ends."""
        self.eng.away.add(self.sub)
        real, looks = self.eng.stat, []

        def stat(at, follow=False, *, away=()):
            looks.append(away)
            self.assertLess(len(looks), 20)
            self.eng.texts[self.sub] = "\\\\.\\connav-none\\%d" % len(looks)
            return real(at, follow, away=away)
        with mock.patch.object(self.eng, "stat", stat):
            found = places.way(self.eng, core, self.deep, (), places.NAMED)
        self.assertEqual((found.block, found.error, found.at, found.away), (None, "network-link", self.sub, ()))

    def test_reading_again_after_a_yes_goes_through_the_link(self):
        s = self.screen(self.sub, self.loc("b"))
        self.away()
        self.assertFalse(s.left.away)
        s.play(s.to("deep"), "CTRL_R", *self.YES)
        self.assertEqual((s.left.location, s.left.held, s.left.away),
                         (self.sub, False, ((self.sub, self.eng.HELD),)))
        self.assertEqual((s.cursor(), self.behind()), ("deep", [self.sub]))

    def test_a_link_to_a_file_below_a_link_that_leads_away(self):
        """What a row leads to is asked for by the way the panel has."""
        self.file(os.path.join("a", "sub", "real.txt"), 3)
        if not self.link("real.txt", os.path.join("a", "sub", "near.txt")):
            self.skipTest("no symbolic links here")
        s = self.screen()
        self.away()
        s.play(s.to("sub"), "ENTER", *self.YES)
        with mock.patch.object(s.app, "open_file") as opened:
            s.play(s.to("near.txt"), "ENTER")
        self.assertEqual([call[0][1] for call in opened.call_args_list], [self.loc("a", "sub", "near.txt")])
        self.assertEqual(s.left.location, self.sub)

    def test_a_link_of_the_linux_subsystem(self):
        """The engine shows it as a link and cannot follow it."""
        if not self.link(self.path("b"), os.path.join("a", "near"), True):
            self.skipTest("no symbolic links here")
        real, near = self.eng.stat, self.loc("a", "near")

        def stat(at, follow=False, **kw):
            if at == near and follow:
                raise core.EngineError("unsupported", 0, at, "", "unsupported")
            return real(at, follow, **kw)
        s = self.screen()
        below = core.loc_join(near, "none")
        with mock.patch.object(self.eng, "stat", stat):
            for keys in ((s.to("near"), "ENTER"), (s.to("near"), "F3"), (s.to("near"), "F4"),
                         (lambda s: s.left.go(near, trust=places.NAMED),),
                         (lambda s: s.left.go(below, trust=places.NAMED),),
                         (lambda s: s.app.post(fileops.settle, s.app, below, places.NAMED, True,
                                               self.fail),)):
                s.app._toasts.clear()
                frame = s.play(*keys)
                self.assertIsNotNone(frame.find("which Windows cannot follow"), frame.text())
                self.assertEqual((s.left.location, s.left.held), (self.a, False))
                self.assertIs(s.app.front, s.app.panels)
            found = places.way(self.eng, core, below)
            self.assertEqual((found.error, found.at), ("subsystem-link", near))
        # the same code about anything else is not that
        near = self.sub
        with mock.patch.object(self.eng, "stat", stat):
            found = places.way(self.eng, core, self.sub)
            self.assertEqual((found.error, found.at), ("unsupported", self.sub))
        near = self.loc("a", "near")
        with mock.patch.object(self.eng, "stat", side_effect=core.EngineError(
                "unsupported", 0, self.sub, "", "unsupported")):
            self.assertEqual(places.way(self.eng, core, self.sub).error, "unsupported")
        self.assertNotIn(near, self.eng.listed)

    def test_a_place_behind_a_link_to_a_server_is_on_that_server(self):
        """For everything that must not begin there unasked; the text alone
        names a place of this machine."""
        s = self.screen()
        self.away()
        for at in (self.sub, self.deep, core.loc_archive(core.loc_join(self.sub, "z.zip"), "zip")):
            self.assertTrue(places.on_server(self.eng, core, at), at)
            self.assertIsNone(places.server_of(self.eng, core, at), at)
        self.assertFalse(places.on_server(self.eng, core, self.a))
        # F8 may not wait for a disk: it goes by the links the panel passed
        self.assertFalse(fileops.has_trash(s.app, self.sub, ((self.sub, "text"),)))
        self.assertIsNone(places.stored(self.eng, core, self.deep, True))

    def test_the_links_of_a_way_are_not_read_on_the_thread_of_the_loop(self):
        """That can take as long as a disk takes. F8, the folder of a shell and
        the look for leftovers go another way or wait for a worker."""
        asked = []
        s = self.screen(look=lambda folders: asked.extend(folders) or [])
        self.assertEqual(sorted(asked), [self.a, self.loc("b")])
        self.assertEqual(len(self.eng.walks), 2)
        self.assertNotIn(threading.current_thread(), self.eng.walks)
        del self.eng.walks[:]
        self.assertTrue(fileops.has_trash(s.app, self.a))
        self.assertEqual(self.eng.walks, [])
        got = []
        s.play(lambda s: _console.start_folder(s.app, s.left, got.append))
        self.assertEqual((got, type(got[0])), ([self.path("a")], places.Here))
        self.assertEqual(len(self.eng.walks), 1)
        self.assertNotIn(threading.current_thread(), self.eng.walks)
        # behind a link that was passed the panel says it
        del self.eng.walks[:]
        with mock.patch.object(Pane, "away", ((self.sub, "text"),)):
            s.play(lambda s: _console.start_folder(s.app, s.left, got.append))
        self.assertEqual((got[1:], self.eng.walks), ([None], []))
        # nobody looks for leftovers behind one
        self.eng.away.add(self.a)
        s.app._unsearched = [s.left]
        s.play(lambda s: s.app._entered(s.left))
        self.assertEqual((len(self.eng.walks), len(asked)), (1, 2))

    def test_a_junction_of_another_machine(self):
        """Nobody can say yes to it, and no question is asked."""
        error = core.EngineError("unsupported", 0, self.sub, None, "unsupported", "t", "junction")
        with mock.patch.object(self.eng, "stat", side_effect=error):
            for trust in (places.NAMED, places.PICKED, None):
                found = places.way(self.eng, core, self.deep, (), trust)
                self.assertEqual((found.block, found.error, found.at), (None, "away-junction", self.sub))
        self.assertIn("names a disk of that machine", text.error("away-junction"))

    def test_a_job_that_left_out_a_junction_of_another_machine(self):
        """The log, the end of a job and a command say why, not that it is
        something ConNAV cannot do."""
        s, said = self.screen(), text.error("away-junction")
        s.play(s.to("one.txt"), "F5", "ENTER")
        entry = s.app.board.entries[-1]
        line = jobs.LogLine("unsupported", self.path("a", "sub"), 0, "", "left-out", 1, None, "junction")
        job = entry.job._replace(log_written=(0, 1, 0), error=jobs.JobError(
            "unsupported", 0, self.path("a"), "", None, "junction"), state="failed")
        with mock.patch.object(s.app.board.jobs, "told", return_value=(job, [line])), \
                mock.patch("apps.connav.ui.jobs_view.pick") as pick:
            s.app.board.show_log(entry)
        rows = pick.call_args[0][2][1:]         # the first line says what the log holds
        self.assertEqual([what.startswith(said) for what, _path in rows], [True, True])
        entry.job = job
        with mock.patch.object(s.app, "say") as say:
            s.app.board._say_end(entry, False)
        self.assertIn(said, say.call_args[0][0])
        s.play(lambda s: s.app.work(self.fails, core.EngineError(
            "unsupported", 0, self.sub, None, "unsupported", None, "junction")))
        self.assertIsNotNone(s.play().find("names a disk of that machine"))

    @staticmethod
    def fails(error):
        raise error

    def test_what_is_typed_behind_a_folder_that_cannot_be_looked_at(self):
        """It is not entered, whoever named it: also not behind a link that
        the user said yes to. A sentence names the folder."""
        self.away()
        yes = {(self.sub, "network-link", self.eng.HELD)}
        for denied, link in ((self.a, None), (self.deep, self.sub)):
            self.eng.denied.clear()
            self.eng.denied.add(denied)
            for trust in (places.NAMED, places.PICKED, None):
                found = places.way(self.eng, core, core.loc_join(self.deep, "x"), yes, trust)
                self.assertEqual((found.block, found.error, found.away), (None, "permission", ()))
                self.assertRaises(core.EngineError, places.mode, self.eng, core,
                                  core.loc_join(self.deep, "x"), yes, trust)
        self.assertEqual(found.at, self.deep)
        s = self.screen()
        s.app.allowed.update(yes)
        del self.eng.listed[:]
        for trust in (places.NAMED, places.PICKED, None):
            s.app._toasts.clear()
            frame = s.play(lambda s: s.left.go(core.loc_join(self.deep, "x"), trust=trust))
            self.assertIsNotNone(frame.find("so nothing behind it is opened"), frame.text())
            self.assertEqual((s.left.location, self.eng.listed), (self.a, []))
        for go in (lambda s: s.app.post(s.app.documents.use, "viewer", s.left,
                                        core.loc_join(self.deep, "x")),
                   lambda s: s.app.post(fileops.settle, s.app, core.loc_join(self.deep, "x"), None,
                                        True, self.fail)):
            s.app._toasts.clear()
            s.play(go)
            self.assertIn(text.error("permission", self.deep), [t[0] for t in s.app._toasts])
        # and a question for a folder below that link does not get through it
        self.eng.denied.clear()
        self.assertEqual(places.mode(self.eng, core, self.deep, yes), ((self.sub, self.eng.HELD),))
        with self.assertRaises(core.EngineError) as c:
            places.mode(self.eng, core, self.deep, ())
        self.assertEqual((c.exception.code, c.exception.path, c.exception.link),
                         ("network-link", self.sub, self.eng.HELD))

    @unittest.skipUnless(WINDOWS, "rights as Windows has them")
    def test_a_second_link_behind_a_folder_with_no_rights(self):
        """On the disk: a yes to the first link, a folder whose attributes
        may not be read, and behind it a link to a second place."""
        for name in (("one", "locked"), ("two",)):
            os.makedirs(self.path(*name))
        self.file(os.path.join("two", "hidden.txt"), 1)
        far = "\\\\.\\GLOBALROOT\\??\\"            # a device form that leads to this disk
        if not self.link(far + self.path("one"), os.path.join("a", "far"), True):
            self.skipTest("no symbolic links here")
        self.link(far + self.path("two"), os.path.join("one", "locked", "more"), True)
        far, locked = self.loc("a", "far"), self.loc("a", "far", "locked")
        more = core.loc_join(locked, "more")
        denied = ((self.path("one"), "(RD)"), (self.path("one", "locked"), "(RA)"))

        def icacls(*args):
            # /L: the entry that is named, never what a link leads to
            subprocess.run(("icacls",) + args + ("/L",), stdout=subprocess.DEVNULL, check=True, timeout=30)

        s = self.screen()
        s.play(s.to("far"), "ENTER", *self.YES)
        pair = far, engine.get().link_text(far)
        self.assertEqual((s.left.location, s.left.away), (far, (pair,)))
        user = getpass.getuser()
        self.addCleanup(lambda: [icacls(at, "/remove:d", user) for at, _right in denied])
        for at, right in denied:
            icacls(at, "/deny", "%s:%s" % (user, right))
        with self.assertRaises(core.EngineError) as c:
            engine.get().stat(locked, follow=True, away=[pair])
        self.assertEqual(c.exception.code, "permission")
        for trust in (None, places.PICKED, places.NAMED):
            del self.eng.listed[:]
            frame = s.play(lambda s: s.left.go(more, trust=trust), s.shot)
            self.assertIsNone(s.shots[-1].find(self.ASKS))
            self.assertIsNone(frame.find("hidden"), frame.text())
            self.assertEqual((s.left.location, self.eng.listed), (far, []))
        complete = fileops.completer(s.app, far)
        self.assertEqual(complete(os.path.join("locked", "more", "")), [])
        for at, _right in denied:
            icacls(at, "/remove:d", user)
        s.play(lambda s: s.left.go(more), s.shot, "ESCAPE")     # and now it is asked about
        self.assertIsNotNone(s.shots[-1].find(self.ASKS))

    def test_a_destination_that_connav_proposed_was_not_typed(self):
        """The folder of the other panel is a link that leads away by now."""
        there = self.loc("b")
        for key, start in (("F5", "copy"), ("F6", "move"), ("ALT_F6", "link"), ("SHIFT_F1", "pack")):
            with self.subTest(key):
                self.eng.away.clear()
                s = self.screen()
                self.assertEqual(fileops.start_of(s.app, s.left), (there, places.PICKED))
                sent, s.app.board.submit = [], lambda *a, **kw: sent.append(a[0])
                self.eng.away.add(there)
                s.play(s.to("one.txt"), key, "ENTER", s.shot, "ESCAPE")
                self.assertIsNotNone(s.shots[-1].find(self.ASKS), s.shots[-1].text())
                self.assertEqual((sent, s.app.allowed), ([], set()))
                s.play(s.to("one.txt"), key, "ENTER", *self.YES)
                self.assertEqual(sent, [start])
                self.assertEqual(s.app.allowed, {(there, "network-link", self.eng.HELD)})
        # without another panel the field is empty; an archive is packed here
        # when the other panel shows an archive
        with mock.patch.object(type(s.app), "other_pane", None):
            self.assertEqual(fileops.start_of(s.app, s.left), ("", places.PICKED))
        with mock.patch.object(fileops, "ask_destination", return_value=None) as form,                 mock.patch.object(fileops, "start_of", return_value=(
                    core.loc_archive(self.loc("b", "x.zip"), "zip"), None)):
            s.play(s.to("one.txt"), "SHIFT_F1")
        self.assertEqual(form.call_args[0][4], (self.loc("a", "one.zip"), places.PICKED))
        # what the user changed is his own word
        s = self.screen()
        sent, s.app.board.submit = [], lambda *a, **kw: sent.append((a[0], kw["name"]))
        s.play(s.to("one.txt"), "F5", "END", *(os.sep + "new"), "ENTER")
        self.assertIsNone(s.app.overlay)
        self.assertEqual(sent, [("copy", "new")])

    def test_an_error_on_the_way_ends_every_move(self):
        """A listing passes a folder that cannot be looked at, so it is not
        asked for at all."""
        self.eng.denied.add(self.sub)
        s = self.screen()
        error = text.error("permission")[:30]
        for trust in (None, places.PICKED, places.NAMED, (places.NAMED, self.a)):
            with self.subTest(trust=trust):
                del self.eng.listed[:]
                s.app.say = mock.Mock(wraps=s.app.say)
                s.play(lambda s: s.left.go(self.deep, trust=trust))
                self.assertEqual((s.left.location, s.left.held, self.behind()), (self.a, False, []))
                self.assertIn(error, str(s.app.say.call_args))
        # a folder that is shown is not read again, and the panel does not
        # begin with that over and over
        self.eng.denied.clear()
        s.play(lambda s: s.left.go(self.deep))
        self.eng.denied.add(self.sub)
        del self.eng.listed[:]
        s.play("CTRL_R")
        self.assertEqual((s.left.location, s.left.held, self.behind()), (self.deep, False, []))
        self.assertIsNone(s.left.move)
        s.left._behind = True
        s.play("CTRL_R")
        self.assertEqual((s.left.move, s.left._behind), (None, False))
        # and a place out of a state file is only named
        self.kept(self.deep)
        s = self.again()
        self.assertEqual((s.left.location, s.left.held, self.behind()), (self.deep, True, []))
        s.play("ENTER")
        self.assertEqual((s.left.held, self.behind()), (True, []))

    def test_no_yes_is_kept_for_a_link_that_cannot_be_read(self):
        """However the user came to it: no yes is asked for, and none opens
        the way."""
        self.eng.texts[self.sub] = None
        s = self.screen()
        self.away()
        for go in ((s.to("sub"), "ENTER"),
                   (lambda s: s.left.go(self.sub, trust=places.NAMED),),
                   (lambda s: s.app.post(s.app.documents.use, "viewer", s.left,
                                         self.loc("a", "sub", "none"), False, places.NAMED),),
                   (lambda s: s.app.post(s.app.documents.use, "viewer", s.left,
                                         self.loc("a", "sub", "none")),),
                   (lambda s: s.app.post(fileops.settle, s.app, self.deep, places.NAMED, True,
                                         lambda *a: None),),
                   (lambda s: s.app.post(fileops.settle, s.app, self.deep, None, True,
                                         lambda *a: None),)):
            s.play(lambda s: s.left.go(self.a))
            s.play(*go)
            self.assertIsNone(s.app.overlay)
            self.assertEqual((s.app.allowed, self.behind()), (set(), []))
        self.kept(self.sub)
        s = self.again()
        s.play("ENTER")
        self.assertEqual((s.left.held, s.app.allowed), (True, set()))

    def test_the_text_of_the_link_is_in_the_question(self):
        self.away()
        self.eng.texts[self.sub] = "\\\\.\\connav-none\\" + "long" * 30 + "\u202eEND"
        s = self.screen()
        self.asked(s, s.to("sub"), "ENTER")
        said = re.sub(r"[\s\u2500-\u257f]", "", s.shots[0].text())
        for part in ("connav-none", "longlong", "\\u202eEND"):
            self.assertIn(part, said)
        self.assertNotIn("\u202e", said)
        s.play(s.to("sub"), "ENTER", *self.YES)
        self.assertEqual(self.behind(), [self.sub])
        # it leads to another place now: that is asked anew
        s.play("CTRL_PGUP")
        self.eng.texts[self.sub] = self.eng.HELD
        del self.eng.listed[:]
        self.asked(s, s.to("sub"), "ENTER")

    def test_the_whole_question_is_on_a_small_screen(self):
        """Nothing of it is cut, and there is no yes before all of it was
        seen: which link, where it leads and its text."""
        deep = self.a
        for name in ("the first part", "second folder of it", "a third one", "and here is the last"):
            deep = core.loc_join(deep, name)
        os.makedirs(core.loc_path(deep))
        self.eng.away.add(deep)
        self.eng.texts[deep] = "\\\\.\\connav-none\\" + "".join("part%02d" % n for n in range(12))
        block = places.way(self.eng, core, deep).block
        said, rows = places.question(block)
        said = re.sub(r"\s", "", said + rows[0][1])
        for size in ((40, 12), (30, 10), (24, 8), (60, 24), (132, 40)):
            with self.subTest(size=size):
                s = self.screen(size=size)
                got, seen, pages = [], [], []

                def look(s):
                    if got:
                        return
                    pages.append(None)
                    self.assertLess(len(pages), 40)
                    s.shot()
                    s._batches[:0] = [["ENTER"], [look]]
                    frame = s.shots[-1]
                    top = next(y for y in range(size[1]) if "\u250c" in frame.row(y))
                    x = frame.row(top).index("\u250c")
                    for y in range(top + 1, size[1]):
                        row = frame.row(y)
                        if row[x] != "\u2502" or "\u25ba" in row:     # the buttons
                            break
                        row = re.sub(r"[\s\u2500-\u26ff]", "", row[x + 1:frame.row(top).rindex("\u2510")])
                        if row not in seen:
                            seen.append(row)
                s.play(lambda s: s.app.post(lambda: got.append(s.app.ask_yes("T", *places.question(block), whole=True))),
                       s.when(lambda: s.app.overlay is not None), "LEFT", look)
                self.assertEqual(got, [True])
                self.assertIn(said, "".join(seen))
                self.assertEqual(len(pages) > 1, size[1] < 24)
        # and no yes at all where nobody could read it
        for size in ((18, 8), (40, 5)):
            s = self.screen(size=size)
            got = []
            s.play(lambda s: s.app.post(lambda: got.append(s.app.ask_yes("T", *places.question(block), whole=True))),
                   s.when(lambda: s.app.overlay is not None), "LEFT", *["ENTER"] * 60 + ["ESCAPE"])
            self.assertEqual(got, [False], size)

    def test_four_buttons_on_a_small_screen(self):
        """They get more rows; where there is no room for all of them, only
        the last one is there. No answer that is not on the screen."""
        does = ["Reload", "Save as", "Overwrite", "Cancel"]
        said, rows = "\"one.txt\" was written by another program.", [("", "\\\\.\\connav-none\\x")]
        for size, there in (((132, 40), 4), ((60, 24), 4), ((40, 12), 4), ((30, 10), 4), ((24, 10), 4),
                            ((24, 9), 4), ((24, 8), 1), ((20, 7), 1), ((18, 8), 1), ((12, 6), 1)):
            for listed in ((), rows):
                s, got = self.screen(size=size), []

                def asked(*keys, again=None):
                    """Ask, type ``keys``, and then ``again`` until there is an answer."""
                    def more(s):
                        if again and not got:
                            s._batches[:0] = [[again], [more]]
                    del got[:]
                    s.play(lambda s: s.app.post(lambda: got.append(
                        ask_rows(s.app, "T", said, listed, does, whole=True))),
                        s.when(lambda: s.app.overlay is not None), *keys, s.shot, more)
                    return s.shots[-1]
                for n, button in enumerate(does):
                    with self.subTest(size=size, listed=len(listed), button=button):
                        frame = asked(*["LEFT"] * (3 - n), again="ENTER")
                        self.assertEqual([one for one in does if frame.find(one)],
                                         does if there == 4 else does[3:], frame.text())
                        self.assertIsNotNone(frame.find("\u25ba %s \u25c4" % (
                            button if there == 4 else "Cancel")), frame.text())
                        self.assertEqual(got, [n if there == 4 else 3])
                        at = asked(again="ESCAPE").find(button)
                        if at is not None:
                            asked(again=("MOUSE_DOWN", at[0] + 1, at[1], 0))
                            self.assertEqual(got, [n])

    def test_a_question_without_a_list_on_a_small_screen(self):
        words = " ".join("word%02d" % n for n in range(40))
        for size, pages in (((40, 12), 3), ((80, 24), 1)):
            with self.subTest(size=size):
                s = self.screen(size=size)
                got = []

                def look(s):
                    if not got:
                        s.shot()
                        s._batches[:0] = [["ENTER"], [look]]
                s.play(lambda s: s.app.post(lambda: got.append(s.app.ask_yes("T", words))),
                       s.when(lambda: s.app.overlay is not None), "LEFT", look)
                self.assertEqual((got, len(s.shots)), ([True], pages))
                shown = "".join(shot.text() for shot in s.shots)
                self.assertEqual([w for w in words.split() if w not in shown], [])

    def test_the_help_says_how_long_a_yes_lasts(self):
        s = self.screen()
        self.assertIn("a link that goes to another text and back is not asked about again.",
                      " ".join(s.app._help_text(None, s.app)))

    def test_a_shown_folder_that_became_a_link_is_not_read_again(self):
        """Nobody pressed a key: the timer reads the folder again, and the
        engine does not go through the link."""
        s = self.screen(self.sub, self.loc("b"))
        self.assertEqual(self.behind(), [self.sub])
        self.away()
        s.left.source._l._refused = "network-link", 0, self.sub, None
        s.until(lambda: s.left.held)
        self.assertEqual((s.left.location, self.behind()), (self.sub, []))
        self.assertIsNotNone(s.play().find(self.HELD))
        self.asked(s, "CTRL_R")
        s.play("CTRL_R", *self.YES)
        self.assertEqual((s.left.held, self.behind()), (False, [self.sub]))

    def test_a_listing_that_is_refused_is_tried_once(self):
        """The look finds the way open and the listing does not: a link that
        comes and goes. The panel says so and does not begin again each time
        the loop runs."""
        s = self.screen(self.sub, self.loc("b"))
        refused, tried, real = ("network-link", 0, self.sub, None), [], self.eng.listing

        def listing(location, **kw):
            tried.append(location)
            got = real(location, **kw)
            got._refused = refused
            return got
        self.eng.listing = listing
        s.left.source._l._refused = refused
        s.until(lambda: tried and s.left.move is None)
        for _ in range(3):
            s.left.poll()
            self.assertIsNone(s.left.move)
        self.assertEqual((tried, s.left.location), ([self.sub], self.sub))

    def test_the_panel_knows_that_it_is_behind_a_link(self):
        """What the user does there may go through the link too."""
        s = self.held()
        self.assertFalse(s.left.away)
        s.play("ENTER", *self.YES)
        self.assertEqual((s.left.away, s.right.away), (((self.sub, self.eng.HELD),), ()))

    def test_a_climb_does_not_ask(self):
        """The user asked for the folder that went away, not for this one."""
        self.screen()
        s = self.screen()
        s.play(s.to("sub"), "ENTER", s.to("deep"), "ENTER", "CTRL_N", "CTRL_PGUP", "CTRL_PGUP")

        def before(location):
            if location == self.deep:
                self.eng.away.add(self.sub)
                return core.loc_join(location, "gone")
        self.eng.before = before
        del self.eng.listed[:]
        with mock.patch.object(s.app, "ask_yes") as ask:
            s.play("ALT_PGUP")
        ask.assert_not_called()
        self.assertEqual((s.left.location, s.left.held, self.behind()), (self.sub, True, [self.deep]))

    # ---- the question ------------------------------------------------------------------------
    def slow_link(self):
        """A screen on which the look at ``a/sub`` waits after Enter."""
        s = self.screen()
        self.away()
        s.play(s.to("sub"))
        self.eng.gate.clear()
        s.patient = False
        return s

    def go_on(self, s):
        """A step: the look at the link ends."""
        self.eng.gate.set()
        s._batches.insert(0, [s.when(lambda: s.left.move is None)])

    def test_a_key_for_another_dialog_does_not_answer(self):
        s = self.slow_link()
        with mock.patch.object(s.app, "ask_yes") as ask:
            s.play("ENTER", "+", self.go_on, s.shot, *list("*.yml") + ["ENTER"])
        ask.assert_not_called()
        self.assertIsNone(s.shots[0].find(self.ASKS))
        self.assertEqual((s.left.location, s.left.held, self.behind()), (self.sub, True, []))
        self.assertIsNotNone(s.frames[-1].find(self.HELD))
        s.patient = True
        s.play("ALT_LEFT")                      # the way back is not lost
        self.assertEqual((s.left.location, s.left.held), (self.a, False))

    def test_a_menu_or_another_panel_has_the_keys(self):
        for keys, end in ((["F9"], ["ESCAPE", "ESCAPE"]), (["TAB"], ["TAB"])):
            with self.subTest(keys=keys):
                self.eng.away.clear()
                s = self.slow_link()
                with mock.patch.object(s.app, "ask_yes") as ask:
                    s.play("ENTER", *keys + [self.go_on] + end)
                ask.assert_not_called()
                self.assertEqual((s.left.held, self.behind()), (True, []))

    def test_a_command_line_with_text_has_the_keys(self):
        s = self.slow_link()
        with mock.patch.object(s.app, "ask_yes") as ask, \
                mock.patch.object(s.app, "command_empty", lambda: False):
            s.play("ENTER", self.go_on)
        ask.assert_not_called()
        self.assertEqual((s.left.held, self.behind()), (True, []))

    def test_no_letter_answers_and_enter_is_no(self):
        s = self.screen()
        self.away()
        s.play(s.to("sub"), "ENTER", "y", "Y", s.shot, "ENTER")
        self.assertIsNotNone(s.shots[0].find(self.ASKS))
        self.assertEqual((s.left.location, self.behind()), (self.a, []))

    def test_what_was_typed_before_the_question_is_dropped(self):
        s = self.screen()
        self.away()
        s.app.SETTLE = 3600
        late = lambda s: setattr(s.app, "SETTLE", 0)  # noqa: E731
        s.play(s.to("sub"), "ENTER", "LEFT", "ENTER", s.shot, late, "ENTER")
        self.assertIsNotNone(s.shots[0].find(self.ASKS))
        self.assertEqual((s.left.location, self.behind()), (self.a, []))
        # keys the loop has read and not used yet, whatever the time is
        blocked = s.left._blocked

        def with_keys(move, block):
            s.app._pending.extend(["LEFT", "ENTER"])
            blocked(move, block)
        s.shots[:] = []
        with mock.patch.object(s.left, "_blocked", with_keys):
            s.play("ENTER", s.shot, "ESCAPE")
        self.assertIsNotNone(s.shots[0].find(self.ASKS))
        self.assertEqual(self.behind(), [])

    def test_what_a_timer_began_under_the_question_ends(self):
        s = self.screen()
        self.away()
        began = mock.Mock()

        def under(s):
            s.patient = False
            s.left.move = began
        s.play(s.to("sub"), "ENTER", under, *self.YES)
        began.source.close.assert_called_once_with()
        s.patient = True
        s.play()
        self.assertEqual((s.left.location, self.behind()), (self.sub, [self.sub]))

    # ---- a pick from a list whose text does not say it ---------------------------------------
    def test_history_hotlist_bookmark_and_the_location_menu(self):
        state.save("history", {"version": 1, "folders": [self.deep]})
        state.save("hotlist", {"version": 1, "entries": [{"name": "it", "path": self.deep}],
                               "bookmarks": {"6": self.deep}})
        self.away()
        s = self.screen()
        s.app.location_providers.append(lambda app: [("mine", self.deep)])
        # the history: the two folders of the start are above it
        for keys in (("ALT_F12", "END", "ENTER"), ("CTRL_D", "ENTER"), ("CTRL_D", "6"), ("CTRL_6",),
                     ("ALT_F1", "END", "ENTER")):
            with self.subTest(keys=keys):
                self.asked(s, *keys)
                self.assertEqual(s.left.location, self.a)
        s.play("CTRL_6", *self.YES)
        self.assertEqual((s.left.location, self.behind()), (self.deep, [self.deep]))

    # ---- the yes ------------------------------------------------------------------------------
    def test_a_yes_counts_for_what_is_below(self):
        s = self.screen()
        self.away()
        s.play(s.to("sub"), "ENTER", *self.YES)
        self.assertEqual((s.left.location, self.behind()), (self.sub, [self.sub]))
        s.play(s.to("deep"), "ENTER", "CTRL_PGUP", "CTRL_PGUP", "ALT_LEFT", "CTRL_R", "TAB", run("pane.up"))
        self.assertEqual(s.left.location, self.sub)
        self.assertEqual(self.behind(), [self.sub, self.deep, self.sub, self.sub, self.sub])
        # another link asks for itself
        self.eng.away.add(self.deep)
        s.play("TAB")
        n = len(self.behind())
        s.play(s.to("deep"), "ENTER", s.shot, "ESCAPE")
        self.assertIsNotNone(s.shots[-1].find(self.ASKS))
        self.assertEqual(len(self.behind()), n)

    def test_what_is_typed_is_not_asked_about(self):
        s = self.screen()
        self.away()
        s.play(run("pane.go_to"), "s", "u", "b", "ENTER")
        self.assertEqual((s.left.location, self.behind()), (self.sub, [self.sub]))
        s.play(s.to("deep"), "ENTER")
        self.assertEqual(s.left.location, self.deep)
        # a text that goes on from here says nothing of the way to here
        self.eng.texts[self.sub] = "\\\\.\\connav-none\\y"
        del self.eng.listed[:]
        for said in ("x", os.path.join("..", "x")):
            self.asked(s, run("pane.go_to"), *said, "ENTER")
        s.play(run("pane.go_to"), *core.loc_path(self.sub), "ENTER")
        self.assertEqual((s.left.location, self.behind()), (self.sub, [self.sub]))

    def test_what_a_typed_text_names(self):
        away = self.sub, "network-link", self.eng.HELD
        for base, said, whole in ((self.sub, "deep", False), (self.sub, "..", False),
                                  (self.sub, core.loc_path(self.deep), True),
                                  (core.loc_root(self.sub), "x", True),
                                  (core.loc_archive(self.loc("a", "x.zip"), "zip"), "x", False)):
            self.assertEqual(places.typed(core, base, said),
                             places.NAMED if whole else (places.NAMED, base), (base, said))
        self.eng.away.add(self.sub)
        self.assertEqual(places.way(self.eng, core, self.deep, (), (places.NAMED, self.sub)).block, away)
        found = places.way(self.eng, core, self.deep, (), (places.NAMED, self.a))
        self.assertEqual((found.block, found.passed), (None, (away,)))

    def two_ways(self):
        """``b/Y`` is a link of this machine to ``a/L``, and ``b/Z`` one to
        ``near/K/d``; ``a/L`` and ``near/K`` are links that lead away. What
        was typed, and the link behind it that nobody has seen."""
        for name in ("near", os.path.join("a", "L"), os.path.join("a", "L", "in"),
                     os.path.join("near", "K"), os.path.join("near", "K", "d")):
            self.folder(name)
        self.file(os.path.join("a", "L", "far.txt"), 1)
        self.file(os.path.join("near", "K", "d", "far.txt"), 1)
        if not (self.link(self.path("a", "L"), os.path.join("b", "Y"), True)
                and self.link(os.path.join("..", "near", "K", "d"), os.path.join("b", "Z"), True)
                and self.link(self.path("near"), os.path.join("b", "N"), True)):
            self.skipTest("no symbolic links here")
        links = self.loc("a", "L"), self.loc("near", "K")
        self.eng.away.update(links)
        self.eng.texts.update({links[0]: "\\\\.\\connav-none\\L", links[1]: "\\\\.\\connav-none\\K"})
        return tuple((self.path("b", name), (link, "network-link", self.eng.texts[link]))
                     for name, link in zip("YZ", links))

    def test_a_link_behind_a_typed_link_was_not_typed(self):
        """A name of the text stands for one entry. What the link of that
        entry holds is another text, which nobody typed or saw."""
        for path, block in self.two_ways():
            for more in ((), ("in",)):
                at = core.loc_local(os.path.join(path, *more))
                for trust in (places.NAMED, (places.NAMED, self.a)):
                    found = places.way(self.eng, core, at, (), trust)
                    self.assertEqual((found.block, found.passed, found.away), (block, (), ()), at)
                found = places.way(self.eng, core, at, {block}, places.NAMED)
                self.assertEqual((found.block, found.passed), (None, ()))
        link_l, link_k = self.loc("a", "L"), self.loc("near", "K")
        # every link of these is one that a name of the text stands for: the
        # engine has another text for the last one, whose folder is behind a link
        for at, names in ((self.loc("a", "L", "in"), [link_l]), (self.loc("b", "N", "K", "d"), [link_k])):
            found = places.way(self.eng, core, at, (), places.NAMED)
            self.assertEqual((found.block, [b[0] for b in found.passed]), (None, names), at)
        # but not on the way to the folder it was typed in
        found = places.way(self.eng, core, self.loc("b", "N", "K", "d"), (),
                           (places.NAMED, self.loc("b", "N", "K")))
        self.assertEqual(found.block[0], link_k)

    def test_two_links_with_one_name_and_one_text(self):
        """The name and the text of a link do not say which one it is."""
        self.two_ways()
        os.mkdir(self.path("b", "in"))
        self.link(self.path("a", "L"), os.path.join("b", "in", "L"), True)
        found = places.way(self.eng, core, self.loc("b", "in", "L"), (), places.NAMED)
        self.assertEqual((found.block[0], found.passed), (self.loc("a", "L"), ()))
        # one folder, and two names in it
        self.link("L", os.path.join("a", "S"), True)
        found = places.way(self.eng, core, self.loc("a", "S"), (), places.NAMED)
        self.assertEqual((found.block[0], found.passed), (self.loc("a", "L"), ()))

    def test_a_folder_that_cannot_be_told_apart_was_not_typed(self):
        self.two_ways()
        real = self.eng.stat
        for blind in ((None, 5), (5, None), (None, None)):
            with mock.patch.object(self.eng, "stat", lambda *a, **kw: real(*a, **kw)[:12] + blind):
                found = places.way(self.eng, core, self.loc("b", "N", "K", "d"), (), places.NAMED)
            self.assertEqual((found.block and found.block[0], found.passed), (self.loc("near", "K"), ()))

    @unittest.skipUnless(WINDOWS, "the device form is one of Windows")
    def test_a_link_behind_a_typed_link_on_the_disk(self):
        far = "\\\\.\\GLOBALROOT\\??\\" + self.path("a", "sub")   # leads to this disk, and counts as away
        if not self.link(far, os.path.join("a", "L"), True):
            self.skipTest("no symbolic links here")
        self.link(self.path("a", "L"), os.path.join("b", "Y"), True)
        self.link(self.path("a"), os.path.join("b", "A"), True)
        eng, met = engine.get(), self.loc("a", "L")
        block = met, "network-link", eng.link_text(met)
        found = places.way(eng, core, self.loc("b", "Y", "deep"), (), places.NAMED)
        self.assertEqual((found.block, found.passed), (block, ()))
        for at in (("a", "L", "deep"), ("b", "A", "L", "deep"), ("B", "a", "l", "DEEP")):
            found = places.way(eng, core, self.loc(*at), (), places.NAMED)
            self.assertEqual((found.block, [b[2] for b in found.passed]), (None, [block[2]]), at)

    def test_what_is_typed_does_not_say_yes_to_a_link_behind_it(self):
        """On every way a path can be typed: the question names the link that
        was met, and no yes is kept before it was given."""
        def command(said):
            return lambda s: s.app.post(shell.entered, s.app, mock.Mock(), said)

        def form(*keys):
            return lambda path: (s.to("one.txt"),) + keys + (typed(path + os.sep), "ENTER")

        for path, block in self.two_ways():
            quoted = shells.here().word(path)
            for name, keys in (
                    ("cd", lambda path: (command("cd " + quoted),)),
                    ("go to", lambda path: (run("pane.go_to"), *path, "ENTER")),
                    ("edit", lambda path: (command("edit:" + os.path.join(path, "far.txt")),)),
                    ("view", lambda path: (command("view:" + os.path.join(path, "far.txt")),)),
                    ("F5", form("F5")), ("F6", form("F6")), ("link", form("ALT_F6")),
                    ("F7", lambda path: ("F7", typed(os.path.join(path, "new")), "ENTER"))):
                with self.subTest(name, path=path):
                    s = self.screen()
                    sent, s.app.board.submit = [], lambda *a, **kw: sent.append(kw["away"])
                    del self.eng.listed[:], s.shots[:]
                    s.play(*keys(path) + (s.shot, "ESCAPE"))
                    shot = s.shots[-1]
                    self.assertIsNotNone(shot.find(self.ASKS), shot.text())
                    self.assertIsNotNone(shot.find(block[2]), shot.text())
                    self.assertEqual((s.app.allowed, sent, s.app.documents.windows), (set(), [], []))
                    self.assertEqual([at for at in self.eng.listed if at.startswith(
                        (self.loc("b", "Y"), self.loc("b", "Z"), block[0]))], [])
                    s.play(*keys(path) + self.YES)
                    self.assertEqual(s.app.allowed, {block})
                    self.assertEqual(sent, [((block[0], block[2]),)] * len(sent))

    def test_a_history_does_not_say_yes_to_a_link_behind_an_entry(self):
        """The list shows the entry, and not the link that is behind it."""
        for path, block in self.two_ways():
            at = core.loc_local(path)
            state.save("history", {"version": 1, "folders": [at]})
            state.save("views", {"version": 1, "files": [["view", core.loc_join(at, "far.txt")],
                                                         ["edit", core.loc_join(at, "far.txt")]]})
            for keys in (("ALT_F12", "END", "ENTER"), ("ALT_F11", "ENTER"),
                         ("ALT_F11", "DOWN", "ENTER")):
                with self.subTest(path=path, keys=keys):
                    s = self.again(self.a, self.loc("b"))
                    del self.eng.listed[:], self.eng.reached[:]
                    s.play(*keys + (s.shot, "ESCAPE"))
                    shot = s.shots[-1]
                    self.assertIsNotNone(shot.find(self.ASKS), shot.text())
                    self.assertIsNotNone(shot.find(block[2]), shot.text())
                    self.assertEqual((s.app.allowed, s.app.documents.windows), (set(), []))
                    self.assertEqual([x for x in self.eng.listed + self.eng.reached
                                      if x.startswith((at, block[0] + os.sep))], [])
                    s.play(*keys + self.YES)
                    self.assertEqual(s.app.allowed, {block})

    def test_a_folder_of_the_command_line_and_a_link_behind_it(self):
        """It was typed, and what is behind it was not."""
        for path, block in self.two_ways():
            with self.subTest(path=path):
                s = Screen(self.SIZE, core.loc_local(path), self.loc("a"))
                self.addCleanup(s.app.close)
                s.play(s.shot, "ESCAPE")
                self.assertIsNotNone(s.shots[-1].find(block[2]), s.shots[-1].text())
                self.assertEqual((s.app.allowed, s.left.held), (set(), True))

    def test_a_server_in_the_text_is_picked_with_it(self):
        self.eng.network.append(self.sub)
        state.save("history", {"version": 1, "folders": [self.deep]})
        s = self.screen()
        del self.eng.listed[:]
        # not chosen: the row of a folder is no pick of a drive
        self.ASKS = "is on a server"
        self.asked(s, s.to("sub"), "ENTER")
        s.play("ALT_F12", "END", "ENTER")
        self.assertEqual((s.left.location, self.behind()), (self.deep, [self.deep]))
        s.play("CTRL_PGUP")
        self.assertEqual(s.left.location, self.sub)

    def test_nothing_is_looked_at_behind_the_link(self):
        s = self.held()
        self.asked(s, "CTRL_PGUP")
        self.assertEqual([x for x in self.eng.reached if x.startswith(self.deep)], [])

    # ---- while it takes time ---------------------------------------------------------------------
    def test_escape_ends_the_wait_for_a_link(self):
        if not self.link(self.path("b"), os.path.join("a", "near"), True):
            self.skipTest("no symbolic links here")
        s = self.screen()
        s.play(s.to("near"))
        self.eng.gate.clear()
        s.patient = False
        s.play("ENTER", lambda s: time.sleep(0), self.wait, s.shot, "ESCAPE", s.shot)
        self.assertIsNotNone(s.shots[0].find("Esc stops. Reading"))
        self.assertIsNone(s.shots[1].find("Reading"))
        self.eng.gate.set()
        s.patient = True
        s.play()
        self.assertEqual(s.left.location, self.a)

    def wait(self, s):
        support_sleep(s.left.SLOW + 0.1)
        s.app.pump.step()

    def test_the_answer_for_a_link_belongs_to_its_tab(self):
        if not self.link(self.path("b"), os.path.join("a", "near"), True):
            self.skipTest("no symbolic links here")
        s = self.screen()
        s.play(s.to("near"))
        self.eng.gate.clear()
        s.patient = False
        s.play("ENTER", "CTRL_N")
        self.eng.gate.set()
        s.patient = True
        s.play()
        self.assertEqual([t.location for t in s.left.tabs], [self.a, self.a])

    def test_escape_stops_a_folder_on_its_way(self):
        s = self.screen()
        self.eng.gate.clear()
        s.patient = False
        s.play(s.to("sub"), "ENTER", self.wait, s.shot, "TAB", s.shot, "TAB", "ESCAPE")
        self.assertIsNotNone(s.shots[0].find("Esc stops. Reading"))
        self.assertIsNotNone(s.shots[0].find("sub"))
        # Escape acts on the active panel: the other one does not name it
        self.assertIsNone(s.shots[1].find("Esc stops"))
        self.assertIsNotNone(s.shots[1].find("Reading"))
        self.eng.gate.set()
        s.patient = True
        s.play()
        self.assertEqual((s.left.location, s.left.move), (self.a, None))

    def test_the_line_fits_half_a_panel(self):
        s = self.screen()
        move = mock.Mock(told=True, location=core.loc_join(self.a, "x" * 60 + "END"))
        with mock.patch.object(s.left, "move", move):
            self.assertTrue(s.left.waiting_text().startswith("Esc stops. Reading \u2026"))
            self.assertTrue(s.left.waiting_text().endswith("xEND"))
            self.assertLessEqual(len(s.left.waiting_text()), s.left.list.w - 6)

    def test_an_answer_for_a_kept_folder_comes_too_late(self):
        self.kept(self.sub)
        self.eng.gate.clear()
        s = self.again_at_once()
        s.play(run("pane.go_to"), *list(self.loc("b")) + ["ENTER"])
        self.eng.gate.set()
        s.patient = True
        s.play()
        self.assertEqual((s.left.location, self.behind()), (self.loc("b"), []))

    def again_at_once(self):
        from screen_support import Screen
        s = Screen(self.SIZE)
        self.addCleanup(s.app.close)
        s.patient = False
        s.play()
        return s


class Remade(ScreenCase):
    """On the disk: ``a/far`` is a link in the device form, which leads away
    for the engine and in truth to ``one``. The user said yes to it, and then
    it was made anew and leads to ``two``, which he never saw. Nothing there
    is read, written or removed before he says yes to that text too."""

    ASKS = Ways.ASKS
    YES = Ways.YES
    HELD = Ways.HELD

    def setUp(self):
        super().setUp()
        if not WINDOWS:
            self.skipTest("elsewhere such a link needs a server")
        for name in ("one", "two"):
            self.folder(name)
            self.folder(os.path.join(name, "d"))
            self.file(os.path.join(name, "x.txt"), 3)
            with open(self.path(name, "x.txt"), "w") as f:
                f.write("words of " + name)
            with open(self.path(name, "connav-menu.json"), "w") as f:
                json.dump({"version": 1, "items": [{"title": "entry of " + name, "command": "rem"}]}, f)
        self.far = self.loc("a", "far")
        self.leads("one")

    def text_of(self, *parts):
        return "\\\\?\\GLOBALROOT\\??\\" + self.path(*parts)     # as the system keeps it

    def leads(self, *parts):
        """``a/far`` is a link to that folder from now on."""
        if os.path.lexists(self.path("a", "far")):
            os.rmdir(self.path("a", "far"))         # the link alone
        if not self.link(self.text_of(*parts), os.path.join("a", "far"), True):
            self.skipTest("no symbolic links here")

    def there(self, every=3600.0):
        """A screen whose left panel is in the link, after the yes. It looks
        at its folder ``every`` so many seconds."""
        patch = mock.patch.object(Pane, "CHECK_EVERY", every)
        patch.start()
        self.addCleanup(patch.stop)
        s = self.screen()
        s.play(s.to("far"), "ENTER", s.shot, *self.YES)
        self.assertIsNotNone(s.shots[-1].find(self.ASKS))
        self.assertEqual((s.left.location, s.left.held), (self.far, False))
        self.assertEqual(s.left.away, ((self.far, engine.get().link_text(self.far)),))
        return s

    def untouched(self):
        self.assertEqual(sorted(os.listdir(self.path("two"))), ["connav-menu.json", "d", "x.txt"])
        with open(self.path("two", "x.txt")) as f:
            self.assertEqual(f.read(), "words of two")

    def test_what_is_done_in_a_folder_whose_link_was_made_anew(self):
        patch = mock.patch.object(QuickView, "DELAY", 0.0)
        patch.start()
        self.addCleanup(patch.stop)
        for keys in (("CTRL_Q",), ("F2", "ESCAPE"), ("CTRL_A",), ("F5", "ENTER"),
                     ("F6", "ENTER"), ("SHIFT_DELETE", "LEFT", "ENTER"), ("F7", "n", "ENTER"),
                     ("SHIFT_F6", "END", "n", "ENTER"), ("SHIFT_F1", "ENTER"), ("CTRL_R",)):
            with self.subTest(keys=keys):
                self.leads("one")
                s = self.there()
                s.play(s.to("x.txt"))
                self.leads("two")
                del s.shots[:]
                s.play(*[step for key in keys for step in (key, s.shot)] +
                       ["ESCAPE"] * (keys[0] in ("CTRL_A", "CTRL_R")))
                for shot in s.shots:
                    self.assertIsNone(shot.find("of two"), shot.text())
                s.until(lambda: s.left.held)
                self.assertIsNotNone(s.play().find(self.HELD))
                self.untouched()
                self.assertEqual(os.listdir(self.path("b")), ["other.txt"])     # no empty archive
                self.assertEqual(len(s.app.allowed), 1)
                # and the panel asks, with the new text
                s.play("ENTER", s.shot, *self.YES)
                said = re.sub(r"[\s\u2500-\u257f]", "", s.shots[-1].text())
                self.assertIn(self.text_of("two").replace(" ", "")[-20:], said)
                self.assertEqual((s.left.held, s.left.location), (False, self.far))

    def left(self, *parts):
        return sorted(os.listdir(self.path(*parts)))

    def test_what_is_done_behind_the_link_the_user_said_yes_to(self):
        """Every command gives the engine what it needs to get there."""
        with zipfile.ZipFile(self.path("one", "z.zip"), "w") as z:
            z.writestr("m.txt", b"member")
        s = self.there()
        s.play(s.to("x.txt"), "F5", "ENTER")
        self.assertEqual(self.left("b"), ["other.txt", "x.txt"])
        s.play(s.to("z.zip"), "SHIFT_F2", "ENTER")
        self.assertEqual(self.left("b"), ["m.txt", "other.txt", "x.txt"])
        os.remove(self.path("b", "m.txt"))
        root = core.loc_archive(core.loc_join(self.far, "z.zip"), "zip")
        s.play(s.to("z.zip"), "ENTER")
        self.assertEqual((s.left.location, s.left.away[0][0]), (root, self.far))
        self.assertIs(s.app.archives.get(root), True)       # it was asked whether it can be changed
        s.play(s.to("m.txt"), "F5", "ENTER")
        self.assertEqual(self.left("b"), ["m.txt", "other.txt", "x.txt"])
        s.play("F7", "i", "n", "ENTER")
        with zipfile.ZipFile(self.path("one", "z.zip")) as z:
            self.assertEqual(sorted(z.namelist()), ["in/", "m.txt"])
        s.play("CTRL_PGUP", s.to("d"), "F7", "n", "ENTER", s.to("x.txt"), "SHIFT_F6", "END", "2", "ENTER")
        self.assertEqual(self.left("one"), ["connav-menu.json", "d", "n", "x.txt2", "z.zip"])
        s.play(s.to("x.txt2"), "SHIFT_DELETE", "LEFT", "ENTER", s.to("n"), "SHIFT_F1", "ENTER")
        self.assertEqual((self.left("one"), "n.zip" in self.left("b")),
                         (["connav-menu.json", "d", "n", "z.zip"], True))
        s.play("F2", s.shot, "ESCAPE")
        self.assertIsNotNone(s.shots[-1].find("entry of one"))
        self.assertFalse(s.left.held)

    def test_a_drag_and_a_paste_from_behind_the_link(self):
        s = self.there()
        choice = lambda _app, _x, _y, items: next(  # noqa: E731
            i for i in items if i and i.get("kind") == "copy")
        with mock.patch.object(dnd, "popup_menu", choice):
            s.play(lambda s: s.app.dnd.on_pane(s.app.dnd.begin(s.left, ["x.txt"]), s.right, None, 5, 5, 0))
            self.assertEqual(self.left("b"), ["other.txt", "x.txt"])
            os.remove(self.path("b", "x.txt"))
            s.play("TAB", ("PASTE", os.path.join(self.path("a", "far"), "x.txt")),
                   s.when(lambda: s.app.board.entries[-1].over and "x.txt" in self.left("b")))
        self.assertEqual(self.left("b"), ["other.txt", "x.txt"])

    def test_a_copy_follows_the_links_it_was_told_to(self):
        """An entry that is such a link: only after a yes to it."""
        self.file(os.path.join("two", "d", "deep.txt"), 1)
        self.leads("two", "d")
        s = self.screen()
        copy = (s.to("far"), "F5") + ("TAB",) * 4 + (" ", "ENTER")
        s.play(*copy)
        self.assertTrue(os.path.islink(self.path("b", "far")))      # as it is, and nothing behind it
        last = s.app.board.entries[-1]
        self.assertEqual((last.job.state, last.job.skipped), ("done", 1))
        self.assertEqual([(line.code, line.path) for line in s.app.board.jobs.log(last.id)],
                         [("network-link", self.far)])
        os.rmdir(self.path("b", "far"))             # the link alone
        s.play(s.to("far"), "ENTER", *self.YES)
        s.play("CTRL_PGUP", *copy)
        self.assertEqual(self.left("b", "far"), ["deep.txt"])
        self.assertFalse(os.path.islink(self.path("b", "far")))

    def test_what_jobs_left_behind_the_link(self):
        self.file(os.path.join("one", "d", "big.connav-part"), 3, 86400 * 365 * 40 * 10 ** 9)
        state.save("jobs", {"version": 1, "folders": [self.far], "noted": {}})
        s = self.there()
        there = s.when(lambda: s.app.overlay is not None)
        with mock.patch.object(s.app.board, "submit") as sent:
            s.play(lambda s: s.app.commands["jobs.leftovers"].run(s.app, s.pane), there, s.shot,
                   "DELETE", "LEFT", "ENTER", "ESCAPE")
        self.assertIsNotNone(s.shots[-1].find("big.connav-part"), s.shots[-1].text())
        self.assertEqual(sent.call_args[0], ("delete", [core.loc_join(core.loc_join(self.far, "d"), "big.connav-part")]))
        self.assertEqual(sent.call_args[1]["away"], s.left.away)

    def test_the_timer_finds_a_link_that_was_made_anew(self):
        s = self.there(0.05)
        s.play(s.to("d"), "ENTER")
        self.assertEqual(s.left.location, core.loc_join(self.far, "d"))
        self.file(os.path.join("two", "d", "never.txt"), 1)
        self.leads("two")
        s.until(lambda: s.left.held)
        frame = s.play()
        self.assertIsNone(frame.find("never"))
        self.assertIsNotNone(frame.find(self.HELD))
        self.assertIsNone(s.app.overlay)

    def test_a_key_says_what_changed(self):
        s = self.there()
        self.leads("two")
        s.play("CTRL_R", s.shot, "ESCAPE")
        self.assertIsNotNone(s.shots[-1].find("The way to this folder has changed"), s.shots[-1].text())
        self.assertTrue(s.left.held)
        # also when the folder was asked for once more, and not read again
        self.leads("one")
        s = self.there()
        self.leads("two")
        s.play(lambda s: s.left.go(self.far), "ESCAPE")
        self.assertTrue(s.left.held)

    def test_marks_do_not_go_to_another_folder(self):
        s = self.there()
        s.play(s.to("x.txt"), "INSERT")
        self.assertEqual(s.left.selected(), ["x.txt"])
        self.leads("two")
        s.play("CTRL_R", *self.YES)
        self.assertEqual((s.left.held, s.left.list.selected_count()), (False, 0))

    def test_a_destination_typed_from_a_folder_whose_link_was_made_anew(self):
        s = self.there()
        s.play(s.to("x.txt"))
        self.leads("two")
        s.play("F5", typed("new.txt"), "ENTER", s.shot, "ESCAPE")
        self.assertIsNotNone(s.shots[-1].find(self.ASKS), s.shots[-1].text())
        self.untouched()
        # a yes for the destination is none for the entries, which the panel
        # showed by the old link
        s.left.go(self.far)
        s.play(*self.YES)
        s.play(s.to("x.txt"))
        self.leads("one")
        s.play("F5", typed("new.txt"), "ENTER")         # the first link was allowed before
        self.assertIn(text.error("network-link")[:30], " ".join(t[0] for t in s.app._toasts))
        self.untouched()

    def test_every_link_on_the_way_is_asked_about(self):
        """Two that lead away, one behind the other, behind one that does not."""
        self.folder("three")
        self.file(os.path.join("three", "end.txt"), 1)
        self.link(self.text_of("three"), os.path.join("one", "more"), True)
        self.link(self.path("a", "far", "more"), os.path.join("b", "near"), True)
        s = self.screen()
        s.play("TAB", s.to("near"), "ENTER", s.shot, *self.YES + (s.shot,) + self.YES)
        for shot, name in zip(s.shots, ("one", "three")):
            said = re.sub(r"[\s\u2500-\u257f]", "", shot.text())
            self.assertIn("GLOBALROOT", said)
            self.assertIn(os.sep + name, said)
        self.assertEqual((s.right.location, s.right.held), (self.loc("b", "near"), False))
        self.assertEqual(len(s.app.allowed), 2)
        self.assertEqual(len(s.right.away), 2)
        self.assertIsNotNone(s.play().find("end.txt"))
        # the first of them is another one: the row asks again
        s.play("CTRL_PGUP")
        self.leads("two")
        s.play(s.to("near"), "ENTER", s.shot, "ESCAPE")
        self.assertIsNotNone(s.shots[-1].find(self.ASKS))
        self.assertEqual(s.right.location, self.loc("b"))

    def test_a_new_file_in_a_folder_that_is_such_a_link(self):
        s = self.there(0.05)
        self.file(os.path.join("one", "late.txt"), 1)
        s.until(lambda: s.play().find("late.txt") is not None)
        self.assertFalse(s.left.held)

    def test_a_second_link_behind_a_typed_one(self):
        """The engine names it by the text of the first one, a place without
        a parent. It is asked about like any other."""
        if not self.link(self.text_of("two"), os.path.join("one", "deep"), True):
            self.skipTest("no symbolic links here")
        s = self.screen()
        s.play(*("cd " + self.path("a", "far", "deep", "d")), "ENTER", s.shot, *self.YES)
        self.assertIsNotNone(s.shots[-1].find(self.ASKS), s.shots[-1].text())
        self.assertIn("two", s.shots[-1].text())
        self.assertEqual((s.left.location, s.left.held), (core.loc_join(core.loc_join(self.far, "deep"), "d"), False))
        self.assertEqual(len(s.left.away), 2)
        # and a No leaves the panel where it is
        s = self.screen()
        s.play(*("cd " + self.path("a", "far", "deep", "d")), "ENTER", "ENTER")
        self.assertEqual(s.left.location, self.loc("a"))

    def test_the_log_names_the_link(self):
        s = self.there()
        s.play(s.to("x.txt"))
        self.leads("two")
        s.play("SHIFT_DELETE", "LEFT", "ENTER")
        entry = s.app.board.entries[-1]
        with mock.patch("apps.connav.ui.jobs_view.pick") as pick:
            s.app.board.show_log(entry)
        _holds, (what, path) = pick.call_args[0][2]
        self.assertIn(text.error("network-link"), what)
        self.assertIn(core.loc_join(self.far, "x.txt"), path)
        self.assertIn("%s: %s" % (self.far, self.text_of("two")), path)


class Links(ScreenCase):
    """What a job is given of the links the user said yes to: those on the
    ways of its own sources and destination."""

    def setUp(self):
        super().setUp()
        self.eng = self.counting()
        self.sub, self.b = self.loc("a", "sub"), self.loc("b")
        self.file(os.path.join("a", "sub", "x.txt"), 1)
        self.eng.away.update((self.sub, self.b))
        self.src, self.dst = (self.sub, self.eng.HELD), (self.b, self.eng.HELD)
        self.other = self.loc("other"), "\\\\.\\connav-none\\other"

    def test_a_command_gives_its_own_links(self):
        both = (self.src, self.dst)
        s = self.screen(self.loc("a"), self.loc("a"))
        for at, said in both + (self.other,):
            s.app.allowed.add((at, "network-link", said))
        s.app.allowed.add((self.loc("a"), "server", None))
        s.right.go(self.b)
        s.play(s.to("sub"), "ENTER")
        self.assertEqual((s.left.away, s.right.away), ((self.src,), (self.dst,)))
        for keys, kind, away in (
                (("F5", "ENTER"), "copy", both), (("F6", "ENTER"), "move", both),
                (("ALT_F6", "ENTER"), "link", both), (("SHIFT_F1", "ENTER"), "pack", both),
                (("SHIFT_F6", "END", "n", "ENTER"), "move", both[:1]),
                (("F7", "n", "ENTER"), "mkdir", both[:1]),
                (("F7",) + tuple(core.loc_path(core.loc_join(self.b, "n"))) + ("ENTER",), "mkdir", both[1:]),
                (("SHIFT_DELETE", "LEFT", "ENTER"), "delete", both[:1])):
            with self.subTest(keys=keys):
                with mock.patch.object(s.app.board, "submit") as sent:
                    s.play(s.to("x.txt"), *keys)
                self.assertEqual([call[0][0] for call in sent.call_args_list], [kind])
                self.assertEqual(sent.call_args[1]["away"], away)
        with mock.patch.object(s.app.board, "submit") as sent:
            s.play(s.to("x.txt"), "CTRL_A", "ALT_n", "ALT_s")
        self.assertEqual([call[0][0] for call in sent.call_args_list], ["attrs"])
        self.assertEqual(sent.call_args[1]["away"], both[:1])

    def test_a_link_with_two_texts_counts_with_the_first(self):
        new = self.sub, "\\\\.\\connav-none\\new"
        self.assertEqual(places.both((self.src,), (new, self.dst)), (self.src, self.dst))
        self.assertEqual(places.both((), (new,)), (new,))

    def test_every_job_says_which_links_it_may_pass(self):
        """No call leaves it out, none takes all the yeses, and nothing asks
        the engine with ``away=True``."""
        top = os.path.dirname(os.path.dirname(os.path.abspath(fileops.__file__)))
        count = 0
        for folder in ("", "features", "ui", "core"):
            for name in os.listdir(os.path.join(top, folder)):
                if not name.endswith(".py"):
                    continue
                with open(os.path.join(top, folder, name), encoding="utf-8") as f:
                    tree = ast.parse(f.read())
                for call in ast.walk(tree):
                    if not isinstance(call, ast.Call):
                        continue
                    given = {k.arg: k.value for k in call.keywords}
                    where = "%s:%d" % (name, call.lineno)
                    self.assertNotIsInstance(getattr(given.get("away"), "value", None), bool, where)
                    if folder != "core" and isinstance(call.func, ast.Attribute) and call.func.attr == "submit":
                        self.assertIn("away", given, where)
                        self.assertNotIn("allowed", ast.dump(given["away"]), where)
                        count += 1
        self.assertGreater(count, 12)


support_sleep = time.sleep


class Steps(ScreenCase):
    """Back and forward over folders that are not there any more."""

    def test_back_after_the_folder_went_away(self):
        for name in ("first", "one", os.path.join("one", "x")):
            self.folder(name)
        s = self.screen(self.loc("first"), self.loc("b"))
        s.left.go(self.loc("one"))
        s.play()
        s.left.go(self.loc("one", "x"))
        s.play()
        shutil.rmtree(self.path("one", "x"))
        s.play("CTRL_R")
        self.assertEqual(s.left.location, self.loc("one"))
        s.play("ALT_LEFT")
        self.assertEqual((s.left.location, s.left.tab.back), (self.loc("first"), []))
        s.play("ALT_RIGHT")
        self.assertEqual(s.left.location, self.loc("one"))

    def test_a_dead_entry_is_passed(self):
        for name in ("one", os.path.join("one", "x"), "two"):
            self.folder(name)
        s = self.screen(self.loc("one"), self.loc("b"))
        for at in (self.loc("one", "x"), self.loc("two")):
            s.left.go(at)
            s.play()
        shutil.rmtree(self.path("one", "x"))
        s.play("ALT_LEFT")
        self.assertEqual((s.left.location, s.left.tab.back), (self.loc("one"), []))
        # forward has the same rule
        s.left.tab.forward.insert(1, (self.loc("one", "x"), None))
        s.play("ALT_RIGHT")
        self.assertEqual((s.left.location, s.left.tab.forward), (self.loc("two"), []))

    def test_an_entry_stays_after_any_other_error(self):
        eng = self.counting()
        p, q, r = (self.loc(self.folder(n) and n) for n in ("p", "q", "r"))
        s = self.screen(p, self.loc("b"))
        for at in (q, r):
            s.left.go(at)
            s.play()

        def refuse(location):
            if location == q:
                raise core.EngineError("permission", 5, location, "", "permission")
        ends = [refuse, self.ends_with("permission", q)]
        for before in ends:                     # at the call, and from the listing itself
            eng.before = before
            frame = s.play("ALT_LEFT")
            self.assertEqual(s.left.location, r)
            self.assertEqual([at for at, _c in s.left.tab.back], [p, q])
            self.assertIsNotNone(frame.find(text.error("permission")))
        eng.before = None
        s.play("ALT_LEFT")
        self.assertEqual(s.left.location, q)
        s.play("ALT_LEFT")
        self.assertEqual(s.left.location, p)

    def ends_with(self, code, at):
        """A listing of ``at`` that ends with ``code`` and no row."""
        real = PaneSource.error_code

        def before(location):
            if location == at:
                return core.loc_join(at, "none")
        patch = mock.patch.object(PaneSource, "error_code", property(
            lambda src: code if real.fget(src) == "not-found" else real.fget(src)))
        patch.start()
        self.addCleanup(patch.stop)
        return before

    def test_only_dead_entries(self):
        s = self.screen()
        s.left.tab.back[:] = [(self.loc("gone1"), None), (self.loc("gone2"), None)]
        frame = s.play("ALT_LEFT")
        self.assertEqual((s.left.location, s.left.tab.back), (self.loc("a"), []))
        self.assertIsNotNone(frame.find("Not found"))

    def test_the_list_holds_fifty(self):
        s = self.screen()
        for i in range(Tab.MAX_BACK + 5):
            s.left.go(self.loc("b" if i % 2 == 0 else "a"))
            s.play()
        self.assertEqual(len(s.left.tab.back), 50)


class Unseen(ScreenCase):
    """Only a panel that is on the screen is checked for changes on disk."""

    def polls(self, eng, s, at):
        n = eng.polled.count(at)
        for _ in range(3):
            s.app.pump.step()
        return eng.polled.count(at) - n

    def test_hidden_and_covered_panels(self):
        eng = self.counting()
        s = self.screen()
        a, b = self.loc("a"), self.loc("b")
        self.assertEqual((self.polls(eng, s, a), self.polls(eng, s, b)), (3, 3))
        for off, on, dead in ((["CTRL_F2"], ["CTRL_F2"], [b]), (["CTRL_L"], ["CTRL_L"], [b]),
                              (["CTRL_F1", "CTRL_F2"], ["CTRL_F1", "CTRL_F2"], [a, b])):
            with self.subTest(keys=off):
                s.play(*off)
                for at in (a, b):
                    self.assertEqual(self.polls(eng, s, at), 0 if at in dead else 3)
                # back in view it looks at once, not at the next beat
                with mock.patch.object(s.right, "_kick") as kick:
                    s.play(*on)
                    s.play()
                kick.assert_called_once_with()
                self.assertEqual(self.polls(eng, s, b), 3)

    def test_a_change_shows_when_the_panel_comes_back(self):
        s = self.screen()
        s.play("CTRL_F2")
        self.file(os.path.join("b", "later.txt"), 1)
        end = time.monotonic() + 1.6
        while time.monotonic() < end:
            support_sleep(0.05)
            s.play()
        self.assertNotIn("later.txt", s.names(s.right))
        s.play("CTRL_F2")
        s.until(lambda: "later.txt" in s.names(s.right))

    def test_a_window_in_front(self):
        from console_ui.widgets import Widget
        from console_ui.widgets_window import Window
        s = self.screen()
        window = Window("w", "w", Widget(0, 0, 10, 5), raw=True, frame="none")
        s.app.desk.add(window)
        s.app.desk.lift(window)
        self.assertTrue(s.left.seen)            # beside or under a small window
        window.maxed = True
        self.assertFalse(s.left.seen)
        s.app.desk.remove(window)
        self.assertTrue(s.left.seen)


class OddNames(ScreenCase):
    """A folder whose name is not valid text."""

    def setUp(self):
        super().setUp()
        try:
            self.folder(os.path.join("a", ODD))
        except (OSError, UnicodeError):
            self.skipTest("the file system takes no such name")
        self.at = core.loc_join(self.loc("a"), ODD)

    def test_everywhere(self):
        s = self.screen()
        s.play(s.to(ODD), "ENTER", "CTRL_N", "CTRL_D", "INSERT", s.shot, "ENTER", s.shot, "ESCAPE")
        self.assertEqual(s.left.location, self.at)
        entry = {"name": text.shown(ODD), "path": self.at}
        self.assertEqual(state.load("hotlist")["entries"], [entry])
        self.assertIsNotNone(s.shots[0].find(text.shown(ODD)))
        # the form is left as it was: the location is still that folder
        s.play("CTRL_D", "F4", "ENTER", "ESCAPE")
        self.assertEqual(state.load("hotlist")["entries"], [entry])
        s.play("CTRL_PGUP", "CTRL_D", "ENTER")
        self.assertEqual((s.left.location, s.left.held), (self.at, False))
        s.play("CTRL_D", "b", "7", "ENTER", "ESCAPE", "ALT_F12", "ESCAPE", "ALT_F1", "ESCAPE", "CTRL_L", "CTRL_L",
               run("pane.go_to"), "ESCAPE")
        again = self.again()
        self.assertEqual((again.left.location, again.left.held), (self.at, False))

    def test_a_location_that_was_changed_in_the_form(self):
        self.assertEqual(text.unshown(text.shown(ODD), ODD), ODD)
        self.assertEqual(text.unshown("other", ODD), "other")


class Marks(ScreenCase):
    def test_a_field_that_is_left_alone_changes_nothing(self):
        """A location that ends with a blank keeps it: what was not edited
        is not read back from the field."""
        entry = {"name": "n", "path": self.loc("a") + os.sep + "x "}
        state.save("hotlist", {"version": 1, "entries": [entry], "bookmarks": {}})
        s = self.screen()
        s.play("CTRL_D", "F4", "ENTER", "ESCAPE")
        self.assertEqual(state.load("hotlist")["entries"], [entry])

    def test_direction_marks_in_form_fields(self):
        """Every one of them is drawn as an escape, and none is lost."""
        marks = "\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069\u200e\u200f\u061c"
        path = core.loc_join(self.loc("a"), "n" + marks)
        state.save("hotlist", {"version": 1, "entries": [{"name": "n" + marks, "path": path}], "bookmarks": {}})
        s = self.screen(size=(160, 50))
        s.left.tab.mask = "*" + marks
        s.play("CTRL_D", s.shot, "F4", s.shot, "END", s.shot, "ENTER", "ESCAPE", run("view.filter"), s.shot, "ESCAPE")
        for frame in s.shots:
            self.assertFalse(set(marks) & set(frame.text()))
        self.assertIsNotNone(s.shots[1].find("\\u202a"))
        self.assertEqual(state.load("hotlist")["entries"][0]["path"], path)


class Dialogs(ScreenCase):
    def test_the_history_while_a_panel_moves(self):
        """The rows move under the open dialog; the row on the screen counts."""
        self.folder(os.path.join("b", "c"))
        state.save("history", {"version": 1, "folders": [self.loc("a", "sub"), self.loc("a", "sub", "deep")]})
        s = self.screen(self.loc("a"), self.loc("b", "c"))

        def gone(_s):
            shutil.rmtree(self.path("b", "c"))
            s.right.refresh()
        s.play("ALT_F12", "DOWN", "DOWN", s.shot, gone, "DELETE", "ESCAPE")
        self.assertEqual(s.right.location, self.loc("b"))
        folders = state.load("history")["folders"]
        self.assertNotIn(self.loc("a", "sub"), folders)
        self.assertIn(self.loc("a", "sub", "deep"), folders)
        self.folder(os.path.join("b", "c"))
        s.right.go(self.loc("b", "c"))
        s.play()
        folders = [self.loc("b", "c"), self.loc("b"), self.loc("a"), self.loc("a", "sub", "deep")]
        s.play("ALT_F12", "DOWN", "DOWN", "DOWN", gone, "ENTER")
        self.assertEqual(s.left.location, self.loc("a", "sub", "deep"), folders)

    def test_a_long_path_keeps_its_end(self):
        path = self.loc("a")
        for i in range(12):
            path = core.loc_join(path, "folder%02d" % i)
        state.save("history", {"version": 1, "folders": [path]})
        state.save("hotlist", {"version": 1, "entries": [{"name": "it", "path": path}], "bookmarks": {"3": path}})
        s = self.screen()
        s.play("ALT_F12", s.shot, "ESCAPE", "CTRL_D", s.shot, "ESCAPE")
        for frame in s.shots:
            self.assertIsNotNone(frame.find("folder10" + os.sep + "folder11"))
        self.assertIsNotNone(s.shots[1].find("3  it"))

    def test_cutting_by_columns(self):
        self.assertEqual(cut_left("abcdef", 6), "abcdef")
        self.assertEqual(cut_left("abcdef", 4), "\u2026def")
        self.assertEqual(cut_left("\u4e2d\u6587\u4e2d\u6587", 6), "\u2026\u4e2d\u6587")
        self.assertEqual(cut_left("abc", 0), "")
        self.assertEqual(cut_left("abc", 1), "\u2026")

    def test_the_info_panel_cuts_by_columns(self):
        name = "\u4e2d" * 40 + "END"
        self.folder(os.path.join("a", name))
        s = self.screen(self.loc("a", name), self.loc("b"))
        frame = s.play("CTRL_L")
        self.assertIsNotNone(frame.find("END\u2551"))

    def test_a_place_for_a_hidden_panel_shows_it(self):
        s = self.screen()
        s.app.location_providers.append(lambda app: [("mine", self.loc("a", "sub"))])
        s.play("CTRL_F2", "ALT_F2", "ESCAPE")
        self.assertFalse(s.app.panels.right_on)
        s.play("ALT_F2", "END", "ENTER")
        self.assertTrue(s.app.panels.right_on)
        self.assertEqual(s.right.location, self.loc("a", "sub"))
        s.play("CTRL_L", "ALT_F2", "END", "ENTER")
        self.assertIsNone(s.app.panels.covering)

    def test_a_large_hotlist(self):
        entries = [{"name": "n%05d" % i, "path": self.loc("b", "n%05d" % i)} for i in range(20000)]
        state.save("hotlist", {"version": 1, "entries": entries, "bookmarks": {}})
        s = self.screen(size=(160, 50))
        t = time.monotonic()
        s.play("ALT_F1", "END", s.shot, "ESCAPE")
        self.assertLess(time.monotonic() - t, 5)
        self.assertIsNotNone(s.shots[0].find("Hotlist, %d of 20000" % hotlist.MENU_ENTRIES))
        self.assertIsNotNone(s.shots[0].find("n%05d" % (hotlist.MENU_ENTRIES - 1)))
        s.play("CTRL_D", "END", s.shot, "INSERT", "ESCAPE")
        self.assertIsNotNone(s.shots[1].find("n19999"))
        self.assertIsNotNone(s.frames[-1].find("hotlist is full"))
        self.assertEqual(len(state.load("hotlist")["entries"]), 20000)


class Later(ScreenCase):
    """What was chosen while a folder was on its way."""

    def test_order_hidden_and_filter(self):
        for name, size in (("p.py", 3), ("q.txt", 9), ("r.py", 5)):
            self.file(os.path.join("a", "sub", name), size)
        s = self.screen()
        s.patient = False
        s.play(s.to("sub"), "ENTER", "CTRL_F6", "CTRL_H", lambda s: s.left.set_mask("*.py"))
        s.patient = True
        s.play()
        self.assertEqual(s.left.location, self.loc("a", "sub"))
        self.assertEqual((s.left.source.order[:2], s.left.tab.sort), (("size", True), "size"))
        self.assertEqual((s.left.tab.hidden, s.left.source.hidden), (False, False))
        self.assertEqual(s.names(), ["..", "deep", "r.py", "p.py"])

    def test_order_and_filter_are_applied_on_arrival(self):
        eng = self.counting()
        s = self.screen()
        for name, size in (("p.py", 3), ("q.py", 9), ("r.txt", 5)):
            self.file(os.path.join("a", "sub", name), size)

        def before(_location):
            eng.before = None
            # after the listing got its order and its filter, before it arrives
            s.app.post(s.left.sort, "size")
            s.app.post(s.left.set_mask, "*.py")
        eng.before = before
        s.play(s.to("sub"), "ENTER")
        self.assertEqual(s.left.location, self.loc("a", "sub"))
        self.assertEqual((s.left.source.order[0], s.names()), ("size", ["..", "deep", "q.py", "p.py"]))

    def test_the_filter_waits_when_the_folder_does_not_open(self):
        self.file(os.path.join("a", ".secret"), 1)
        if WINDOWS:
            import ctypes
            ctypes.windll.kernel32.SetFileAttributesW(self.path("a", ".secret"), 2)
        eng = self.counting()
        s = self.screen()
        eng.gate.clear()
        s.patient = False
        s.play(s.to("sub"), "ENTER", "CTRL_H", "ESCAPE")
        eng.gate.set()
        s.patient = True
        s.play()
        self.assertEqual(s.left.location, self.loc("a"))
        self.assertNotIn(".secret", s.names())

    def test_the_old_listing_is_closed(self):
        eng = self.counting()
        s = self.screen()
        s.play(s.to("sub"), "ENTER")
        self.assertEqual(eng.closed, [self.loc("a")])

    def test_a_deep_kept_path_that_is_gone(self):
        eng = self.counting()
        at = self.loc("a")
        for _ in range(2000):
            at = core.loc_join(at, "x")
        tab = Tab(at).state()
        state.save("panels", {"version": 1, "panes": [{"tabs": [tab]}, {"tabs": [Tab(self.loc("b")).state()]}]})
        t = time.monotonic()
        s = self.again()
        self.assertLess(time.monotonic() - t, 10)
        self.assertEqual(s.left.location, self.loc("a"))
        self.assertEqual(sorted(eng.listed), [self.loc("a"), self.loc("b")])

    def test_the_clock_runs_over_the_steps_of_a_climb(self):
        s = self.screen()
        seen = []
        look = s.left._look
        with mock.patch.object(s.left, "_look", lambda move: (seen.append(move.since), look(move))):
            s.left.go(self.loc("a", "sub"), climb=True, since=5.0)
            s.left.move.source = mock.Mock(error_code="not-found")
            move, s.left.move = s.left.move, None
            s.left._failed(move)
        self.assertEqual(seen, [5.0, 5.0])


class Restore(ScreenCase):
    def test_the_selection_of_another_folder_stays_there(self):
        s = self.screen()
        s.play(s.to("one.txt"), "INSERT", "SHIFT_KP_MINUS")
        self.assertIsNotNone(s.left.last_marks)
        self.file(os.path.join("a", "sub", "one.txt"), 1)
        frame = s.play(s.to("sub"), "ENTER", "CTRL_M")
        self.assertEqual(s.marked(), [])
        self.assertIsNotNone(frame.find("No selection"))
        s.play("CTRL_PGUP", "CTRL_M")
        self.assertEqual(s.marked(), ["one.txt"])


class Saved(ScreenCase):
    """What is written, when, and on which thread."""

    def test_a_change_of_the_hotlist_is_saved_by_a_worker(self):
        s = self.screen()
        by = []
        save = state.save

        def noted(name, data):
            by.append((name, threading.current_thread() is threading.main_thread()))
            return save(name, data)
        with mock.patch.object(state, "save", noted):
            s.play("CTRL_D", "INSERT", "ENTER", "b", "7", "ENTER", "DELETE", "ESCAPE")
        self.assertEqual([main for name, main in by if name == "hotlist"], [False] * 3)
        self.assertEqual(state.load("hotlist"), {"version": 1, "entries": [], "bookmarks": {"7": self.loc("a")}})

    def test_the_end_does_not_lose_a_change(self):
        s = self.screen()
        app = s.app
        with mock.patch.object(app, "work"):            # no worker gets to it
            s.play("CTRL_D", "INSERT", "ENTER", s.shot, "ESCAPE")
        self.assertIsNotNone(s.shots[0].find(self.loc("a")[-12:]))
        self.assertEqual(len(state.load("hotlist")["entries"]), 1)

    def test_the_file_is_read_again_before_a_change(self):
        s = self.screen()
        other = {"name": "other", "path": self.loc("b")}

        def elsewhere(_s):
            state.save("hotlist", {"version": 1, "entries": [other], "bookmarks": {"1": self.loc("b")}})
        s.play("CTRL_D", "INSERT", elsewhere, "ENTER", "ESCAPE")
        got = state.load("hotlist")
        self.assertEqual([e["name"] for e in got["entries"]], ["other", "a"])
        self.assertEqual(got["bookmarks"], {"1": self.loc("b")})

    def test_a_failure_is_told(self):
        s = self.screen()
        with mock.patch.object(state, "save", lambda name, data: "disk full"):
            frame = s.play("CTRL_D", "INSERT", "ENTER", "ESCAPE")
            self.assertIsNotNone(frame.find("disk full"))
            s.play("DOWN")
        self.assertEqual(s.app.save_errors, ["disk full"])

    def test_the_history_of_another_connav(self):
        s = self.screen()
        s.play()
        data = state.load("history")
        state.save("history", dict(data, folders=[self.loc("elsewhere")] + data["folders"], more=5))
        s.play(s.to("sub"), "ENTER")
        got = state.load("history")
        self.assertEqual(got["folders"], [self.loc("a", "sub"), self.loc("b"), self.loc("a"), self.loc("elsewhere")]
                         if got["folders"][1] == self.loc("b") else
                         [self.loc("a", "sub"), self.loc("a"), self.loc("b"), self.loc("elsewhere")])
        self.assertEqual(got["more"], 5)

    def test_files_that_did_not_change_are_not_written(self):
        self.screen()
        names = []
        s = self.again()
        s.play()
        with mock.patch.object(state, "save", lambda name, data: names.append(name)):
            s.play()
            self.assertEqual(names, [])
            s.play("DOWN")
        self.assertEqual(names, ["panels"])

    def test_a_bad_kept_mask(self):
        tab = dict(Tab(self.loc("a")).state(), mask="[z-a]")
        self.assertIsNone(Tab.from_state(core, tab).mask)
        state.save("panels", {"version": 1, "panes": [{"tabs": [tab]}, {"tabs": [tab]}]})
        s = self.again()
        self.assertIsNone(s.left.tab.mask)
        self.assertIn("one.txt", s.names(s.left))
        self.assertTrue(json.dumps(state.load("panels")))

    @unittest.skipIf(WINDOWS, "Windows has no such signals")
    def test_the_signals_that_end_a_program(self):
        for sig in (signal.SIGTERM, signal.SIGHUP):
            s = self.screen()
            before = signal.getsignal(sig)

            def send(_s, sig=sig, before=before):
                # one that nobody takes would end the test run
                self.assertNotEqual(signal.getsignal(sig), before, sig)
                os.kill(os.getpid(), sig)
            s.play(s.to("two.txt"), "CTRL_D", send, "DOWN", "DOWN")
            self.assertEqual(s.app.ended_by, sig)
            self.assertEqual(state.load("panels")["panes"][0]["tabs"][0]["cursor"], "two.txt")
            self.assertEqual(signal.getsignal(sig), before)


class Bar(ScreenCase):
    def test_an_action_that_is_off_has_no_label(self):
        s = self.screen()
        s.app.hotkeys.sticky = 3
        self.assertIn("3Name", s.frame().row(23))
        s.play("CTRL_F1", "CTRL_F2")
        row = s.frame().row(23)
        self.assertIn("1Left", row)
        self.assertIn("2Right", row)
        self.assertNotIn("Name", row)
        self.assertEqual([i for i in s.app.hotkeys.action_ids if i], ["connav.key_layer", "panel.left", "panel.right"])
        x = s.app.hotkeys.spans(80)[3][0]
        s.play(("MOUSE_DOWN", x, 23, 0))
        self.assertEqual(s.left.list.sort_key, "name")

    def test_a_menu_names_a_key_the_terminal_sends(self):
        s = self.screen()
        with mock.patch.object(s.app, "unreachable_keys", lambda *a: [("KP_PLUS", ("select.mask",)),
                                                                      ("CTRL_H", ("view.hidden",))]):
            s.app._dead_keys = (None, frozenset())
            self.assertEqual(s.app.key_hint("select.mask"), s.app.key_text("+"))
            self.assertEqual(s.app.key_hint("view.hidden"), "")
            self.assertEqual(s.app.key_hint("select.unmask"), s.app.key_text("KP_MINUS"))

    def test_the_drives_are_read_once_for_many_frames(self):
        eng = self.counting()
        s = self.screen()
        s.play("CTRL_L")
        s.app.drives()
        n = eng.tables
        t = time.monotonic()
        for _ in range(5):
            s.frame()
        if time.monotonic() - t < 0.5:
            self.assertLessEqual(eng.tables - n, 1)


class Seams(ScreenCase):
    def test_the_quit_hooks(self):
        s = self.screen()
        asked = []
        # the first one is that of the jobs
        s.app.quit_hooks[1:] = [lambda app: asked.append(1),
                                lambda app: asked.append(2) or False,
                                lambda app: asked.append(3)]
        s.run([["F10"], ["DOWN"], []])
        self.assertEqual((asked, len(s.frames)), ([1, 2], 4))
        del s.app.quit_hooks[2]
        s.run([["F10"], ["DOWN"], ["DOWN"], ["DOWN"]])
        self.assertLess(len(s.frames), 4)

    def test_the_info_panel_goes_to_the_host_in_front(self):
        s = self.screen()

        class Host(PaneHost):
            pane, covers = s.left, []
            can_cover = True

            def cover(self, widget):
                self.covers.append(widget)
        host = Host()
        with mock.patch.object(type(s.app), "host", host):
            s.app.commands["pane.info"].run(s.app, s.left)
            self.assertTrue(s.app.commands["pane.info"].enabled(s.app, s.left))
            host.can_cover = False
            self.assertFalse(s.app.commands["pane.info"].enabled(s.app, s.left))
        self.assertEqual(len(host.covers), 1)
        self.assertIsNone(s.app.panels.covering)


if __name__ == "__main__":
    unittest.main()
