"""X4.1: several clients on one session.

Three clients of different sizes on one session (a RawClient, the real
headless ClientApp and a read-only RawClient in another process): all see
the same content, typing in one is seen by all, the read-only one cannot
type, ``kill -9`` of one leaves the others running and frees it; the
wide/narrow switch keeps every cell; a client that stops reading does not
grow the server or slow the others; ``detach-client`` for another client;
``list-clients``; reconnect after a socket hiccup; exit when the server is
really gone."""
import os
import signal
import socket
import sys
import time
import unittest

from tests import support
from tests.multi_support import MultiTest, clients, run_for
from tests.support import LINUX

if LINUX:
    from conmux import proto

# six lines of 110 distinct characters, then the program waits (it ignores
# SIGWINCH, so a resize redraws nothing)
WIDE = (r"import os" "\n"
        r"for i in range(6):" "\n"
        r"    os.write(1, (''.join(chr(65 + (i + j) % 26) for j in range(110)) + '\r\n').encode())" "\n"
        r"os.read(0, 1)")


def wide_line(i):
    return "".join(chr(65 + (i + j) % 26) for j in range(110))


class ThreeClients(MultiTest):
    def test_three_clients_of_different_sizes(self):
        a = self.raw((100, 31))
        p = self.new(a, ["cat"])
        app = self.app((80, 25))
        self.wait_app(app, lambda: self.app_lines(app, p) is not None, "the app's keyframe")
        n_fds = self.fds()
        ro = self.proc((60, 21), readonly=True)
        self.assertTrue(ro.welcome["session"])
        ids = clients(a)
        self.assertEqual(len(ids), 3)
        self.assertEqual(sorted((o["size"][0], o["readonly"]) for o in ids.values()),
                         [(60, True), (80, False), (100, False)])
        self.assertFalse(any(o["active"] for o in ids.values() if o["readonly"]))

        def same_everywhere(first):
            """Wait until the pane starts with the lines ``first`` (the
            echo and cat's copy), then every client shows the same."""
            a.wait(lambda: p in a.mirrors and a.text(p)[:len(first)] == first,
                   what="%r" % first)
            self.settle(a, p)
            want = a.text(p)
            self.wait_app(app, lambda: self.app_lines(app, p) == want,
                          "the app to show %r" % first, others=[a])
            ro.call({"op": "wait_lines", "pane": p, "lines": want})
            self.assertEqual(ro.call({"op": "text", "pane": p})["text"], want)
            return want

        # typing in the raw client: seen by all (it is the active one now)
        a.type(p, "from-a\r")
        same_everywhere(["from-a", "from-a"])
        a.wait(lambda: a.layout["size"] == [100, 30])
        # typing in the app: seen by all, the panes follow its size
        for k in list("from-app") + ["ENTER"]:
            app._dispatch(k)
        app.conn.flush()
        same_everywhere(["from-a", "from-a", "from-app", "from-app"])
        a.wait(lambda: a.layout["size"] == [80, 24])

        # the read-only client cannot type, nor run a command
        ro.call({"op": "key", "pane": p, "key": "x"})
        res = ro.call({"op": "command", "name": "split", "args": support.spawn(self.env)})
        self.assertEqual((res["ok"], res["result"]["error"]), (False, "read-only"))
        a.type(p, "Z")
        a.wait_text(p, "Z")
        self.round_trip(a)
        cap = a.ok("capture-pane", {"pane": p})["lines"]
        self.assertEqual(cap[4], "Z")
        self.assertNotIn("x", "".join(cap))
        self.assertEqual(len(a.ok("list-panes")["panes"]), 1)

        # kill -9 of one client: the others go on, its state and fds are freed
        ro.kill()
        self.round_trip(a)
        self.assertEqual(len(clients(a)), 2)
        self.assertEqual(a.ok("stats")["clients"], 2)
        self.assertEqual(self.fds(), n_fds)
        a.type(p, "\rafter-kill\r")
        self.wait_app(app, lambda: "after-kill" in (self.app_lines(app, p) or []),
                      "typing after the kill", others=[a])

    def test_wide_narrow_switch_loses_no_cell(self):
        a = self.raw((120, 31))
        p = self.new(a, [sys.executable, "-c", WIDE])
        a.wait_text(p, wide_line(5)[:30])
        self.settle(a, p)
        before = a.text(p)
        self.assertEqual(before[:6], [wide_line(i) for i in range(6)])
        # the narrow client attaches: it is the latest active one
        app = self.app((60, 25))
        a.wait(lambda: a.layout["size"] == [60, 24] and a.mirrors[p].cols == 60,
               what="the narrow size")
        self.wait_app(app, lambda: (self.app_lines(app, p) or [""])[0] == wide_line(0)[:60],
                      "the narrow grid")
        self.assertEqual(self.app_lines(app, p)[:6], [wide_line(i)[:60] for i in range(6)])
        self.assertEqual(a.text(p)[:6], [wide_line(i)[:60] for i in range(6)])
        for _ in range(2):
            # the wide one is active again: every cell is back
            a.resize(120, 31)
            a.wait(lambda: a.mirrors[p].cols == 120 and a.mirrors[p].height == 30,
                   what="the wide size")
            self.settle(a, p)
            self.assertEqual(a.text(p), before)
            # the narrow client gets the wide pane (letterboxed: clipped)
            self.wait_app(app, lambda: (self.app_lines(app, p) or [""])[0] == wide_line(0),
                          "the wide grid in the narrow client", others=[a])
            self.assertEqual(app.layout.cols, 120)
            # and the narrow one again
            app.conn.resize(*app.client_size())
            app.conn.flush()
            a.wait(lambda: a.mirrors[p].cols == 60, what="the narrow size again")
            self.settle(a, p)
            self.assertEqual(a.text(p)[:6], [wide_line(i)[:60] for i in range(6)])

    def test_a_client_that_stops_reading(self):
        a = self.raw((120, 41))
        p = self.new(a, ["yes"])
        app = self.app((120, 41))
        stalled = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(stalled.close)
        stalled.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        stalled.connect(self.srv.socket)
        stalled.sendall(proto.pack(proto.HELLO, proto.encode_hello({"size": [80, 25]})))
        got = []
        orig = app.pane_rows
        app.pane_rows = lambda pane, frame: (got.append(1), orig(pane, frame))
        a.drain(0.3, limit=1.0)
        r1 = support.rss_kb(self.srv.pid)
        na, napp = len(a.frames), len(got)
        run_for(3.0, app, [a])
        r2 = support.rss_kb(self.srv.pid)
        fa, fapp = (len(a.frames) - na) / 3.0, (len(got) - napp) / 3.0
        sys.stderr.write("\n[one of three clients stalled, yes for 3 s: RSS %d -> %d kB; "
                         "frames/s %.0f and %.0f] " % (r1, r2, fa, fapp))
        self.assertGreater(fa, 15)
        self.assertGreater(fapp, 15)
        # a queue for the stalled client would grow by tens of MB in 3 s of
        # `yes`; what may grow is the pane's own history up to its 2 MiB
        # budget, which the Rust emulator fills inside these 3 s
        self.assertLess(r2 - r1, 8000)


