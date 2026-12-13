"""F7.8 without a server or ssh (runs on Windows too): the model's ``remote``
field, the checks on names and links from another host, the ssh command line
of a remote panel, the hosts file, the registry entries, and the client's
reaction to a model that says a side is on another host."""
import os
import tempfile
import unittest

from tests.test_client_fm import ctl_of, fm_client, settle  # noqa: F401

from conmux import client_remote as CR
from conmux import client_xfer as X
from conmux import fm_model as M
from conmux import proto as P
from conmux import sshlink
from conmux import usermenu as U


def spec(host="u@h.example", server="default", by=0):
    return {"host": host, "server": server, "by": by}


class Model(unittest.TestCase):
    def test_remote_spec_accepts_a_plain_host_and_refuses_what_ssh_could_misread(self):
        self.assertEqual(M.remote_spec(spec()), spec())
        self.assertIsNone(M.remote_spec(None))
        for bad in ("host", {}, {"host": "h"}, {"host": "-oProxyCommand=x", "server": "d"},
                    {"host": "a b", "server": "d"}, {"host": "h", "server": "../s"},
                    {"host": "h", "server": "d", "by": -1}, {"host": "h", "server": "d", "by": True},
                    {"host": "h", "server": "d", "by": 0, "extra": 1},
                    {"host": "h\nx", "server": "d"}, {"host": "h" * 300, "server": "d"}):
            with self.assertRaises(M.PatchError, msg=repr(bad)):
                M.remote_spec(bad)

    def test_a_patch_carries_remote_and_the_diff_finds_it(self):
        a = M.new_model("/x", "/y")
        b = M.copy_model(a)
        b["sides"][1]["remote"] = spec(by=3)
        patch = M.diff(a, b)
        self.assertEqual(patch, {"sides": {"1": {"remote": spec(by=3)}}})
        M.apply_patch(a, patch)
        self.assertEqual(a["sides"][1]["remote"], spec(by=3))
        self.assertEqual(M.diff(a, b), {})
        self.assertIn("1.remote", M.patch_fields(patch))
        with self.assertRaises(M.PatchError):
            M.apply_patch(a, {"sides": {"1": {"remote": {"host": "-x", "server": "d"}}}})

    def test_check_model_keeps_remote_and_old_models_get_none(self):
        m = M.new_model("/x")
        m["sides"][1]["remote"] = spec()
        self.assertEqual(M.check_model(m)["sides"][1]["remote"], spec())
        old = M.new_model("/x")
        del old["sides"][0]["remote"]
        del old["sides"][1]["remote"]
        self.assertIsNone(M.check_model(old)["sides"][0]["remote"])


class Names(unittest.TestCase):
    def test_a_name_is_one_component_or_it_is_not_used(self):
        for good in (b"a", b"sp ace", b"nl\nx", b"bad\xff", b"-dash", b".hidden", b"..x", b"a" * 255):
            self.assertTrue(X.safe_name(good), good)
        for bad in (b"", b".", b"..", b"a/b", b"/abs", b"../x", b"a\0b", b"a" * 256, b"L" * 65535,
                    b"x" * 70000, "str", None):
            self.assertFalse(X.safe_name(bad), repr(bad)[:40])

    def test_a_link_is_made_only_when_it_stays_inside_the_item(self):
        for rel, target, ok in (
                (b"l", b"f", True), (b"d/l", b"f", True), (b"d/l", b"../f", True),
                (b"d/e/l", b"../../f", True), (b"d/e/l", b"./x/../y", True),
                (b"l", b"../f", False), (b"d/l", b"../../f", False), (b"l", b"/etc/passwd", False),
                (b"l", b"", False), (b"l", b"a\0b", False), (b"d/l", b"..", True),
                (b"l", b"..", False), (b"l", b"d/../..", False)):
            self.assertEqual(X.link_ok(rel, target), ok, (rel, target))

    def test_join_with_an_empty_side(self):
        self.assertEqual(X._join(b"", b"a"), b"a")
        self.assertEqual(X._join(b"/r", b""), b"/r")
        self.assertEqual(X._join(b"/r", b"a/b"), b"/r/a/b")


