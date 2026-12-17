"""F3.1 in the client, against an in-process fake server (runs on Windows
too): the file-manager registry (every Far key reaches its command while a
file-manager pane has the focus, and only then; every command is in the
F9 menu bar and in the palette; the conmux prefix still works), rows by
window, the model sent as one coalesced patch per loop pass, patches of
other clients applied, read-only clients sending nothing, entering and
leaving directories, the command line going to the companion shell."""
import unittest

from tests.fake_server import FakeServer, compose, isolate_env, layout_obj, row_text  # noqa: F401

from conmux import client_fm as F  # noqa: E402
from conmux import fm_model as M  # noqa: E402
from conmux import proto as P  # noqa: E402

PREFIX = "CTRL_B"
ROOT = b"/data"


class FakeFs(object):
    """Answers the client's FS_* and FM requests from a dict of
    directories (``path -> [names]``; a name ending in "/" is a
    directory). Records what it answered."""

    def __init__(self, fs, dirs, model):
        self.fs = fs
        self.dirs = dirs
        self.model = model
        self.rev = 0
        self.listings = {}          # lid -> (path, names in order)
        self.files = {}             # path -> bytes (FS_READ answers)
        self.reads = []             # (path, offset, length) asked
        self.read_bytes = 0
        self.next_lid = 1
        self.windows = []           # (lid, first, count) asked
        self.sets = []              # FM_SET patches
        self.other = []             # anything else the client sent (name, decoded)
        self.rows_sent = 0
        self.client_id = 1

    def order(self, path, sort=P.SORT_NAME, flags=0):
        names = self.dirs.get(path)
        if names is None:
            return None
        dirs = sorted([n for n in names if n.endswith("/")], key=str.lower)
        files = sorted([n for n in names if not n.endswith("/")], key=str.lower)
        if sort == P.SORT_SIZE:
            files.sort(key=len, reverse=True)
        out = dirs + files
        if flags & P.LF_REVERSE:
            out = dirs[::-1] + files[::-1]
        return out

    def answer(self, name, d):
        fs = self.fs
        if name == "FS_LIST":
            req, op, p = d
            if op == P.LS_OPEN:
                sort, flags, mask, path = p
                order = self.order(path, sort, flags)
                if order is None:
                    fs.send(P.FS_RESULT, P.encode_fs_result(req, False, {
                        "error": "not-found", "message": "No such file or directory"}))
                    return
                lid = self.next_lid
                self.next_lid += 1
                self.listings[lid] = [path, order, 1]
                fs.send(P.FS_RESULT, P.encode_fs_result(req, True, {
                    "listing": lid, "version": 1, "total": len(order), "nraw": len(order),
                    "statted": len(order), "state": P.LS_DONE}))
            elif op == P.LS_WINDOW:
                lid, first, count = p
                self.windows.append((lid, first, count))
                path, order, ver = self.listings[lid]
                rows = []
                for n in order[first:first + count]:
                    isdir = n.endswith("/")
                    rows.append((n.rstrip("/").encode("utf-8", "surrogateescape"),
                                 P.T_DIR if isdir else P.T_FILE, 0,
                                 0o40755 if isdir else 0o100644, 4096 if isdir else len(n),
                                 1700000000 * 10 ** 9))
                self.rows_sent += len(rows)
                fs.send(P.FS_ROWS, P.encode_fs_rows(req, lid, ver, len(order), P.LS_DONE,
                                                    first, rows))
            elif op == P.LS_SORT:
                lid, sort, flags, mask = p
                L = self.listings[lid]
                L[1] = self.order(L[0], sort, flags)
                L[2] += 1
                fs.send(P.FS_RESULT, P.encode_fs_result(req, True, {
                    "listing": lid, "version": L[2], "total": len(L[1])}))
            elif op == P.LS_FIND:
                lid, nm = p
                path, order, ver = self.listings[lid]
                names = [n.rstrip("/") for n in order]
                s = nm.decode("utf-8", "surrogateescape")
                fs.send(P.FS_RESULT, P.encode_fs_result(req, True, {
                    "listing": lid, "version": ver,
                    "index": names.index(s) if s in names else None}))
            elif op == P.LS_PREFIX:
                lid, start, flags, prefix = p
                path, order, ver = self.listings[lid]
                names = [n.rstrip("/") for n in order]
                idx = None
                for k in range(len(names)):
                    i = (start + k) % len(names)
                    if names[i].lower().startswith(prefix.lower()):
                        idx = i
                        break
                fs.send(P.FS_RESULT, P.encode_fs_result(req, True, {
                    "listing": lid, "version": ver, "index": idx}))
            elif op == P.LS_NAMES:
                lid, flags, mask = p
                path, order, ver = self.listings[lid]
                from console_ui.widgets_files import compile_mask
                pred = compile_mask(mask)
                fs.send(P.FS_RESULT, P.encode_fs_result(req, True, {
                    "listing": lid, "version": ver, "truncated": False,
                    "names": [n.rstrip("/") for n in order if pred(n.rstrip("/"))
                              and not (flags & P.LN_FILES and n.endswith("/"))]}))
            else:
                self.listings.pop(p[0], None)
                fs.send(P.FS_RESULT, P.encode_fs_result(req, True, {}))
        elif name == "FS_WATCH":
            req, op, p = d
            fs.send(P.FS_RESULT, P.encode_fs_result(req, True, {"watch": req, "mode": "inotify"}
                                                    if op == P.WA_ADD else {}))
        elif name == "FS_READ":
            req, off, length, path = d
            self.reads.append((path, off, length))
            data = self.files.get(path)
            if data is None:
                fs.send(P.FS_RESULT, P.encode_fs_result(req, False, {
                    "error": "not-found", "message": "No such file or directory"}))
                return
            chunk = data[off:off + min(length, P.FS_READ_MAX)]
            self.read_bytes += len(chunk)
            fs.send(P.FS_DATA, P.encode_fs_data(req, len(data), 1700000000 * 10 ** 9, off, chunk))
        elif name == "FS_STAT":
            req = d[0]
            fs.send(P.FS_RESULT, P.encode_fs_result(req, True, {"mounts": [{"dir": "/"}]}))
        elif name == "FS_WRITE":
            req, op, p = d
            fs.send(P.FS_RESULT, P.encode_fs_result(req, True, {}))
            self.other.append((name, d))
        elif name == "FM":
            req, pane, op, body = d
            if op == P.FM_GET:
                fs.send(P.FM_STATE, P.encode_fm_state(req, pane, self.rev, P.FMS_FULL, 0,
                                                      self.model))
            elif op == P.FM_SET:
                M.apply_patch(self.model, body)
                self.rev += 1
                self.sets.append(body)
                fs.send(P.FM_STATE, P.encode_fm_state(req, pane, self.rev, P.FMS_PATCH,
                                                      self.client_id, body))
            else:
                self.other.append((name, d))
        else:
            self.other.append((name, d))

    def serve(self, app, rounds=20):
        """Pass messages back and forth until neither side has more."""
        for _ in range(rounds):
            app._run_posted()
            got = self.fs.take()
            if not got:
                app.on_readable()
                app._run_posted()
                got = self.fs.take()
                if not got:
                    return
            for name, d in got:
                self.answer(name, d)
            app.on_readable()