class DetachAndList(MultiTest):
    def test_detach_another_client_and_list_clients(self):
        a = self.raw((90, 25))
        p = self.new(a, ["cat"])
        b = self.raw((70, 20), readonly=True)
        app = self.app((80, 25))
        self.wait_app(app, lambda: self.app_lines(app, p) is not None, "the app's keyframe")
        ids = clients(a)
        me = a.welcome["client_id"]
        self.assertEqual(sorted(ids), sorted([me, b.welcome["client_id"],
                                              app.conn.welcome["client_id"]]))
        self.assertTrue(ids[me]["self"])
        self.assertTrue(ids[b.welcome["client_id"]]["readonly"])
        self.assertTrue(ids[app.conn.welcome["client_id"]]["active"])
        self.assertEqual(sum(o["active"] for o in ids.values()), 1)
        self.assertEqual(ids[me]["session"], a.layout["session"]["name"])
        self.assertEqual(ids[me]["pid"], __import__("os").getpid())
        # read-only: may detach itself only
        ok, res = b.command("detach-client", {"client": me})
        self.assertEqual((ok, res["error"]), (False, "read-only"))
        ok, res = b.command("list-clients")
        self.assertEqual((ok, res["error"]), (False, "read-only"))
        # another client: ERROR E_DETACHED, closed
        a.ok("detach-client", {"client": b.welcome["client_id"]})
        b.wait(lambda: b.closed, what="b closed")
        self.assertEqual(b.error[0], proto.E_DETACHED)
        # the app ends with a message, status 0, and does not reconnect
        a.ok("detach-client", {"client": app.conn.welcome["client_id"]})
        end = time.monotonic() + 15
        while app.exit_message is None and time.monotonic() < end:
            import select
            select.select([app.conn.sock], [], [], 0.2)
            app.on_readable()
        self.assertEqual(app.exit_status, 0)
        self.assertTrue(app.exit_message.startswith("[detached by client %d" % me),
                        app.exit_message)
        self.assertEqual(app.reconnects, 0)
        self.round_trip(a)
        self.assertEqual(list(clients(a)), [me])
        ok, res = a.command("detach-client", {"client": 9999})
        self.assertEqual((ok, res["error"]), (False, "failed"))
        # list-clients: all, or by session
        other = self.raw((80, 25), mode="control")
        self.assertEqual(len(clients(other, all=True)), 2)
        self.assertEqual(list(clients(other)), [me])