class Ssh(unittest.TestCase):
    def test_the_remote_command_starts_the_server_only_when_asked(self):
        self.assertEqual(sshlink.remote_command("rem", {}), "conmux proxy -L rem")
        self.assertEqual(sshlink.remote_command("rem", {}, start=True),
                         "conmux proxy -L rem --start")
        argv = sshlink.ssh_argv("u@h", "rem", ["-p", "2222"], {"CONMUX_SSH": "myssh"}, start=True)
        self.assertEqual(argv[0], "myssh")
        self.assertEqual(argv[-3:], ["--", "u@h", "conmux proxy -L rem --start"])
        self.assertIn("-p", argv)

    def test_nothing_that_looks_like_an_option_becomes_a_host_or_a_server(self):
        for host in ("-oProxyCommand=x", "a b", "h;ls", "h$(x)", "", "h\n"):
            with self.assertRaises(sshlink.SshError):
                sshlink.ssh_argv(host, "rem", (), {}, start=True)
        with self.assertRaises(sshlink.SshError):
            sshlink.ssh_argv("h", "rem; ls", (), {}, start=True)
        with self.assertRaises(sshlink.SshError):
            sshlink.ssh_argv("h", "rem", ["-t"], {}, start=True)

    def test_a_remote_conmux_that_does_not_know_files_mode_is_named(self):
        e = P.Refused(P.E_PROTOCOL, "bad HELLO: HELLO mode 'files'")
        msg = sshlink.refused_message(e, "h.example")
        self.assertIn("h.example", msg)
        self.assertIn("update conmux there", msg)

    def test_the_options_of_a_remote_panel_come_from_the_config_and_are_checked(self):
        app, fake = fm_client(self)
        app.cfg = {"fm": {"ssh_options": ["-p", "2222"]}}
        self.assertEqual(app.fm.remote.ssh_options(), ["-p", "2222"])
        app.cfg = {"fm": {"ssh_options": "not a list"}}
        self.assertEqual(app.fm.remote.ssh_options(), [])
        app.cfg = {"fm": {"ssh_options": ["-t"]}}
        rh = app.fm.remote.host_of("h", "s")
        ok, msg = rh.connect()                  # -t is refused before ssh is run
        self.assertFalse(ok)
        self.assertIn("refused", msg)


class Hosts(unittest.TestCase):
    def test_hosts_file_round_trip_private_and_only_valid_hosts(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "hosts.json")
            self.assertEqual(U.load_hosts(path), [])
            U.save_hosts([{"host": "u@a.example", "server": "default"},
                          {"host": "b", "server": "s"}], path)
            self.assertEqual(U.load_hosts(path), [{"host": "u@a.example", "server": "default"},
                                                  {"host": "b", "server": "s"}])
            if os.name == "posix":
                self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            with open(path, "w") as f:
                f.write('{"hosts": [{"host": "-oProxyCommand=x", "server": "d"}, {"host": "ok"}, 5,'
                        ' {"host": "x y", "server": "d"}]}')
            self.assertEqual(U.load_hosts(path), [{"host": "ok", "server": "default"}])
            with open(path, "w") as f:
                f.write("not json")
            with self.assertRaises(U.UserMenuError):
                U.load_hosts(path)