def fm_client(test, readonly=False, dirs=None, model=None, caps=P.CAP_FS, fake_cls=None):
    """``(app, fake)``: a client attached to a window with a PTY pane (1)
    and a file-manager pane (2, focused), its panels open on ``ROOT``."""
    from console_ui.transport import PipeTransport
    from conmux.client_app import ClientApp
    from conmux.client_conn import Connection
    isolate_env(test)
    fs = FakeServer()
    test.addCleanup(fs.close)
    app = ClientApp(transport=PipeTransport(100, 30), cfg={}, readonly=readonly)
    tree = {"split": "h", "rect": [0, 0, 100, 29], "ratios": [0.3, 0.7],
            "children": [{"pane": 1, "rect": [0, 0, 30, 29]},
                         {"pane": 2, "rect": [31, 0, 69, 29]}]}
    obj = layout_obj(100, 29, [1, 2], tree, active_pane=2)
    obj["panes"][1]["kind"] = "fm"
    fs.panes_from_layout(obj)
    fs.welcome(caps=caps)
    fs.send_layout(obj)
    fs.all_rows(True)
    conn = Connection(fs.client_sock)
    conn.handshake(size=app.client_size(), session="main", readonly=readonly, status_rows=1,
                   caps=caps)
    app.conn = conn
    if dirs is None:
        dirs = {ROOT: ["sub/", "other/"] + ["file%04d.txt" % i for i in range(3000)],
                ROOT + b"/sub": ["inner.txt", "deep/"],
                ROOT + b"/other": [], b"/": ["data/"]}
    fake = (fake_cls or FakeFs)(fs, dirs, model or M.new_model(M.b2s(ROOT)))
    app.on_readable()
    for _ in range(3):
        fake.serve(app)
        compose(app)
    fake.serve(app)
    del fake.sets[:]                    # the first draw names the cursors: "..", ".."
    return app, fake