class Reconnect(MultiTest):
    def test_reconnect_after_a_socket_hiccup(self):
        a = self.raw((90, 25))
        p = self.new(a, ["cat"])
        app = self.app((80, 25))
        self.wait_app(app, lambda: self.app_lines(app, p) is not None, "the app's keyframe")
        for k in list("one") + ["ENTER"]:
            app._dispatch(k)
        app.conn.flush()
        self.wait_app(app, lambda: "one" in self.app_lines(app, p), "the echo")
        old = app.conn.welcome["client_id"]
        old_conn = app.conn
        # the client's side of the socket goes away; the server is alive
        app.conn.sock.shutdown(socket.SHUT_RDWR)
        self.wait_app(app, lambda: app.reconnects == 1 and app.conn is not old_conn
                      and app.layout is not None and self.app_lines(app, p) is not None
                      and "one" in self.app_lines(app, p), "the reconnect")
        self.assertIsNone(app.exit_message)
        self.assertEqual(app.layout.session_name, a.layout["session"]["name"])
        new = app.conn.welcome["client_id"]
        self.assertNotEqual(new, old)
        self.round_trip(a)
        self.assertEqual(sorted(clients(a)), sorted([a.welcome["client_id"], new]))
        # a full frame was sent on the new connection, and typing works again
        for k in list("two") + ["ENTER"]:
            app._dispatch(k)
        app.conn.flush()
        a.wait_text(p, "two")

    def test_exit_when_the_server_is_really_gone(self):
        a = self.raw((90, 25))
        p = self.new(a, ["cat"])
        app = self.app((80, 25))
        self.wait_app(app, lambda: self.app_lines(app, p) is not None, "the app's keyframe")
        a.close()
        host = self.srv.host_pid()                  # X9: the PTY host would restart it
        if host is not None:
            os.kill(host, signal.SIGKILL)
            support.wait_exit(host)
        self.srv.proc.kill()                        # SIGKILL: no ERROR is sent
        self.srv.wait()
        end = time.monotonic() + 15
        import select
        while app.exit_message is None and time.monotonic() < end:
            select.select([app.conn.sock], [], [], 0.2)
            app.on_readable()
        self.assertEqual(app.exit_status, 1)
        self.assertTrue(app.exit_message.startswith("conmux: "), app.exit_message)
        self.assertNotIn("\n", app.exit_message)
        self.assertEqual(app.reconnects, 0)


if __name__ == "__main__":
    unittest.main()
