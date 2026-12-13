"""X7.6 against a real server: synchronized input to a window's panes."""
import os
import signal
import unittest

from tests import support
from tests.support import LINUX

if LINUX:
    from conmux import proto
    from conmux.client_layout import Layout


@unittest.skipUnless(LINUX, "Linux only")
class Sync(unittest.TestCase):
    def setUp(self):
        self.env = support.TempEnv()
        self.addCleanup(self.env.close)
        self.home = os.path.join(self.env.root, "home")
        os.mkdir(self.home, 0o700)
        self.srv = support.ServerProc(self.env, "t", extra_env={
            "SHELL": "/bin/sh", "HOME": self.home, "PS1": "$ ", "ENV": "", "CONUI_NO_BELL": "1"})
        self.addCleanup(self.srv.stop)
        self.addCleanup(support.kill_conmux, self.env.runtime)
        self.c = self.client(size=(120, 40), new=True)
        res = self.c.ok("new", self.spawn(command=["cat", "-v"]))
        self.a = res["pane"]
        self.b = self.c.ok("split", self.spawn(dir="h", command=[
            "sh", "-c", "printf '\\033[?1h\\033[?2004h'; exec cat -v"]))["pane"]
        self.d = self.c.ok("split", self.spawn(dir="v", command=["cat", "-v"]))["pane"]
        self.c.wait(lambda: len(Layout(self.c.layout).rects) == 3)
        self.panes = [self.a, self.b, self.d]
        self.c.wait(lambda: all(p in self.c.mirrors for p in self.panes), what="a frame per pane")

    def client(self, **hello):
        c = support.RawClient(self.srv.socket)
        self.addCleanup(c.close)
        c.hello(**hello)
        return c

    def spawn(self, **extra):
        return support.spawn(self.env, cwd=self.home, **extra)

    def flags(self):
        return dict((p["id"], p["flags"]) for p in self.c.layout["panes"])

    def synced(self):
        return sorted(p for p, f in self.flags().items() if f & proto.PF_SYNC)

    def lines(self, pane):
        return [l for l in self.c.text(pane) if l]

    def test_off_by_default(self):
        self.assertEqual(self.synced(), [])
        self.c.type(self.a, "alone\r")
        self.c.wait_text(self.a, "alone")
        self.c.drain(0.2)
        self.assertNotIn("alone", self.c.screen(self.b))
        self.assertNotIn("alone", self.c.screen(self.d))

    def test_typing_goes_to_every_pane_of_the_window(self):
        res = self.c.ok("sync-panes", {})                       # toggle on
        self.assertEqual(res["panes"], sorted(self.panes))
        self.c.wait(lambda: self.synced() == sorted(self.panes))
        self.c.type(self.a, "same-text\r")
        for p in self.panes:
            self.c.wait_text(p, "same-text")
        res = self.c.ok("sync-panes", {})                       # toggle off
        self.assertEqual(res["panes"], [])
        self.c.wait(lambda: self.synced() == [])
        self.c.type(self.a, "only-here\r")
        self.c.wait_text(self.a, "only-here")
        self.c.drain(0.2)
        self.assertNotIn("only-here", self.c.screen(self.b))

    def test_each_pane_gets_the_key_encoded_for_its_own_modes(self):
        self.c.ok("sync-panes", {"on": True})
        self.c.wait(lambda: len(self.synced()) == 3)
        # B asked for application cursor keys (DECCKM): ESC O A; A and D did not
        self.c.wait(lambda: self.c.mirrors.get(self.b) is not None)
        seq = self.c.key(self.a, "UP")
        seq = self.c.key(self.a, "ENTER")
        self.c.wait_text(self.a, "^[[A")
        self.c.wait_text(self.d, "^[[A")
        self.c.wait_text(self.b, "^[OA")
        self.assertNotIn("^[OA", self.c.screen(self.a))
        self.assertNotIn("^[[A", self.c.screen(self.b))

    def test_paste_is_wrapped_only_where_the_pane_asked_for_it(self):
        self.c.ok("sync-panes", {"on": True})
        self.c.wait(lambda: len(self.synced()) == 3)
        self.c.paste(self.a, "pasted-one\npasted-two")
        self.c.key(self.a, "ENTER")
        self.c.wait_text(self.b, "^[[200~pasted-one")           # bracketed paste on in B
        self.c.wait_text(self.a, "pasted-two")
        self.assertNotIn("^[[200~", self.c.screen(self.a))
        self.assertNotIn("^[[200~", self.c.screen(self.d))

    def test_chosen_panes_only(self):
        res = self.c.ok("sync-panes", {"panes": [self.a, self.d]})
        self.assertEqual(res["panes"], sorted([self.a, self.d]))
        self.c.wait(lambda: self.synced() == sorted([self.a, self.d]))
        self.c.type(self.d, "chosen\r")                          # typed in a member
        self.c.wait_text(self.a, "chosen")
        self.c.wait_text(self.d, "chosen")
        self.c.type(self.b, "outsider\r")                        # typed outside: stays there
        self.c.wait_text(self.b, "outsider")
        self.c.drain(0.2)
        self.assertNotIn("outsider", self.c.screen(self.a))
        self.assertNotIn("chosen", self.c.screen(self.b))

    def test_one_pane_at_a_time(self):
        res = self.c.ok("sync-pane", {"pane": self.a})
        self.assertEqual(res["panes"], [self.a])
        self.c.drain(0.1)
        self.assertEqual(self.synced(), [])                      # a group of one is not active
        self.c.type(self.a, "solo\r")
        self.c.wait_text(self.a, "solo")
        res = self.c.ok("sync-pane", {"pane": self.b})
        self.assertEqual(res["panes"], sorted([self.a, self.b]))
        self.c.wait(lambda: self.synced() == sorted([self.a, self.b]))
        res = self.c.ok("sync-pane", {"pane": self.a})           # toggle: leaves
        self.assertEqual(res["panes"], [self.b])
        self.c.wait(lambda: self.synced() == [])

    def test_bad_arguments(self):
        for args in ({"panes": [99]}, {"panes": "x"}, {"panes": [self.a]}, {"on": "yes"}):
            ok, res = self.c.command("sync-panes", args)
            self.assertFalse(ok, args)
        self.assertEqual(self.synced(), [])

    def test_read_only_client_cannot_switch_it_and_its_keys_do_not_arrive(self):
        self.c.ok("sync-panes", {"on": True})
        ro = self.client(readonly=True)
        ok, res = ro.command("sync-panes", {"on": False})
        self.assertEqual((ok, res["error"]), (False, "read-only"))
        ok, res = ro.command("sync-pane", {"pane": self.a})
        self.assertEqual(res["error"], "read-only")
        ro.type(self.a, "from-ro\r")
        self.c.drain(0.3)
        for p in self.panes:
            self.assertNotIn("from-ro", self.c.screen(p))
        self.assertEqual(len(self.synced()), 3)

    def test_a_pane_that_ends_by_itself_switches_it_off(self):
        self.c.ok("sync-panes", {"on": True})
        self.c.wait(lambda: len(self.synced()) == 3)
        pid = [p for p in self.c.ok("list-panes", {})["panes"] if p["id"] == self.b][0]["pid"]
        os.kill(pid, signal.SIGKILL)
        self.c.wait(lambda: self.synced() == [], what="sync off")
        self.c.wait(lambda: any("synchronized input off" in t[2] for t in self.c.toasts),
                    what="the toast")
        # the rest still run, now separately
        self.c.type(self.a, "after-off\r")
        self.c.wait_text(self.a, "after-off")
        self.c.drain(0.2)
        self.assertNotIn("after-off", self.c.screen(self.d))

    def test_closing_a_pane_yourself_keeps_the_rest(self):
        self.c.ok("sync-panes", {"on": True})
        self.c.wait(lambda: len(self.synced()) == 3)
        self.c.ok("kill-pane", {"pane": self.d})
        self.c.wait(lambda: self.synced() == sorted([self.a, self.b]))
        self.c.ok("kill-pane", {"pane": self.b})                  # a group of one is gone
        self.c.wait(lambda: self.synced() == [])

    def test_a_split_does_not_join_the_group(self):
        self.c.ok("sync-panes", {"on": True})
        self.c.wait(lambda: len(self.synced()) == 3)
        new = self.c.ok("split", self.spawn(dir="v", pane=self.a, command=["cat", "-v"]))["pane"]
        self.c.wait(lambda: new in Layout(self.c.layout).rects)
        self.assertEqual(self.synced(), sorted(self.panes))
        self.c.type(self.a, "not-for-new\r")
        for p in self.panes:
            self.c.wait_text(p, "not-for-new")
        self.c.drain(0.2)
        self.assertNotIn("not-for-new", self.c.screen(new))

    def test_other_windows_are_not_affected(self):
        w1 = self.c.layout["active_window"]
        other = self.c.ok("new-window", self.spawn(command=["cat", "-v"]))
        self.c.ok("select-window", {"window": w1})
        self.c.wait(lambda: self.c.layout["active_window"] == w1)
        self.c.ok("sync-panes", {"on": True})
        self.c.type(self.a, "window-one\r")
        for p in self.panes:
            self.c.wait_text(p, "window-one")
        self.c.ok("select-window", {"window": [w["id"] for w in self.c.layout["windows"]
                                               if w["id"] != w1][0]})
        self.c.wait(lambda: other["pane"] in self.c.mirrors, what="the other window's frame")
        self.c.drain(0.2)
        self.assertNotIn("window-one", self.c.screen(other["pane"]))
        self.assertEqual(self.synced(), sorted(self.panes))          # the group stays with window one