class Registry(unittest.TestCase):
    def test_every_remote_command_has_a_key_a_menu_and_a_palette_entry(self):
        app, fake = fm_client(self)
        reg = app.fm.registry
        table = reg.global_table()
        for key, cid, menu in (("ALT_F10", "fm-remote", "Panel"),
                               ("CTRL_SHIFT_F10", "fm-remote-connect", "Panel"),
                               ("ALT_F12", "fm-remote-local", "Panel"),
                               ("CTRL_SHIFT_F5", "fm-xfer-resume", "Commands")):
            self.assertEqual(table.get(key), cid, key)
            self.assertEqual(reg.get(cid).menu, menu)
            self.assertTrue(reg.hint(cid), cid)
        bar = dict(app.fm.menubar())
        for side in ("&Left", "&Right"):
            ids = [it["command"] for it in bar[side]]
            for cid in ("fm-remote", "fm-remote-connect", "fm-remote-local"):
                self.assertIn(cid, ids)
        self.assertIn("fm-xfer-resume", [it["command"] for it in bar["&Commands"]])
        palette = [label for label, cb, keys in app.fm.palette_entries()]
        for text in ("Remote host", "Connect to the remote host", "Back to a local folder",
                     "Resume host-to-host transfers"):
            self.assertTrue(any(text in p for p in palette), text)
        # no remote panel: connect and "back" are not offered
        self.assertFalse(reg.get("fm-remote-local").enabled(app))
        self.assertTrue(reg.get("fm-remote").enabled(app))

    def test_alt_f1_lists_remote_host_beside_the_mounts(self):
        app, fake = fm_client(self)
        ctl = ctl_of(app)
        seen = []
        app.choose = lambda title, items, sel=0, on_highlight=None: (seen.append(list(items)), None)[1]
        ctl.do_mounts(0)
        for _ in range(3):
            fake.serve(app)
            app._run_timers()
            app._run_posted()
        self.assertTrue(seen and seen[0][0] == "Remote host...", seen)
        self.assertIn("/", seen[0])


class FromTheModel(unittest.TestCase):
    """A model that says a side is on another host (set by another client, or restored)."""

    def push(self, app, fake, rev, by, kind=P.FMS_PATCH, origin=7):
        side = {"remote": spec(by=by), "path": "/srv/x"}
        if kind == P.FMS_FULL:
            m = M.copy_model(fake.model)
            m["sides"][1].update(side)
            fake.fs.send(P.FM_STATE, P.encode_fm_state(0, 2, rev, kind, 0, m))
        else:
            fake.fs.send(P.FM_STATE, P.encode_fm_state(0, 2, rev, kind, origin,
                                                       {"sides": {"1": side}}))
        app.on_readable()
        settle(app, fake)

    def test_held_by_another_client_shows_not_connected_here_and_opens_no_ssh(self):
        app, fake = fm_client(self)
        calls = []
        app.fm.remote.connect_soon = lambda rh, auto=False: calls.append(rh.host)
        app.fm.remote.ensure = lambda rh: calls.append(("ensure", rh.host)) or False
        self.push(app, fake, 5, by=7, kind=P.FMS_FULL)
        ctl = ctl_of(app)
        lst = ctl.panels.right
        st = ctl.state(lst)
        self.assertIs(type(lst.source), CR.PlaceholderSource)
        self.assertFalse(st.host.up)
        self.assertIn("not connected here", lst.source.row(0)[0])
        self.assertEqual(lst.title, "remote: u@h.example")
        self.assertEqual(calls, [])
        # Enter on the row asks to connect
        lst.activate(app=app)
        app._run_posted()
        for _ in range(3):
            app.run_timers() if hasattr(app, "run_timers") else None
        self.assertEqual(calls, ["u@h.example"])

    def test_nobody_holds_it_so_this_client_connects_once(self):
        app, fake = fm_client(self)
        calls = []
        app.fm.remote.connect_soon = lambda rh, auto=False: calls.append(rh.host)
        self.push(app, fake, 5, by=0, kind=P.FMS_FULL)
        self.push(app, fake, 6, by=0, kind=P.FMS_FULL)          # and not again
        self.assertEqual(calls, ["u@h.example"])
        src = ctl_of(app).panels.right.source
        self.assertIn("not connected", src.row(0)[0])
        self.assertNotIn("here", src.row(0)[0])

    def test_a_patch_that_moves_a_panel_to_a_host_does_not_connect_by_itself(self):
        app, fake = fm_client(self)
        calls = []
        app.fm.remote.connect_soon = lambda rh, auto=False: calls.append(rh.host)
        self.push(app, fake, 5, by=0)                            # a patch, not the first sight
        self.assertEqual(calls, [])
        self.assertTrue(getattr(ctl_of(app).panels.right.source, "is_placeholder", False))

    def test_commands_that_would_run_on_this_machine_are_refused_on_a_placeholder(self):
        app, fake = fm_client(self)
        app.fm.remote.connect_soon = lambda rh, auto=False: None
        self.push(app, fake, 5, by=7, kind=P.FMS_FULL)
        ctl = ctl_of(app)
        ctl.panels.active_index = 1
        toasts = []
        app.toast = lambda text, role="info", secs=3: toasts.append(text)
        for name in ("find", "du", "checksums", "compare", "symlink", "insert", "usermenu"):
            app.fm.cmd(name)
        self.assertEqual(len([t for t in toasts if "another host" in t]), 7, toasts)
        # F5 / F8 on "not connected" start nothing
        n = len(fake.other)
        app.fm.cmd("job", "copy")
        app.fm.cmd("job", "delete")
        self.assertEqual(len(fake.other), n)


