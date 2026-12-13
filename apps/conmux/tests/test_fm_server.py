"""F3.1 / F3.2 in the server, through a real server and raw protocol
clients: the file-manager pane kind in the layout, its model (FM / FM_STATE:
get, patches, broadcast, acknowledgement, read-only, malformed patches),
the listing queries F3 adds to FS_LIST (LS_FIND, LS_PREFIX, LS_NAMES) and
WR_MKDIR, and the companion shell: started on first use, ``cd`` in it moves
the panel, a panel move types a quoted ``cd`` only into an empty line,
names that need quoting, insert, the shell exiting."""
import os
import select
import unittest

from tests import support
from tests.support import LINUX

if LINUX:
    from conmux import fm_model as M
    from conmux import proto
    from tests.fs_support import FsClient, Tree

#: a directory name with a space, a single quote and a byte that is not UTF-8
WEIRD = b"sp ace'q\xffx"


def pause(secs):
    r, w = os.pipe()
    try:
        select.select([r], [], [], secs)
    finally:
        os.close(r)
        os.close(w)


class FmRaw(FsClient if LINUX else object):
    """An FsClient that also speaks FM / FM_STATE."""

    def __init__(self, path):
        FsClient.__init__(self, path)
        self.states = []            # (req, pane, rev, kind, from, body)
        self.models = {}            # pane -> model as this client follows it

    def _handle(self, mtype, payload):
        if mtype == proto.FM_STATE:
            st = proto.decode_fm_state(payload)
            self.states.append(st)
            req, pane, rev, kind, origin, body = st
            if kind == proto.FMS_FULL:
                self.models[pane] = body
            elif kind == proto.FMS_PATCH and pane in self.models:
                M.apply_patch(self.models[pane], body, server=True)
        else:
            FsClient._handle(self, mtype, payload)

    def fm(self, pane, op, body=None):
        req = self.next_req()
        self.send(proto.FM, proto.encode_fm(req, pane, op, body))
        return req

    def answer(self, req):
        self.wait(lambda: any(s[0] == req for s in self.states), what="FM_STATE %d" % req)
        return [s for s in self.states if s[0] == req][-1]

    def get(self, pane):
        return self.answer(self.fm(pane, proto.FM_GET))[5]

    def set(self, pane, patch):
        return self.answer(self.fm(pane, proto.FM_SET, patch))


@unittest.skipUnless(LINUX, "Linux only")
class FmTest(unittest.TestCase):
    def setUp(self):
        self.env = support.TempEnv()
        self.addCleanup(self.env.close)
        self.tree = Tree(prefix="conmux-fm-")
        self.addCleanup(self.tree.close)
        self.home = os.path.join(self.env.root, "home")
        os.mkdir(self.home, 0o700)
        self.srv = support.ServerProc(self.env, "fm", extra_env={
            "SHELL": "/bin/sh", "ENV": "", "PS1": "$ ", "HOME": self.home, "LANG": "C.UTF-8"})
        self.addCleanup(self.srv.stop)

    def client(self, session=None, readonly=False, caps=None):
        c = FmRaw(self.srv.socket)
        self.addCleanup(c.close)
        c.hello(mode="attach", session=session, readonly=readonly, caps=caps)
        return c

    def session(self):
        """An attached client with a session of one shell pane and an fm pane
        right of it (both panels in the tree's root)."""
        c = self.client()
        c.ok("new", support.spawn(self.env, command=["sh"], name="w"))
        c.wait(lambda: c.layout is not None)
        res = c.ok("fm-new", {"cwd": self.tree.root, "env": []})
        c.wait(lambda: any(p.get("kind") == "fm" for p in c.layout["panes"]))
        return c, res["pane"]


