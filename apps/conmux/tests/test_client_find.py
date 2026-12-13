"""F7.1 in the client against a fake job host (runs on Windows too): Alt+F7
starts a ``find`` job with the dialog's options, the results become a panel
(a row source over the host's rows, fetched in windows as the job reports
them): sorting, quick search, selection, F3 / F4, F5 / F6 / F8 on selected
results, Enter goes to the file's folder with the cursor on it, Esc leaves
(a search that still runs is cancelled, the rows are released), nothing of
the result list reaches the file manager's model."""
import unittest
from unittest import mock

from tests.jobs_ui_support import CAPS, FakeJobHost, ROOT, fm_client, settle, summary, toasts
from tests.test_client_jobs import form_answers, jobs_client, pump, ctl_of, at_file
from tests.fake_server import compose, row_text

from conmux import client_find as CFD  # noqa: E402
from conmux import client_jobs as CJ  # noqa: E402
from conmux import fm_model as M  # noqa: E402
from conmux import proto as P  # noqa: E402


def hit(path, size=10, kind="f", mtime=1700000000 * 10 ** 9, line=None, text=None):
    r = [path, kind, size, mtime]
    if line is not None:
        r += [line, text]
    return r


def start_find(test, app, fake, **answers):
    run, seen = form_answers(dict({"masks": "*.txt"}, **answers))
    with mock.patch.object(CJ, "run_form", run):
        app._dispatch("ALT_F7")
        pump(app, fake)
    return seen


def results_of(app):
    lst = ctl_of(app).panels.active
    return lst, lst.source


class Dialog(unittest.TestCase):
    def test_options_reach_the_host(self):
        app, fake = jobs_client(self)
        seen = start_find(self, app, fake, masks="*.txt,*.log|*~", text="needle", regex=True,
                          icase=False, encoding="latin-1", depth="3")
        title, fields, lines, _v = seen[0]
        self.assertEqual(title, "Find file")
        self.assertIn("/data", "\n".join(lines))
        body = fake.reqs(P.JR_START)[0]
        self.assertEqual(body["op"], "find")
        self.assertEqual(body["sources"], ["/data"])
        self.assertEqual(body["options"], {"masks": "*.txt,*.log|*~", "icase": True,
                                           "regex": True, "text_icase": False,
                                           "encoding": "latin-1", "depth": 3, "text": "needle"})
        self.assertFalse(any("started" in t for t in toasts(app)))     # no noise for a find

    def test_where_selected_and_both(self):
        app, fake = jobs_client(self)
        ctl_of(app).panels.active.mark_names(["sub", "other"], True)
        start_find(self, app, fake, where="selected")
        self.assertEqual(sorted(fake.reqs(P.JR_START)[0]["sources"]), ["/data/other", "/data/sub"])
        app2, fake2 = jobs_client(self)
        start_find(self, app2, fake2, where="both")
        self.assertEqual(fake2.reqs(P.JR_START)[0]["sources"], ["/data", "/data/sub"])

    def test_validation(self):
        app, fake = jobs_client(self)
        seen = []

        def run(app_, title, fields, lines=(), validate=None, hint=None, preview=None):
            base = {f["id"]: f.get("value") for f in fields}
            seen.append(validate(dict(base, masks=" ")))
            seen.append(validate(dict(base, depth="x")))
            seen.append(validate(dict(base, text="(", regex=True)))
            seen.append(validate(dict(base, text="(", regex=False)))
            return None
        with mock.patch.object(CJ, "run_form", run):
            app._dispatch("ALT_F7")
        self.assertIn("mask", seen[0])
        self.assertIn("depth", seen[1])
        self.assertIn("regular expression", seen[2])
        self.assertIsNone(seen[3])

    def test_read_only_and_no_job_capability(self):
        app, fake = jobs_client(self, readonly=True)
        run, seen = form_answers()
        with mock.patch.object(CJ, "run_form", run):
            app._dispatch("ALT_F7")
        self.assertEqual((seen, fake.job_reqs), ([], []))

    def test_the_last_answers_come_back(self):
        app, fake = jobs_client(self)
        start_find(self, app, fake, masks="*.md", text="todo")
        ctl_of(app).leave_results(ctl_of(app).panels.active)
        run, seen = form_answers(None)
        with mock.patch.object(CJ, "run_form", run):
            app._dispatch("ALT_F7")
        d = {f["id"]: f.get("value") for f in seen[0][1]}
        self.assertEqual((d["masks"], d["text"]), ("*.md", "todo"))