class Verify(unittest.TestCase):
    def job(self):
        import types
        j = X.XferJob.__new__(X.XferJob)
        j.id = "x:1"
        j.sources = [b"/s/a", b"/s/b"]
        j.dst_roots = [b"/d/a", b"/d/b"]
        j.item_ok = [True, True]
        j.error_list = []
        j.errors = j.skipped = 0
        j.message = j.note = ""
        j.move = False
        j.keep = [False, False]
        j.skips = set()
        j.renamed = {}
        j.app = types.SimpleNamespace(fm=types.SimpleNamespace(jobs=types.SimpleNamespace(errors={})))
        j.after = []
        j._after_verify = lambda: j.after.append(1)
        return j

    def test_sha256_compare_names_every_file_that_differs_or_is_missing(self):
        j = self.job()
        src = ([["/s/a/f", "aa", 1], ["/s/a/g", "bb", 1], ["/s/b", "dd", 1]], False)
        dst = ([["/d/a/f", "aa", 1], ["/d/a/g", "XX", 1]], False)
        j._compare([0, 1], {"src": src, "dst": dst})
        self.assertEqual(j.after, [1])
        self.assertEqual(j.errors, 2)
        self.assertEqual(sorted((e[1], e[2][:12]) for e in j.error_list),
                         [("checksum", "missing on t"), ("checksum", "sha256 diffe")])
        self.assertIn("2 files differ", j.message)

    def test_sha256_compare_of_equal_trees_is_quiet(self):
        j = self.job()
        rows = ([["/s/a/f", "aa", 1], ["/s/b", "dd", 1]], False)
        drows = ([["/d/a/f", "aa", 1], ["/d/b", "dd", 1]], False)
        j._compare([0, 1], {"src": rows, "dst": drows})
        self.assertEqual((j.errors, j.message, j.after), (0, "", [1]))


    def test_sha256_compare_passes_over_skipped_files_and_follows_a_rename(self):
        j = self.job()
        j.skips = {(0, b"f")}
        j.renamed = {(0, b"g"): b"/d/a/g.1"}
        src = ([["/s/a/f", "aa", 1], ["/s/a/g", "bb", 1]], False)
        dst = ([["/d/a/f", "OTHER", 1], ["/d/a/g", "OTHER", 1], ["/d/a/g.1", "bb", 1]], False)
        j._compare([0], {"src": src, "dst": dst})
        self.assertEqual((j.errors, j.after), (0, [1]))

    def test_a_move_keeps_every_source_when_the_digests_were_cut_short(self):
        j = self.job()
        j.move = True
        rows = ([["/s/a/f", "aa", 1]], True)
        j._compare([0, 1], {"src": rows, "dst": ([["/d/a/f", "aa", 1]], True)})
        self.assertEqual(j.keep, [True, True])