class PaneKind(FmTest):
    def test_fm_pane_in_the_layout_and_list_panes(self):
        c, fm = self.session()
        panes = {p["id"]: p for p in c.layout["panes"]}
        self.assertEqual(panes[fm]["kind"], "fm")
        self.assertNotIn("kind", [k for p in panes.values() if p["id"] != fm for k in p])
        lp = {p["id"]: p for p in c.ok("list-panes")["panes"]}
        self.assertEqual(lp[fm]["kind"], "fm")
        self.assertEqual(lp[fm]["pid"], 0)                      # no process yet
        self.assertEqual([p["kind"] for i, p in lp.items() if i != fm], ["pty"])
        # zoom, resize, select, split work as for any pane
        self.assertTrue(c.ok("zoom-pane", {"pane": fm})["zoomed"])
        c.ok("zoom-pane", {"pane": fm, "on": False})
        c.ok("resize-pane", {"pane": fm, "dx": -3})
        c.ok("select-pane", {"pane": fm})
        sp = c.ok("split", support.spawn(self.env, command=["sh"], pane=fm, dir="v"))
        c.ok("kill-pane", {"pane": sp["pane"]})
        win = c.ok("fm-new", {"window": True, "cwd": self.tree.root})
        c.wait(lambda: len(c.layout["windows"]) == 2)
        self.assertEqual([w["name"] for w in c.layout["windows"]][1], "files")
        c.ok("kill-pane", {"pane": fm})
        c.wait(lambda: fm not in [p["id"] for p in c.layout["panes"]])
        self.assertIn(win["pane"], [p["id"] for p in c.layout["panes"]])

    def test_bad_arguments(self):
        c, fm = self.session()
        ok, res = c.command("fm-new", {"cwd": "relative"})
        self.assertFalse(ok)
        self.assertEqual(res["error"], "bad-args")
        ok, res = c.command("fm-new", {"dir": "x"})
        self.assertFalse(ok)


class Model(FmTest):
    def test_get_set_broadcast_and_ack(self):
        c, fm = self.session()
        m = c.get(fm)
        self.assertEqual(m["sides"][0]["path"], self.tree.root)
        self.assertEqual(m["sides"][1]["path"], self.tree.root)
        self.assertFalse(m["shell"])
        d = self.client(session="w")
        d.get(fm)
        patch = {"active": 1, "sides": {"0": {"cursor": "a", "sort": "size", "view": "brief",
                                              "sel": {"a": 1, "b": None}}}}
        req, pane, rev, kind, origin, body = c.set(fm, patch)
        self.assertEqual((pane, kind), (fm, proto.FMS_PATCH))
        self.assertEqual(origin, c.welcome["client_id"])
        d.wait(lambda: any(s[3] == proto.FMS_PATCH and s[2] == rev for s in d.states))
        theirs = [s for s in d.states if s[2] == rev][0]
        self.assertEqual(theirs[0], 0)                          # not their request
        self.assertEqual(theirs[5], body)
        self.assertEqual(d.models[fm], c.get(fm))
        st = c.ok("fm-state", {"pane": fm})
        self.assertEqual(st["model"]["sides"][0]["sel"], {"a": 1, "b": None})
        self.assertEqual(st["rev"], rev)
        # deltas
        c.set(fm, {"sides": {"0": {"sel_add": {"c": 3}, "sel_del": ["a"]}}})
        d.wait(lambda: d.models[fm]["sides"][0]["sel"] == {"b": None, "c": 3})

    def test_read_only_and_malformed(self):
        c, fm = self.session()
        r = self.client(session="w", readonly=True)
        before = r.get(fm)
        req, _p, _rev, kind, _o, body = r.set(fm, {"active": 1})
        self.assertEqual(kind, proto.FMS_FULL)                  # a resync, nothing changed
        self.assertEqual(body, before)
        self.assertEqual(c.ok("fm-state", {"pane": fm})["model"], before)
        req, _p, _rev, kind, _o, body = c.set(fm, {"sides": {"0": {"path": "relative"}}})
        self.assertEqual(kind, proto.FMS_FULL)
        c.wait(lambda: c.toasts, what="toast")
        self.assertIn("path", c.toasts[-1][2])
        _r, _p, _rev, kind, _o, body = c.answer(c.fm(9999, proto.FM_GET))
        self.assertEqual(kind, proto.FMS_GONE)
        _r, _p, _rev, kind, _o, body = c.answer(c.fm(1, proto.FM_GET))  # a PTY pane
        self.assertEqual(kind, proto.FMS_GONE)

    def test_fm_needs_cap_fs(self):
        c, fm = self.session()
        old = self.client(session="w", caps=0)
        c.set(fm, {"active": 1})
        pause(0.2)
        old.pump(0.1)
        self.assertFalse([s for s in old.states])               # no FM_STATE to it
        old.send(proto.FM, proto.encode_fm(1, fm, proto.FM_GET))
        old.wait(lambda: old.error is not None or old.closed, what="refusal")
        self.assertEqual(old.error[0], proto.E_PROTOCOL)


