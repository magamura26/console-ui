"""X4.2 security checklist, server side: one server per name (the socket
file is removed only by the lock holder), malformed frames close only that
connection, the read-only rules, the peer check (points to the daemon
test)."""
import os
import socket
import subprocess
import sys
import unittest

from tests import support
from tests.multi_support import MultiTest, clients
from tests.support import LINUX, spawn

if LINUX:
    from conmux import proto


class SingleServer(MultiTest):
    name = "one"

    def test_socket_removed_only_by_lock_holder(self):
        ino = os.lstat(self.srv.socket).st_ino
        env = support.child_env(self.env)
        # a second server of that name: refused, the live socket untouched
        r = subprocess.run([sys.executable, "-m", "conmux.server", "--foreground",
                            "--name", self.name], env=env, capture_output=True, text=True,
                           timeout=60)
        self.assertEqual(r.returncode, 1)
        self.assertIn("already running", r.stderr)
        self.assertEqual(os.lstat(self.srv.socket).st_ino, ino)
        # a starter finds the lock held: it returns the running pid and
        # removes nothing
        r = subprocess.run([sys.executable, "-c",
                            "from conmux import server; print(server.start(%r))" % self.name],
                           env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual((r.returncode, int(r.stdout)), (0, self.srv.pid), r.stderr)
        self.assertEqual(os.lstat(self.srv.socket).st_ino, ino)
        c = self.raw(mode="control")
        self.assertEqual(c.welcome["pid"], self.srv.pid)
        # the lock holder removes only its own socket file: one put in its
        # place by someone else survives the server's exit
        aside = self.srv.socket + ".aside"
        os.rename(self.srv.socket, aside)
        other = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(other.close)
        other.bind(self.srv.socket)
        self.assertEqual(self.srv.stop(), 0)
        self.assertTrue(os.path.exists(self.srv.socket))
        self.assertNotEqual(os.lstat(self.srv.socket).st_ino, ino)

    def test_one_server_from_many_starters(self):
        """Points to the daemon test: 20 starters at once, one server."""
        from tests.test_server_daemon import TestStart
        self.assertTrue(hasattr(TestStart, "test_twenty_starters_one_server"))


class Protocol(MultiTest):
    def bad(self, data, hello=True):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(s.close)
        s.connect(self.srv.socket)
        r = proto.Reader()
        if hello:
            s.sendall(proto.pack(proto.HELLO, proto.encode_hello({"mode": "control"})))
        s.sendall(data)
        s.settimeout(support.TIMEOUT)
        got = []
        while True:
            try:
                b = s.recv(65536)
            except ConnectionResetError:
                break
            if not b:
                break
            r.feed(b)
            got.extend((t, bytes(p)) for t, p in r.messages())
        errors = [proto.decode_error(p)[0] for t, p in got if t == proto.ERROR]
        return errors

    def test_malformed_frames_close_only_that_connection(self):
        good = self.raw((80, 25))
        p = self.new(good, ["cat"])
        rss = support.rss_kb(self.srv.pid)
        cases = [
            proto.HEADER.pack(0xFFFFFFFF, proto.COMMAND),        # 4 GiB claimed
            proto.HEADER.pack(proto.MAX_PAYLOAD + 1, proto.INPUT),
            proto.HEADER.pack(0, 0x33),                          # unknown type
            proto.pack(proto.LAYOUT, b"{}"),                     # wrong direction
            proto.HEADER.pack(3, proto.INPUT) + b"\xff\xff\xff",  # truncated varint
            proto.HEADER.pack(4, proto.COMMAND) + b"\x01\x09ab",  # name past the end
            proto.HEADER.pack(6, proto.COMMAND) + b"\x01\x02ls{x",  # bad JSON
            proto.HEADER.pack(2, proto.RESIZE) + b"\x00\x00",    # size 0x0
        ]
        for data in cases:
            self.assertEqual(self.bad(data), [proto.E_PROTOCOL], data)
        self.assertEqual(self.bad(proto.pack(proto.COMMAND, proto.encode_command(1, "ls")),
                                  hello=False), [proto.E_PROTOCOL])
        # nothing was allocated for the claimed lengths, the server and the
        # other client go on
        self.assertLess(support.rss_kb(self.srv.pid) - rss, 8000)
        self.assertTrue(self.srv.alive())
        good.type(p, "still here")
        good.wait_text(p, "still here")
        self.assertEqual(list(clients(good)), [good.welcome["client_id"]])

    def test_length_checked_before_allocation(self):
        """Points to the reader test: a header claiming more than 16 MiB is
        refused before the buffer grows."""
        from tests.test_proto import TestReader
        self.assertTrue(hasattr(TestReader, "test_oversize_length_before_allocation"))


class ReadOnly(MultiTest):
    def test_read_only_rules(self):
        from conmux.core import READONLY_COMMANDS, Server
        a = self.raw((90, 25))
        p = self.new(a, ["cat"])
        ro = self.raw((40, 12), readonly=True)
        a.wait(lambda: a.layout["size"] == [90, 24])
        names = sorted([n[4:].replace("_", "-") for n in dir(Server) if n.startswith("cmd_")]
                       + ["ls"])
        self.assertIn("kill-server", names)
        refused = []
        allowed = tuple(sorted(READONLY_COMMANDS))      # one source of truth: core.READONLY_COMMANDS
        self.assertLessEqual({"detach-client", "refresh-client", "copy-range",
                              "capture-pane", "list-panes", "list-windows", "list-sessions", "ls",
                              "resolve-target", "subscribe", "unsubscribe", "stats", "pane-procs",
                              "search-all", "search-cancel",
                              "prompt-mark", "command-output", "shell-state"}, set(allowed))
        for name in names:
            if name in allowed:
                continue
            ok, res = ro.command(name, spawn(self.env, pane=p) if name in
                                 proto.SPAWN_COMMANDS else {"pane": p})
            if not ok and res["error"] == "read-only":
                refused.append(name)
        self.assertEqual(refused, [n for n in names if n not in allowed])
        # copy-range reads what SCROLLBACK_REQ reads: allowed
        ok, res = ro.command("copy-range", {"pane": p, "line0": 0, "line1": 0})
        self.assertTrue(ok, res)
        self.assertTrue(self.srv.alive())
        self.assertEqual(len(a.ok("list-panes")["panes"]), 1)
        # what it may do: a keyframe of what it sees, history pages
        self.assertTrue(ro.command("refresh-client")[0])
        a.type(p, "line\r")
        ro.wait_text(p, "line")
        page, err = ro.page(p, 0, 5)
        self.assertIsNone(err)
        # INPUT is dropped: keys, pastes, mouse, focus
        ro.key(p, "x")
        ro.paste(p, "pasted")
        ro.input(p, ("MOUSE_DOWN", 1, 1, 0))
        ro.input(p, "FOCUS_IN")
        # RESIZE does not make it the active client
        ro.resize(30, 10)
        a.type(p, "Z")
        a.wait_text(p, "Z")
        self.round_trip(a)
        text = "".join(a.ok("capture-pane", {"pane": p})["lines"])
        self.assertNotIn("x", text)
        self.assertNotIn("pasted", text)
        self.assertEqual(a.layout["size"], [90, 24])
        self.assertFalse(clients(a)[ro.welcome["client_id"]]["active"])
        # and it may detach itself
        self.assertTrue(ro.command("detach-client")[0])
        ro.wait(lambda: ro.closed, what="ro closed")


class PeerCredentials(unittest.TestCase):
    def test_peer_check_on_every_accept(self):
        """Points to the daemon test: a peer of another uid is closed after
        SO_PEERCRED, its HELLO never read."""
        from tests.test_server_daemon import TestInProcess
        self.assertTrue(hasattr(TestInProcess, "test_peer_of_another_uid_refused_before_any_read"))


if __name__ == "__main__":
    unittest.main()