def ctl_of(app):
    return app.fm.ctls[2]


def settle(app, fake, rounds=4):
    """Draw and answer until things settle (a draw asks for rows and puts
    cursors on their names; answers make it draw again)."""
    for _ in range(rounds):
        compose(app)
        fake.serve(app)


class Registry(unittest.TestCase):
    def test_every_far_key_reaches_its_command_only_in_the_fm_pane(self):
        app, fake = fm_client(self)
        reg = app.fm.registry
        calls = []
        for c in reg:
            c.handler = (lambda a, _id=c.id: calls.append(_id))
            c.enabled = (lambda a: True)
        keyed = [c for c in reg if reg.binding(c.id)[1]]
        self.assertGreater(len(keyed), 50)
        seen = {}
        for c in keyed:
            key = reg.binding(c.id)[1]
            self.assertNotIn(key, seen, "%s and %s share %s" % (c.id, seen.get(key), key))
            seen[key] = c.id
            app._dispatch(key)
            self.assertEqual(calls[-1:], [c.id], c.id)
        for c in reg:                         # every command has a menu
            self.assertIn(c.menu, ("Panel", "Files", "Commands", "Options"), c.id)
        fake.fs.take()
        # the PTY pane focused: the same keys go to it as INPUT
        app.select_pane(1)
        n = len(calls)
        app._dispatch("F5")
        app._dispatch("CTRL_R")
        self.assertEqual(len(calls), n)
        sent = fake.fs.take()
        self.assertEqual([d[2] for nm, d in sent if nm == "INPUT"], ["F5", "CTRL_R"])

    def test_far_keys_named_by_the_plan_are_bound(self):
        app, fake = fm_client(self)
        reg = app.fm.registry
        table = reg.global_table()
        for key, cid in (("F3", "fm-view"), ("F4", "fm-edit"), ("F5", "fm-copy"),
                         ("F6", "fm-move"), ("F7", "fm-mkdir"), ("F8", "fm-delete"),
                         ("F9", "fm-menu"), ("TAB", "fm-switch"), ("INSERT", "fm-toggle-select"),
                         ("SHIFT_DOWN", "fm-select-down"), ("+", "fm-select-mask"),
                         ("-", "fm-deselect-mask"), ("*", "fm-invert"),
                         ("ALT_F1", "fm-mounts-left"), ("ALT_F2", "fm-mounts-right"),
                         ("CTRL_R", "fm-refresh"), ("\x1c", "fm-root"),
                         ("CTRL_PGUP", "fm-parent"), ("CTRL_O", "fm-toggle-panels"),
                         ("CTRL_Q", "fm-quick-view"), ("CTRL_U", "fm-swap"),
                         ("CTRL_ENTER", "fm-insert-name"), ("CTRL_F", "fm-insert-path"),
                         ("ENTER", "fm-enter")):
            self.assertEqual(table.get(key), cid, key)
        self.assertEqual(reg.hint("fm-root"), "Ctrl+\\")
        self.assertNotIn(PREFIX, table)

    def test_prefix_still_reaches_conmux_inside_the_fm_pane(self):
        app, fake = fm_client(self)
        fake.fs.take()
        app._dispatch(PREFIX)
        app._dispatch("o")                   # next pane
        self.assertEqual(app.active_pane, 1)
        app.select_pane(2)
        app._dispatch(PREFIX)
        app._dispatch("z")
        sent = [d[1:] for n, d in fake.fs.take() if n == "COMMAND"]
        self.assertIn(("zoom-pane", {"pane": 2}), sent)

    def test_every_command_in_the_f9_bar_and_the_palette(self):
        app, fake = fm_client(self)
        reg = app.fm.registry
        calls = []
        for c in reg:
            c.handler = (lambda a, _id=c.id: calls.append((_id, a.fm.active_ctl().side_override)))
            c.enabled = (lambda a: True)
        bar = app.fm.menubar()
        self.assertEqual([m for m, _ in bar], list(F.FM_MENUS))
        menus = dict(bar)
        panel = [c.id for c in reg if c.menu == "Panel"]
        self.assertEqual([it["command"] for it in menus["&Left"]], panel)
        self.assertEqual([it["command"] for it in menus["&Right"]], panel)
        listed = set(it["command"] for _m, its in bar for it in its)
        self.assertEqual(listed, set(c.id for c in reg))
        for _m, its in bar:
            for it in its:
                self.assertEqual(it["hint"], reg.hint(it["command"]))
        menus["&Left"][0]["action"](app)
        menus["&Right"][0]["action"](app)
        self.assertEqual(calls, [(panel[0], 0), (panel[0], 1)])
        del calls[:]
        entries = app.fm.palette_entries()
        self.assertEqual(len(entries), len(reg))
        for (label, cb, keys), c in zip(entries, reg):
            self.assertIn(c.plain_label, label)
            cb(app)
        self.assertEqual([c for c, _s in calls], [c.id for c in reg])
        # F1 / prefix ":" in the fm pane: conmux commands and fm commands
        seen = []
        app.command_palette = lambda cmds, title=None: seen.append(len(cmds))
        app.cmd_palette()
        self.assertEqual(seen, [len(app.registry) + len(reg)])
        # F9 opens the bar
        opened = []
        app.open_menubar = lambda i=0: opened.append(i)
        reg.get("fm-menu").handler = lambda a: a.fm.cmd("menu")
        app._dispatch("F9")
        app._run_posted()
        app.run_timers() if hasattr(app, "run_timers") else None
        self.assertEqual(app.menubar[0][0], "&Left")

    def test_new_file_manager_commands_in_the_conmux_registry(self):
        app, fake = fm_client(self)
        fake.fs.take()
        app._dispatch(PREFIX)
        app._dispatch("f")
        app._dispatch(PREFIX)
        app._dispatch("e")
        sent = [d[1:] for n, d in fake.fs.take() if n == "COMMAND"]
        self.assertEqual([s[0] for s in sent], ["fm-new", "fm-new"])
        self.assertTrue(sent[0][1]["window"])
        self.assertEqual((sent[1][1]["window"], sent[1][1]["dir"], sent[1][1]["pane"]),
                         (False, "h", 2))
        items = {it["command"] for _m, its in app.build_menubar() for it in its}
        self.assertTrue({"filemanager", "filemanager-split"} <= items)