class ListingQueries(FmTest):
    def test_find_prefix_names_mkdir(self):
        c = self.client()
        t = self.tree
        for n in ("alpha.txt", "Beta.c", "beta.h", "gamma.txt", "zeta"):
            t.file(n, b"x")
        os.mkdir(t.bpath("dir.txt"))
        os.mkdir(os.path.join(t.broot, WEIRD))
        res = c.open(t.root)
        lid = res["listing"]
        c.wait_done(lid)
        names = [r[0] for r in c.rows(lid)]
        req = c.next_req()
        ok, ans = c.result(proto.FS_LIST, proto.encode_fs_find(req, lid, WEIRD), req)
        self.assertTrue(ok)
        self.assertEqual(names[ans["index"]], WEIRD)
        self.assertEqual(ans["version"], c.listing_events[lid][0])
        req = c.next_req()
        ok, ans = c.result(proto.FS_LIST, proto.encode_fs_find(req, lid, b"nope"), req)
        self.assertIsNone(ans["index"])
        # prefix: case folded, wrapping, backwards
        req = c.next_req()
        ok, ans = c.result(proto.FS_LIST, proto.encode_fs_prefix(req, lid, 0, "BE"), req)
        self.assertTrue(names[ans["index"]].lower().startswith(b"be"))
        first = ans["index"]
        req = c.next_req()
        ok, ans = c.result(proto.FS_LIST, proto.encode_fs_prefix(req, lid, first + 1, "be"), req)
        self.assertNotEqual(ans["index"], first)
        req = c.next_req()
        ok, ans = c.result(proto.FS_LIST, proto.encode_fs_prefix(req, lid, len(names) - 1, "al",
                                                                 True), req)
        self.assertEqual(names[ans["index"]], b"alpha.txt")
        # names: Far masks, directories in or out
        req = c.next_req()
        ok, ans = c.result(proto.FS_LIST, proto.encode_fs_names(req, lid, "*.txt"), req)
        self.assertEqual(sorted(ans["names"]), ["alpha.txt", "dir.txt", "gamma.txt"])
        req = c.next_req()
        ok, ans = c.result(proto.FS_LIST, proto.encode_fs_names(req, lid, "*.txt|g*",
                                                                proto.LN_FILES), req)
        self.assertEqual(ans["names"], ["alpha.txt"])
        req = c.next_req()
        ok, ans = c.result(proto.FS_LIST, proto.encode_fs_names(req, lid, "*.*"), req)
        self.assertEqual(len(ans["names"]), len(names))
        self.assertIn(M.b2s(WEIRD), ans["names"])
        self.assertFalse(ans["truncated"])
        # mkdir
        path = t.broot + b"/new " + WEIRD
        req = c.next_req()
        ok, ans = c.result(proto.FS_WRITE, proto.encode_fs_mkdir(req, path, 0o755), req)
        self.assertTrue(ok, ans)
        self.assertTrue(os.path.isdir(path))
        req = c.next_req()
        ok, ans = c.result(proto.FS_WRITE, proto.encode_fs_mkdir(req, path), req)
        self.assertEqual(ans["error"], "exists")
        r = self.client(readonly=True)
        req = r.next_req()
        ok, ans = r.result(proto.FS_WRITE, proto.encode_fs_mkdir(req, path + b"2"), req)
        self.assertEqual(ans["error"], "read-only")