class MoveDeletes(unittest.TestCase):
    """The end of a move: what the delete job is given after the second look."""

    def job(self, first, second):
        """``first`` / ``second``: entries ``(kind, idx, rel, size, mtime, extra)`` of the scan and
        of the second look."""
        import types
        j = X.XferJob.__new__(X.XferJob)
        j.id = "x:1"
        j.gen = 0
        j.sources = [b"/s/a", b"/s/b"]
        j.item_ok = [True, True]
        j.keep = [False, False]
        j.plan = [X.Entry(k, i, r, s, 0o644, m, x) for k, i, r, s, m, x in first]
        j.files_total, j.bytes_total = 7, 70
        j.errors = j.skipped = 0
        j.error_list = []
        j.note = ""
        j.ended = []
        j.src = types.SimpleNamespace(up=True, label="h",
                                      jobs=types.SimpleNamespace(available=True))
        j.app = types.SimpleNamespace(fm=types.SimpleNamespace(jobs=types.SimpleNamespace(errors={})))
        j._finish = lambda: j.ended.append(1)

        def scan():
            j.plan = [X.Entry(k, i, r, s, 0o644, m, x) for k, i, r, s, m, x in second]
            j.files_total = 99
            j.after_scan()
        j._scan_sources = scan
        self.deleted = []
        real = CR.job_once
        self.addCleanup(setattr, CR, "job_once", real)

        def once(jobs, spec, cb, want_id=False):
            self.deleted += spec["sources"]
            cb(True, "", 1)
        CR.job_once = once
        return j

    A = [("dir", 0, b"", 0, 0, None), ("file", 0, b"f", 3, 10, None), ("link", 0, b"l", 0, 0, b"f")]
    B = [("file", 1, b"", 5, 20, None)]

    def test_equal_trees_are_deleted(self):
        j = self.job(self.A + self.B, self.A + self.B)
        j._delete_sources()
        self.assertEqual((self.deleted, j.ended, j.files_total), (["/s/a", "/s/b"], [1], 7))

    def test_a_new_or_changed_entry_keeps_its_item(self):
        for extra in ([("file", 0, b"new", 1, 11, None)], [("file", 0, b"f", 4, 12, None)],
                      [("link", 0, b"l", 0, 0, b"g")], [("file", 0, b"l", 1, 1, None)]):
            j = self.job(self.A + self.B, [e for e in self.A if e[2] != extra[0][2]] + extra + self.B)
            j._delete_sources()
            self.assertEqual(self.deleted, ["/s/b"], extra)
            self.assertEqual(j.errors, 1)
            self.assertIn("1 of 2 sources stay", j.note)

    def test_a_kept_item_is_not_deleted(self):
        j = self.job(self.A + self.B, self.A)
        j.keep[1] = True
        j._delete_sources()
        self.assertEqual(self.deleted, ["/s/a"])

    def test_a_changed_file_is_not_done_for_a_resume(self):
        e = X.Entry("file", 0, b"f", 3, 0o644, 10)
        self.assertNotEqual(X.XferJob._jkey(e), X.XferJob._jkey(X.Entry("file", 0, b"f", 3, 0o644, 11)))
        self.assertEqual(X.XferJob._jkey(X.Entry("dir", 0, b"d")), b"d")


class LayoutsAndHandover(unittest.TestCase):
    def test_a_layout_file_never_names_a_remote_path_as_a_local_folder(self):
        from conmux import layout, layouts

        class Pane(object):
            id = 1
            kind = "fm"
            restart = None

        p = Pane()
        p.fm = M.new_model("/home/u", "/srv/x")
        p.fm["sides"][1]["remote"] = spec()
        node = layout.Leaf(1)
        out = layouts._dump_node(node, {1: p}, lambda x: None, 1)
        self.assertEqual(out["kind"], "fm")
        self.assertEqual(out["cwd"], "/home/u")
        self.assertEqual(out["right"], "/")


if __name__ == "__main__":
    unittest.main()