class Panels(unittest.TestCase):
    def test_rows_arrive_by_window(self):
        app, fake = fm_client(self)
        ctl = ctl_of(app)
        lst = ctl.panels.active
        self.assertEqual(lst.source.count(), 3003)            # ".." + 2 dirs + 3000 files
        self.assertLess(fake.rows_sent, 200)                  # a window, not the listing
        for lid, first, count in fake.windows:
            self.assertLessEqual(count, P.MAX_WINDOW)
        names = [lst.source.row(i)[0] for i in range(1, 5)]
        self.assertEqual(names, ["other", "sub", "file0000.txt", "file0001.txt"])
        text = row_text(compose(app), 3)
        self.assertIn("other", text)
        before = fake.rows_sent
        for _ in range(3):
            app._dispatch("PGDN")
        compose(app)
        fake.serve(app)
        self.assertGreater(fake.rows_sent, before)
        self.assertLess(fake.rows_sent, 400)

    def test_one_coalesced_patch_per_pass(self):
        app, fake = fm_client(self)
        del fake.sets[:]
        ctl = ctl_of(app)
        app._dispatch("DOWN")
        app._dispatch("DOWN")
        app._dispatch("INSERT")                 # selects "sub", moves to file0000
        app._dispatch("CTRL_1")                 # brief view
        fake.serve(app)
        self.assertEqual(len(fake.sets), 1, fake.sets)
        side = fake.sets[0]["sides"]["0"]
        self.assertEqual(side["cursor"], "file0000.txt")
        self.assertEqual(side["view"], "brief")
        self.assertEqual(side.get("sel_add") or side.get("sel"), {"sub": None})
        self.assertFalse(ctl.inflight)          # acknowledged
        app._dispatch("TAB")
        fake.serve(app)
        self.assertEqual(fake.sets[-1], {"active": 1})

    def test_other_clients_patches_are_applied(self):
        app, fake = fm_client(self)
        ctl = ctl_of(app)
        lst = ctl.panels.left
        fs = fake.fs
        fake.rev += 1
        fs.send(P.FM_STATE, P.encode_fm_state(0, 2, fake.rev, P.FMS_PATCH, 7, {
            "sides": {"0": {"cursor": "file0100.txt", "view": "wide", "sel": {"file0002.txt": 3},
                            "sel_all": False}}, "panels": True}))
        app.on_readable()
        settle(app, fake)
        self.assertEqual(lst.view, "wide")
        self.assertEqual(lst.current_name(), "file0100.txt")
        self.assertTrue(lst.is_selected("file0002.txt"))
        self.assertEqual(fake.sets, [])         # nothing echoed back
        # a directory change from elsewhere opens it here
        fake.rev += 1
        fs.send(P.FM_STATE, P.encode_fm_state(0, 2, fake.rev, P.FMS_PATCH, 7, {
            "sides": {"0": {"path": M.b2s(ROOT + b"/sub"), "cursor": "inner.txt", "sel": {}}}}))
        app.on_readable()
        settle(app, fake)
        self.assertEqual(lst.source.path, ROOT + b"/sub")
        self.assertEqual(lst.current_name(), "inner.txt")
        self.assertEqual(fake.sets, [])

    def test_enter_and_parent_keep_the_cursor_on_the_directory_left(self):
        app, fake = fm_client(self)
        ctl = ctl_of(app)
        lst = ctl.panels.left
        app._dispatch("DOWN")
        app._dispatch("DOWN")                   # "sub"
        fake.serve(app)
        app._dispatch("ENTER")
        settle(app, fake)
        self.assertEqual(lst.source.path, ROOT + b"/sub")
        self.assertEqual(fake.model["sides"][0]["path"], M.b2s(ROOT + b"/sub"))
        app._dispatch("CTRL_PGUP")
        settle(app, fake)
        self.assertEqual(lst.source.path, ROOT)
        self.assertEqual(lst.current_name(), "sub")
        self.assertEqual(fake.model["sides"][0]["cursor"], "sub")
        # a file: Enter opens the viewer (F4.1)
        app._dispatch("END")
        settle(app, fake)
        app._dispatch("ENTER")
        self.assertIsNotNone(ctl.viewer)
        self.assertEqual(ctl.viewer.path, ROOT + b"/file2999.txt")

    def test_select_by_mask_asks_the_server(self):
        app, fake = fm_client(self)
        lst = ctl_of(app).panels.left
        app.transport.feed(["BACKSPACE"] + list("file001?.txt") + ["ENTER"])
        app._dispatch("+")
        fake.serve(app)
        self.assertEqual(lst.selected_count(), 10)
        self.assertEqual(sorted(fake.model["sides"][0]["sel"]), ["file%04d.txt" % i
                                                                 for i in range(10, 20)])
        app.transport.feed(["BACKSPACE"] * 12 + ["*", "ENTER"])
        app._dispatch("+")                      # "*": all, kept as "all except"
        fake.serve(app)
        self.assertTrue(fake.model["sides"][0]["sel_all"])
        self.assertEqual(lst.selected_count(), 3002)

    def test_read_only_client_browses_locally(self):
        app, fake = fm_client(self, readonly=True)
        lst = ctl_of(app).panels.left
        app._dispatch("DOWN")
        app._dispatch("INSERT")
        app._dispatch("x")                      # no shell for a read-only client
        fake.serve(app)
        self.assertEqual(fake.sets, [])
        self.assertTrue(lst.selected_count())
        self.assertFalse([o for o in fake.other if o[0] in ("FM", "INPUT")])

    def test_commands_menu_opens_a_separate_shell_in_the_panel_directory(self):
        app, fake = fm_client(self, caps=P.CAP_FS | P.CAP_FLOATING)
        calls = []
        app.command = lambda name, args: calls.append((name, args))
        commands = next(items for name, items in app.fm.menubar()
                        if name.replace("&", "") == "Commands")
        item = next(i for i in commands if i["command"] == "fm-shell-window")
        item["action"](app)
        self.assertEqual(calls, [("float", P.spawn_args(cwd="/data", window=app.layout.window_id,
                                                       inherit=False))])
        self.assertTrue(fake.model["panels"])
        app.readonly = True
        self.assertFalse(app.fm.run("fm-shell-window"))
        self.assertEqual(len(calls), 1)

    def test_command_line_goes_to_the_companion_shell(self):
        app, fake = fm_client(self)
        fs = fake.fs
        fs.take()
        app._dispatch("l")
        app._dispatch("s")
        app._dispatch("ENTER")                  # text typed: Enter runs it
        app._dispatch("ENTER")                  # empty line again: Enter opens ".."
        settle(app, fake)
        self.assertEqual(ctl_of(app).panels.left.source.path, b"/")
        shell = [d for n, d in fake.other if n == "FM" and d[2] == P.FM_SHELL]
        self.assertEqual(len(shell), 1)
        inputs = [d[2] for n, d in fake.other if n == "INPUT"]
        self.assertEqual(inputs, ["l", "s", "ENTER"])
        # Ctrl+F: the path of the item under the cursor, quoted by the server
        app._dispatch("CTRL_F")
        fake.serve(app)
        ins = [d[3] for n, d in fake.other if n == "FM" and d[2] == P.FM_INSERT]
        self.assertEqual(ins[-1]["text"], "/data")
        # Ctrl+O hides the panels (shared in the model); keys go to the shell
        app._dispatch("CTRL_O")
        fake.serve(app)
        self.assertFalse(fake.model["panels"])
        app._dispatch("F5")
        fake.serve(app)
        self.assertEqual([d[2] for n, d in fake.other if n == "INPUT"][-1], "F5")
        app._dispatch("CTRL_O")
        fake.serve(app)
        self.assertTrue(fake.model["panels"])

    def test_names_are_drawn_escaped(self):
        bad = M.b2s(b"evil\x1b[2J\xff")
        app, fake = fm_client(self, dirs={ROOT: [bad, "ok"], b"/": ["data/"]})
        scr = compose(app)
        text = "\n".join(row_text(scr, y) for y in range(scr.rows))
        self.assertIn("evil\\x1b[", text)
        self.assertNotIn("\x1b", text)


if __name__ == "__main__":
    unittest.main()