class Results(unittest.TestCase):
    def setUp(self):
        self.app, self.fake = jobs_client(self)
        start_find(self, self.app, self.fake)
        self.jid = "job-1"
        self.fake.found(self.jid, [
            hit("/data/sub/inner.txt", 5, line=3, text="the needle is here"),
            hit("/data/b.txt", 300),
            hit("/data/sub/deep/z.txt", 70),
            hit("/data/sub/deep", 4096, kind="d")])
        pump(self.app, self.fake)
        settle(self.app, self.fake)

    def names(self, src=None):
        src = src or results_of(self.app)[1]
        return [src.row(i)[0] for i in range(src.count())]

    def test_rows_arrive_as_a_panel(self):
        lst, src = results_of(self.app)
        self.assertTrue(src.is_results)
        self.assertEqual(self.names(), ["sub/deep", "b.txt", "sub/deep/z.txt", "sub/inner.txt"])
        self.assertEqual(src.row(0)[4] & 1, 1)          # the folder is a DIR row
        self.assertEqual(src.row(1)[1], 300)
        self.assertEqual(lst.title, "Find: *.txt")
        self.assertEqual(self.fake.reqs(P.JR_CONTROL)[0]["value"], {"first": 0, "count": 500})
        scr = compose(self.app)
        text = "\n".join(row_text(scr, y) for y in range(scr.rows))
        self.assertIn("sub/deep", text)
        self.assertIn("b.txt", text)

    def test_more_rows_follow_the_progress(self):
        self.fake.found(self.jid, [hit("/data/later.txt", 1)])
        pump(self.app, self.fake)
        self.assertIn("later.txt", self.names())
        asked = [b["value"]["first"] for b in self.fake.reqs(P.JR_CONTROL)
                 if b["action"] == "results"]
        self.assertEqual(asked, [0, 4])

    def test_the_matched_line_shows_while_the_cursor_is_on_the_file(self):
        lst, src = results_of(self.app)
        flashed = []
        self.app.flash = flashed.append
        for _ in range(3):
            self.app._dispatch("DOWN")
        self.assertEqual(lst.current_name(), "sub/inner.txt")
        self.assertTrue(any("line 3: the needle is here" in f for f in flashed), flashed)

    def test_sort_and_quick_search_work_on_the_rows_held(self):
        lst, src = results_of(self.app)
        lst.sort("size", False, self.app) if False else src.sort("size", True, True)
        self.assertEqual(self.names(src), ["sub/deep", "b.txt", "sub/deep/z.txt", "sub/inner.txt"])
        src.sort("name", True, False)
        self.assertEqual(self.names(src)[0], "sub/inner.txt")
        self.assertEqual(src.find_prefix("z", 0, True), self.names(src).index("sub/deep/z.txt"))
        self.assertIsNone(src.find_prefix("nothing", 0, True))
        got = []
        src.names("*.txt", lambda ok, names: got.append((ok, sorted(names))), True)
        self.assertEqual(got, [(True, ["b.txt", "sub/deep/z.txt", "sub/inner.txt"])])

    def test_nothing_of_the_list_reaches_the_model(self):
        lst, src = results_of(self.app)
        lst.set_cursor_name("sub/inner.txt")
        lst.mark_names(["sub/inner.txt", "b.txt"], True, self.app)
        settle(self.app, self.fake)
        for patch in self.fake.sets:
            for side in patch.get("sides", {}).values():
                self.assertNotIn("/", side.get("cursor") or "")
                for n in list(side.get("sel_add", {})) + list(side.get("sel_del", [])):
                    self.assertNotIn("/", n)
        self.assertEqual(self.app.fm.ctls[2].model["sides"][0]["path"], "/data")

    def test_f3_and_f4_use_the_full_path(self):
        lst, src = results_of(self.app)
        lst.set_cursor_name("sub/deep/z.txt")
        settle(self.app, self.fake)
        self.app._dispatch("F3")
        self.assertEqual(ctl_of(self.app).viewer.path, b"/data/sub/deep/z.txt")
        ctl_of(self.app).close_viewer()
        seen = []
        self.app.fm.on_edit = lambda ctl, side, path, row: seen.append(path)
        self.app._dispatch("F4")
        self.assertEqual(seen, [b"/data/sub/deep/z.txt"])

    def test_f5_f6_f8_act_on_the_selected_results(self):
        lst, src = results_of(self.app)
        lst.mark_names(["b.txt", "sub/inner.txt"], True, self.app)
        run, seen = form_answers({}, {}, {})
        with mock.patch.object(CJ, "run_form", run):
            self.app._dispatch("F5")
            pump(self.app, self.fake)
            self.app._dispatch("F6")
            pump(self.app, self.fake)
            self.app._dispatch("F8")
            pump(self.app, self.fake)
        starts = self.fake.reqs(P.JR_START)[1:]
        self.assertEqual([b["op"] for b in starts], ["copy", "move", "delete"])
        for b in starts:
            self.assertEqual(sorted(b["sources"]), ["/data/b.txt", "/data/sub/inner.txt"])
        self.assertEqual(starts[0]["target"], "/data/sub")          # the other panel

    def test_a_moved_result_leaves_the_list(self):
        lst, src = results_of(self.app)
        lst.mark_names(["b.txt"], True, self.app)
        run, _seen = form_answers({})
        with mock.patch.object(CJ, "run_form", run):
            self.app._dispatch("F8")
            pump(self.app, self.fake)
        j = self.fake.jobs["job-2"]
        self.fake.event(P.JE_STATE, dict(j, state="done"))
        pump(self.app, self.fake)
        self.assertNotIn("b.txt", self.names())
        self.assertEqual(lst.selection_state()[1], {})

    def test_enter_goes_to_the_folder_with_the_cursor_on_the_file(self):
        lst, src = results_of(self.app)
        lst.set_cursor_name("sub/inner.txt")
        settle(self.app, self.fake)
        self.app._dispatch("ENTER")
        settle(self.app, self.fake)
        lst, src = results_of(self.app)
        self.assertFalse(getattr(src, "is_results", False))
        self.assertEqual(ctl_of(self.app).state(lst).path, b"/data/sub")
        self.assertEqual(lst.current_name(), "inner.txt")
        # the search went on to be released
        self.assertIn(self.jid, self.fake.released)

    def test_escape_leaves_and_cancels_a_search_that_still_runs(self):
        self.app._dispatch("ESCAPE")
        settle(self.app, self.fake)
        lst, src = results_of(self.app)
        self.assertFalse(getattr(src, "is_results", False))
        self.assertEqual(ctl_of(self.app).state(lst).path, b"/data")
        acts = [(b["job"], b["action"]) for b in self.fake.reqs(P.JR_CONTROL)
                if b["action"] in ("cancel", "release")]
        self.assertEqual(acts, [(self.jid, "cancel"), (self.jid, "release")])
        # the folder is back, its keys work again
        self.assertIn("..", [src.row(0)[0]])

    def test_a_finished_search_is_only_released(self):
        self.fake.found(self.jid, [], state="done")
        pump(self.app, self.fake)
        self.app._dispatch("CTRL_PGUP")                      # parent: leaves the list too
        settle(self.app, self.fake)
        acts = [b["action"] for b in self.fake.reqs(P.JR_CONTROL) if b["action"] != "results"]
        self.assertEqual(acts, ["release"])
        self.assertTrue(any(t.startswith("Find done: 4 found") for t in toasts(self.app)))

    def test_names_that_are_not_text_are_shown_escaped_and_work(self):
        self.fake.found(self.jid, [hit("/data/odd\udcffname\n.txt", 3)])
        pump(self.app, self.fake)
        lst, src = results_of(self.app)
        shown = lst.shown_name("odd\udcffname\n.txt")
        self.assertNotIn("\n", shown)
        self.assertIn("\\x0a", shown)
        self.assertEqual(src.index_of("odd\udcffname\n.txt") is not None, True)

    def test_a_truncated_search_fetches_only_what_the_host_kept(self):
        app, fake = jobs_client(self)
        start_find(self, app, fake)
        fake.kept["job-1"] = 2
        fake.found("job-1", [hit("/data/a%d.txt" % i) for i in range(5)])
        pump(app, fake)
        lst, src = results_of(app)
        self.assertEqual(src.count(), 2)
        self.assertTrue(src.truncated)
        self.assertEqual(src.total, 5)

    def test_idle_no_timer_while_the_list_is_open(self):
        app = self.app
        pump(app, self.fake)
        pump(app, self.fake)
        self.assertEqual([t for t in app._timers if not t[2].cancelled], [])

    def test_a_remote_change_of_the_panel_replaces_the_list(self):
        ctl = ctl_of(self.app)
        patch = {"sides": {"0": {"path": "/data/other"}}}
        M.apply_patch(self.fake.model, patch)
        self.fake.rev += 1
        self.fake.fs.send(P.FM_STATE, P.encode_fm_state(0, 2, self.fake.rev, P.FMS_PATCH, 9,
                                                       patch))
        pump(self.app, self.fake)
        settle(self.app, self.fake)
        lst, src = results_of(self.app)
        self.assertFalse(getattr(src, "is_results", False))
        self.assertEqual(ctl.state(lst).path, b"/data/other")
        self.assertIn(self.jid, self.fake.released)


class Registry(unittest.TestCase):
    def test_alt_f7_is_find_in_the_commands_menu_and_the_palette(self):
        app, fake = jobs_client(self)
        reg = app.fm.registry
        self.assertEqual(reg.global_table().get("ALT_F7"), "fm-find")
        self.assertEqual(reg.get("fm-find").menu, "Commands")
        self.assertTrue(any("Find file" in lab for lab, _cb, _k in app.fm.palette_entries()))
        items = {it["command"]: it for _m, its in app.fm.menubar() for it in its}
        self.assertEqual(items["fm-find"]["hint"], "Alt+F7")


if __name__ == "__main__":
    unittest.main()