@unittest.skipUnless(LINUX, "Linux only")
class SyncWithFileManager(unittest.TestCase):
    """A file-manager pane has no process and its input is a client-side UI:
    it is never part of a synchronized group."""

    def setUp(self):
        self.env = support.TempEnv()
        self.addCleanup(self.env.close)
        self.home = os.path.join(self.env.root, "home")
        os.mkdir(self.home, 0o700)
        self.srv = support.ServerProc(self.env, "t", extra_env={
            "SHELL": "/bin/sh", "HOME": self.home, "PS1": "$ ", "ENV": "", "CONUI_NO_BELL": "1"})
        self.addCleanup(self.srv.stop)
        self.addCleanup(support.kill_conmux, self.env.runtime)
        self.c = support.RawClient(self.srv.socket)
        self.addCleanup(self.c.close)
        self.c.hello(size=(120, 40), new=True)
        self.a = self.c.ok("new", support.spawn(self.env, cwd=self.home, command=["cat", "-v"]))["pane"]
        self.f = self.c.ok("fm-new", support.spawn(self.env, cwd="/tmp"))["pane"]
        self.b = self.c.ok("split", support.spawn(self.env, cwd=self.home, pane=self.a, dir="v",
                                                  command=["cat", "-v"]))["pane"]
        self.c.wait(lambda: len(Layout(self.c.layout).rects) == 3)

    def synced(self):
        return sorted(p["id"] for p in self.c.layout["panes"] if p["flags"] & proto.PF_SYNC)

    def test_the_window_group_leaves_the_fm_pane_out(self):
        res = self.c.ok("sync-panes", {"on": True})
        self.assertEqual(res["panes"], sorted([self.a, self.b]))
        self.c.wait(lambda: self.synced() == sorted([self.a, self.b]))
        self.c.type(self.a, "both\r")
        self.c.wait_text(self.b, "both")

    def test_naming_an_fm_pane_is_refused(self):
        for cmd, args in (("sync-panes", {"panes": [self.a, self.f]}),
                          ("sync-pane", {"pane": self.f})):
            ok, res = self.c.command(cmd, args)
            self.assertEqual((ok, res["error"]), (False, "bad-args"), cmd)
            self.assertIn("file-manager", res["message"])
        self.assertEqual(self.synced(), [])

    def test_one_process_pane_and_an_fm_pane_are_not_a_group(self):
        self.c.ok("kill-pane", {"pane": self.b})
        ok, res = self.c.command("sync-panes", {"on": True})
        self.assertFalse(ok)
        self.assertIn("two or more", res["message"])


if __name__ == "__main__":
    unittest.main()