class Shell(FmTest):
    def started(self):
        c, fm = self.session()
        c.get(fm)
        c.fm(fm, proto.FM_SHELL)
        c.wait(lambda: c.models[fm]["shell"], what="shell started")
        st = c.ok("fm-state", {"pane": fm})
        pid = st["shell"]["pid"]
        self.assertTrue(pid)
        c.wait_text(fm, "$")
        return c, fm, pid

    def cwd(self, pid):
        return os.readlink(b"/proc/%d/cwd" % pid)

    def wait_cwd(self, c, pid, want, what="shell cwd"):
        """The shell's cwd is ``want`` (checked between short pumps: the
        cd may land after the last frame)."""
        import time
        end = time.monotonic() + support.TIMEOUT
        while self.cwd(pid) != want:
            if time.monotonic() > end:
                self.fail("%s: %r, not %r" % (what, self.cwd(pid), want))
            c.pump(0.05)

    def test_shell_follows_panel_and_panel_follows_shell(self):
        c, fm, pid = self.started()
        t = self.tree
        weird = os.path.join(t.broot, WEIRD)
        os.mkdir(weird)
        os.mkdir(t.bpath("sub"))
        self.assertEqual(self.cwd(pid), t.broot)
        lp = {p["id"]: p for p in c.ok("list-panes")["panes"]}
        self.assertEqual(lp[fm]["pid"], pid)
        # panel -> shell: a quoted cd, also for a name with a space, a quote
        # and a byte that is not UTF-8
        c.set(fm, {"sides": {"0": {"path": M.b2s(weird), "cursor": None, "sel": {}}}})
        self.wait_cwd(c, pid, weird)
        # shell -> panel
        c.type(fm, "cd ..\r")
        c.wait(lambda: c.models[fm]["sides"][0]["path"] == t.root, what="panel follows cd ..")
        self.assertEqual(c.models[fm]["sides"][0]["cursor"], M.b2s(WEIRD))
        c.type(fm, "cd sub\r")
        c.wait(lambda: c.models[fm]["sides"][0]["path"] == t.root + "/sub", what="panel in sub")
        # the other side becomes active: the shell follows it
        c.set(fm, {"active": 1})
        self.wait_cwd(c, pid, t.broot)
        c.type(fm, "cd sp*\r")                                 # a glob into the weird one
        c.wait(lambda: M.s2b(c.models[fm]["sides"][1]["path"]) == weird, what="glob cd")
        self.assertEqual(c.models[fm]["sides"][0]["path"], t.root + "/sub")

    def test_no_cd_into_a_half_typed_line(self):
        c, fm, pid = self.started()
        t = self.tree
        os.mkdir(t.bpath("other"))
        c.type(fm, "echo half-typed")
        c.wait_text(fm, "echo half-typed")
        c.set(fm, {"sides": {"0": {"path": t.root + "/other", "cursor": None, "sel": {}}}})
        pause(0.4)
        c.pump(0.1)
        self.assertEqual(self.cwd(pid), t.broot)               # not typed into the line
        self.assertFalse(c.ok("fm-state", {"pane": fm})["shell"]["line_empty"])
        c.key(fm, "ENTER")                                     # the command runs here...
        self.wait_cwd(c, pid, t.bpath("other"))                # ...then the owed cd
        c.wait_text(fm, "half-typed")
        self.assertEqual(c.models[fm]["sides"][0]["path"], t.root + "/other")

    def test_osc7_report_moves_the_panel(self):
        c, fm, pid = self.started()
        t = self.tree
        os.mkdir(t.bpath("o seven"))
        c.type(fm, "printf '\\033]7;file://host%s\\033\\\\'\r" % (t.root + "/o%%20seven"))
        c.wait(lambda: c.models[fm]["sides"][0]["path"] == t.root + "/o seven",
               what="panel follows OSC 7")
        self.assertEqual(self.cwd(pid), t.broot)               # the shell did not move

    def test_insert_and_exit(self):
        c, fm, pid = self.started()
        weird = os.path.join(self.tree.broot, WEIRD)
        os.mkdir(weird)
        c.type(fm, "cd ")
        c.fm(fm, proto.FM_INSERT, {"text": M.b2s(weird)})
        c.wait_text(fm, "printf")
        c.key(fm, "ENTER")
        c.wait(lambda: M.s2b(c.models[fm]["sides"][0]["path"]) == weird, what="cd by insert")
        c.type(fm, "exit\r")
        c.wait(lambda: not c.models[fm]["shell"], what="shell gone")
        self.assertTrue(support.wait_exit(pid, 10))
        self.assertIn(fm, [p["id"] for p in c.layout["panes"]])   # the pane stays
        c.wait_text(fm, "[shell exited]")
        c.fm(fm, proto.FM_SHELL)                                  # a new one on next use
        c.wait(lambda: c.models[fm]["shell"], what="second shell")
        pid2 = c.ok("fm-state", {"pane": fm})["shell"]["pid"]
        self.assertNotEqual(pid2, pid)
        self.assertEqual(self.cwd(pid2), weird)


if __name__ == "__main__":
    unittest.main()
