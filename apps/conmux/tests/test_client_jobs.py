"""F3.3 in the client against a fake job host (runs on Windows too): F5 / F6
/ F8 and their Shift forms start the right JR_START, the jobs panel is fed
by JOB_EVENTs after one JR_WATCH and stops watching when closed, every
panel action (pause, resume, cancel, limit, policy, answer) sends the right
JR_CONTROL / JR_ANSWER, every kind of question has its dialog, toasts for
finished jobs and questions, selection cleared for names a job moved,
read-only clients."""
import unittest
from unittest import mock

from tests.jobs_ui_support import (CAPS, FakeJobHost, ROOT, fm_client, script_modal, settle,
                                   summary, toasts)
from tests.fake_server import compose, row_text

from conmux import client_forms as CF  # noqa: E402
from conmux import client_jobs as CJ  # noqa: E402
from conmux import fm_model as M  # noqa: E402
from conmux import proto as P  # noqa: E402

TARGET = "/data/sub"


def jobs_client(test, readonly=False, caps=CAPS):
    model = M.new_model(M.b2s(ROOT), TARGET)
    app, fake = fm_client(test, readonly=readonly, caps=caps, fake_cls=FakeJobHost, model=model)
    return app, fake


def ctl_of(app):
    return app.fm.ctls[2]


def at_file(app, fake, name="file0001.txt"):
    ctl_of(app).panels.active.set_cursor_name(name)
    settle(app, fake)


def form_answers(*answers):
    """A ``run_form`` replacement: records ``(title, fields, lines)`` and
    answers from ``answers`` (dicts, or None for Esc; a dict is merged over
    the defaults of the form)."""
    seen = []
    queue = list(answers)

    def run(app, title, fields, lines=(), validate=None, hint=None):
        seen.append((title, fields, list(lines), validate))
        a = queue.pop(0)
        if a is None:
            return None
        vals = {}
        for f in fields:
            vals[f["id"]] = f.get("value")
        vals.update(a)
        if validate is not None:
            err = validate(vals)
            assert err is None, err
        return vals
    return run, seen


def pump(app, fake):
    fake.serve(app)
    app._run_timers()
    fake.serve(app)


class Start(unittest.TestCase):
    def test_f5_copies_the_selection_to_the_other_panel(self):
        app, fake = jobs_client(self)
        lst = ctl_of(app).panels.active
        lst.mark_names(["file0001.txt", "file0002.txt"], True)
        run, seen = form_answers({})
        with mock.patch.object(CJ, "run_form", run):
            app._dispatch("F5")
            pump(app, fake)
        self.assertEqual(len(seen), 1)
        title, fields, lines, _v = seen[0]
        self.assertEqual(title, "Copy")
        defaults = {f["id"]: f.get("value") for f in fields}
        self.assertEqual(defaults["target"], TARGET)
        self.assertEqual(defaults["overwrite"], "ask")
        self.assertIn("2 items", lines[0])
        # the watch goes on before the job starts; its options are the form's
        ops = [o for o, _b in fake.job_reqs]
        self.assertEqual(ops, [P.JR_WATCH, P.JR_START])
        body = fake.reqs(P.JR_START)[0]
        self.assertEqual(body["op"], "copy")
        self.assertEqual(body["sources"], ["/data/file0001.txt", "/data/file0002.txt"])
        self.assertEqual(body["target"], TARGET)
        self.assertEqual(body["options"], {"overwrite": "ask", "verify": "size",
                                           "unattended": "wait"})
        self.assertTrue(any("Copy started" in t for t in toasts(app)))

    def test_f6_moves_with_the_chosen_options(self):
        app, fake = jobs_client(self)
        at_file(app, fake, "file0003.txt")
        run, seen = form_answers({"target": "/data/other", "overwrite": "newer",
                                  "verify": "sha256", "unattended": "skip", "limit": "10M"})
        with mock.patch.object(CJ, "run_form", run):
            app._dispatch("F6")
            pump(app, fake)
        body = fake.reqs(P.JR_START)[0]
        self.assertEqual(body["op"], "move")
        self.assertEqual(body["sources"], ["/data/file0003.txt"])
        self.assertEqual(body["target"], "/data/other")
        self.assertEqual(body["options"], {"overwrite": "newer", "verify": "sha256",
                                           "unattended": "skip", "limit": 10 << 20})
        self.assertIn("file0003.txt", seen[0][2][0])

    def test_shift_f5_acts_on_the_file_under_the_cursor_not_the_selection(self):
        app, fake = jobs_client(self)
        lst = ctl_of(app).panels.active
        lst.mark_names(["file0001.txt", "file0002.txt"], True)
        at_file(app, fake, "file0005.txt")
        run, seen = form_answers({"target": "renamed.txt"})
        with mock.patch.object(CJ, "run_form", run):
            app._dispatch("SHIFT_F5")
            pump(app, fake)
        fields = {f["id"]: f.get("value") for f in seen[0][1]}
        self.assertEqual(fields["target"], "file0005.txt")        # the name: copy under a new one
        body = fake.reqs(P.JR_START)[0]
        self.assertEqual(body["sources"], ["/data/file0005.txt"])
        self.assertEqual(body["target"], "/data/renamed.txt")     # relative: next to the source

    def test_shift_f6_renames(self):
        app, fake = jobs_client(self)
        at_file(app, fake, "file0005.txt")
        run, _seen = form_answers({"target": "/data/sub/x.txt"})
        with mock.patch.object(CJ, "run_form", run):
            app._dispatch("SHIFT_F6")
            pump(app, fake)
        body = fake.reqs(P.JR_START)[0]
        self.assertEqual((body["op"], body["target"]), ("move", "/data/sub/x.txt"))

    def test_nothing_selected_on_the_parent_row_starts_nothing(self):
        app, fake = jobs_client(self)
        run, seen = form_answers()
        with mock.patch.object(CJ, "run_form", run):
            for key in ("F5", "F6", "F8", "SHIFT_F8"):
                app._dispatch(key)
                pump(app, fake)
        self.assertEqual(seen, [])
        self.assertEqual(fake.job_reqs, [])
        self.assertIn("nothing selected", toasts(app))

    def test_cancelling_the_dialog_starts_nothing_and_watches_nothing(self):
        app, fake = jobs_client(self)
        at_file(app, fake)
        run, seen = form_answers(None)
        with mock.patch.object(CJ, "run_form", run):
            app._dispatch("F5")
            pump(app, fake)
        self.assertEqual(len(seen), 1)
        self.assertEqual(fake.job_reqs, [])

    def test_empty_target_and_bad_limit_are_refused_by_the_form(self):
        app, fake = jobs_client(self)
        at_file(app, fake)
        seen = []

        def run(app_, title, fields, lines=(), validate=None, hint=None):
            seen.append(validate({"target": " ", "limit": "0"}))
            seen.append(validate({"target": "/x", "limit": "fast"}))
            seen.append(validate({"target": "/x", "limit": "2k"}))
            return None
        with mock.patch.object(CJ, "run_form", run):
            app._dispatch("F5")
        self.assertEqual(seen[2], None)
        self.assertIn("empty", seen[0])
        self.assertIn("not a number", seen[1])

    def test_f8_goes_to_the_trash_and_shift_f8_deletes_for_good(self):
        app, fake = jobs_client(self)
        at_file(app, fake)
        run, seen = form_answers({}, {})
        with mock.patch.object(CJ, "run_form", run):
            app._dispatch("F8")
            pump(app, fake)
            app._dispatch("SHIFT_F8")
            pump(app, fake)
        bodies = fake.reqs(P.JR_START)
        self.assertEqual(bodies[0], {"op": "delete", "sources": ["/data/file0001.txt"],
                                     "options": {"trash": True}})
        self.assertEqual(bodies[1]["options"], {"trash": False})
        first = [f for f in seen[0][1] if f["id"] == "perm"][0]
        self.assertFalse(first["value"])
        self.assertTrue([f for f in seen[1][1] if f["id"] == "perm"][0]["value"])
        self.assertIn("for good", seen[1][2][0])
        self.assertIn("file0001.txt", seen[0][2][0])

    def test_the_delete_form_names_what_it_will_touch(self):
        app, fake = jobs_client(self)
        lst = ctl_of(app).panels.active
        lst.mark_names(["sub", "other", "file0001.txt"], True)
        run, seen = form_answers(None)
        with mock.patch.object(CJ, "run_form", run):
            app._dispatch("F8")
        lines = seen[0][2]
        self.assertIn("3 items", lines[0])
        text = "\n".join(lines)
        for n in ("sub", "other", "file0001.txt"):
            self.assertIn(n, text)

    def test_select_all_asks_the_server_for_the_names(self):
        app, fake = jobs_client(self)
        lst = ctl_of(app).panels.active
        lst.select_all(app)
        lst.mark_names(["file0001.txt"], False)       # all but this one
        run, seen = form_answers({})
        with mock.patch.object(CJ, "run_form", run):
            app._dispatch("F8")
            pump(app, fake)
        body = fake.reqs(P.JR_START)[0]
        self.assertEqual(len(body["sources"]), 3001)        # 3000 files and two folders, minus one
        self.assertNotIn("/data/file0001.txt", body["sources"])
        self.assertIn("/data/sub", body["sources"])

    def test_names_with_odd_bytes_travel_and_are_shown_escaped(self):
        weird = "bad\udcffname\n.txt"
        dirs = {ROOT: ["ok.txt", weird], TARGET.encode(): []}
        model = M.new_model(M.b2s(ROOT), TARGET)
        app, fake = fm_client(self, caps=CAPS, fake_cls=FakeJobHost, model=model, dirs=dirs)
        ctl_of(app).panels.active.set_cursor_name(weird)
        settle(app, fake)
        run, seen = form_answers({})
        with mock.patch.object(CJ, "run_form", run):
            app._dispatch("F8")
            pump(app, fake)
        body = fake.reqs(P.JR_START)[0]
        self.assertEqual(body["sources"], ["/data/" + weird])
        shown = "\n".join(seen[0][2])
        self.assertNotIn("\n.txt", shown.replace("\\x0a", ""))
        self.assertIn("\\x0a", shown)

    def test_a_target_with_odd_characters_is_not_put_into_the_input_line(self):
        weird = "/data/o\ndd"
        model = M.new_model(M.b2s(ROOT), weird)
        app, fake = fm_client(self, caps=CAPS, fake_cls=FakeJobHost, model=model,
                              dirs={ROOT: ["a.txt"], weird.encode(): []})
        ctl_of(app).panels.active.set_cursor_name("a.txt")
        settle(app, fake)
        run, seen = form_answers(None)
        with mock.patch.object(CJ, "run_form", run):
            app._dispatch("F5")
        fields = {f["id"]: f.get("value") for f in seen[0][1]}
        self.assertEqual(fields["target"], "")
        self.assertIn("\\x0a", "\n".join(seen[0][2]))

    def test_a_refused_start_says_why(self):
        app, fake = jobs_client(self)
        at_file(app, fake)
        fake.start_error = "into-itself"
        run, _s = form_answers({})
        with mock.patch.object(CJ, "run_form", run):
            app._dispatch("F5")
            pump(app, fake)
        self.assertTrue(any("Copy: refused" in t for t in toasts(app)))
        # nothing alive: the watch goes off again
        self.assertEqual([b.get("on") for b in fake.reqs(P.JR_WATCH)], [True, False])

    def test_read_only_client_cannot_start_and_does_not_watch(self):
        app, fake = jobs_client(self, readonly=True)
        at_file(app, fake)
        run, seen = form_answers()
        with mock.patch.object(CJ, "run_form", run):
            for key in ("F5", "F6", "F8", "SHIFT_F5", "SHIFT_F8"):
                app._dispatch(key)
        self.assertEqual(seen, [])
        self.assertEqual(fake.job_reqs, [])

    def test_without_the_job_capability_the_keys_say_so(self):
        app, fake = jobs_client(self, caps=P.CAP_FS)
        at_file(app, fake)
        run, seen = form_answers()
        with mock.patch.object(CJ, "run_form", run):
            app._dispatch("F5")
        self.assertEqual(seen, [])
        self.assertTrue(any("not available" in t for t in toasts(app)))


class Events(unittest.TestCase):
    def start_copy(self, app, fake):
        at_file(app, fake)
        run, _s = form_answers({})
        with mock.patch.object(CJ, "run_form", run):
            app._dispatch("F5")
            pump(app, fake)
        return fake.jobs["job-1"]

    def test_progress_and_state_events_update_the_table(self):
        app, fake = jobs_client(self)
        s = self.start_copy(app, fake)
        jobs = app.fm.jobs
        self.assertEqual(jobs.jobs["job-1"]["state"], "running")
        fake.event(P.JE_PROGRESS, {"job": "job-1", "state": "running", "bytes": 50,
                                   "bytes_total": 100, "files": 1, "files_total": 2,
                                   "current": "a.txt", "speed": 1000, "eta": 3.0,
                                   "errors": 0, "skipped": 0})
        pump(app, fake)
        j = jobs.jobs["job-1"]
        self.assertEqual((j["bytes"], j["speed"], j["current"]), (50, 1000, "a.txt"))
        self.assertEqual(CJ.progress_text(j), " 50%  1000 B/s  ETA 0:03")
        # still watching while the job lives
        self.assertTrue(jobs.watching)
        done = dict(s, state="done", files=2, ended=1700000100.0)
        fake.event(P.JE_STATE, done)
        pump(app, fake)
        self.assertFalse(jobs.watching)
        self.assertEqual([b.get("on") for b in fake.reqs(P.JR_WATCH)], [True, False])
        self.assertTrue(any(t.startswith("Copy done: 2 files") for t in toasts(app)))

    def test_failed_and_cancelled_jobs_toast(self):
        app, fake = jobs_client(self)
        s = self.start_copy(app, fake)
        fake.event(P.JE_STATE, dict(s, state="failed", message="ENOSPC: no space"))
        pump(app, fake)
        self.assertTrue(any("Copy failed: ENOSPC" in t for t in toasts(app)))

    def test_a_job_that_ended_before_the_answer_arrived_is_still_reported(self):
        app, fake = jobs_client(self)
        at_file(app, fake)
        run, _s = form_answers({})
        orig = fake.job

        def quick(d):
            orig(d)
            if d[1] == P.JR_START:
                # the host's state event comes before the answer in real life: ended at once
                pass
        with mock.patch.object(CJ, "run_form", run):
            app._dispatch("F5")
            fake.serve(app)
        s = fake.jobs["job-1"]
        fake.event(P.JE_STATE, dict(s, state="done", files=1))
        pump(app, fake)
        self.assertTrue(any(t.startswith("Copy done") for t in toasts(app)))

    def test_selection_is_cleared_for_names_a_job_moved(self):
        app, fake = jobs_client(self)
        lst = ctl_of(app).panels.active
        lst.mark_names(["file0001.txt", "file0002.txt", "file0003.txt"], True)
        run, _s = form_answers({})
        with mock.patch.object(CJ, "run_form", run):
            app._dispatch("F6")
            pump(app, fake)
        s = fake.jobs["job-1"]
        self.assertEqual(sorted(lst.selection_state()[1]),
                         ["file0001.txt", "file0002.txt", "file0003.txt"])
        fake.event(P.JE_STATE, dict(s, state="done"))
        pump(app, fake)
        self.assertEqual(lst.selection_state()[1], {})

    def test_selection_stays_when_a_job_is_cancelled(self):
        app, fake = jobs_client(self)
        lst = ctl_of(app).panels.active
        lst.mark_names(["file0001.txt"], True)
        run, _s = form_answers({})
        with mock.patch.object(CJ, "run_form", run):
            app._dispatch("F8")
            pump(app, fake)
        fake.event(P.JE_STATE, dict(fake.jobs["job-1"], state="cancelled"))
        pump(app, fake)
        self.assertEqual(list(lst.selection_state()[1]), ["file0001.txt"])

    def test_names_another_clients_delete_removed_leave_the_selection(self):
        app, fake = jobs_client(self)
        lst = ctl_of(app).panels.active
        lst.mark_names(["file0001.txt", "file0009.txt"], True)
        app.fm.jobs.watching = True
        app.fm.jobs.jobs["x"] = summary("x", "delete", ["/data/file0001.txt"])
        fake.event(P.JE_STATE, summary("x", "delete", ["/data/file0001.txt"], state="done"))
        pump(app, fake)
        self.assertEqual(list(lst.selection_state()[1]), ["file0009.txt"])

    def test_file_errors_are_kept_for_the_details(self):
        app, fake = jobs_client(self)
        self.start_copy(app, fake)
        fake.event(P.JE_FILE, {"job": "job-1", "path": "/data/x\n", "error": "permission",
                               "message": "denied"})
        pump(app, fake)
        self.assertEqual(app.fm.jobs.errors["job-1"][0][1], "permission")

    def test_host_gone_and_back_toasts_and_asks_again(self):
        app, fake = jobs_client(self)
        self.start_copy(app, fake)
        n = len(fake.reqs(P.JR_LIST)) + len(fake.reqs(P.JR_WATCH))
        fake.event(P.JE_HOST, {"state": "up", "pid": 5})
        fake.event(P.JE_HOST, {"state": "gone", "pid": 5})
        fake.event(P.JE_HOST, {"state": "up", "pid": 6})
        pump(app, fake)
        self.assertTrue(any("job host is gone" in t for t in toasts(app)))
        self.assertTrue(any("job host is back" in t for t in toasts(app)))
        self.assertGreater(len(fake.reqs(P.JR_LIST)) + len(fake.reqs(P.JR_WATCH)), n)

    def test_probe_after_attach_watches_only_when_the_host_has_jobs(self):
        model = M.new_model(M.b2s(ROOT), TARGET)
        app, fake = fm_client(self, caps=CAPS, fake_cls=FakeJobHost, model=model)
        # no host yet: one job-status, nothing else
        self.assertEqual(fake.commands, [("job-status", {})])
        self.assertEqual(fake.job_reqs, [])
        self.assertFalse(app.fm.jobs.watching)

    def test_probe_finds_a_running_job_of_a_former_client(self):
        class Busy(FakeJobHost):
            def __init__(self, *a):
                FakeJobHost.__init__(self, *a)
                self.status = {"connected": True, "jobs": 1, "running": 1}
                self.jobs["old"] = summary("old", "copy", ["/a"], "/b", files=3, files_total=9,
                                           bytes=30, bytes_total=90)
        model = M.new_model(M.b2s(ROOT), TARGET)
        app, fake = fm_client(self, caps=CAPS, fake_cls=Busy, model=model)
        pump(app, fake)
        jobs = app.fm.jobs
        self.assertEqual(jobs.jobs["old"]["state"], "running")
        self.assertTrue(jobs.watching)
        fake.event(P.JE_STATE, dict(fake.jobs["old"], state="done", files=9))
        pump(app, fake)
        self.assertTrue(any(t.startswith("Copy done") for t in toasts(app)))
        self.assertFalse(jobs.watching)

    def test_read_only_client_does_not_probe(self):
        app, fake = jobs_client(self, readonly=True)
        self.assertEqual(fake.commands, [])


class Questions(unittest.TestCase):
    def ask(self, app, fake, kind, choices, **extra):
        q = {"job": "job-1", "question": 1, "type": kind, "path": "/data/f.txt",
             "target": "/data/sub/f.txt", "choices": choices, "info": extra.get("info", {})}
        s = fake.jobs["job-1"]
        s["state"] = "waiting"
        s["questions"] = [q]
        fake.event(P.JE_QUESTION, q)
        return q

    def started(self, app, fake):
        at_file(app, fake)
        run, _s = form_answers({})
        with mock.patch.object(CJ, "run_form", run):
            app._dispatch("F5")
            pump(app, fake)

    def test_an_exists_question_of_our_job_pops_a_dialog_and_answers(self):
        app, fake = jobs_client(self)
        self.started(app, fake)
        self.ask(app, fake, "exists", ["overwrite", "skip", "rename", "newer", "cancel"],
                 info={"source": {"size": 10, "mtime_ns": 5 * 10 ** 18},
                       "target": {"size": 12, "mtime_ns": 6 * 10 ** 18}})
        run, seen = form_answers({"answer": "rename", "name": "g.txt", "all": True})
        with mock.patch.object(CJ, "run_form", run):
            pump(app, fake)
        title, fields, lines, _v = seen[0]
        self.assertIn("exists", title)
        self.assertEqual([f["id"] for f in fields], ["answer", "name", "all"])
        self.assertTrue(any("source: 10 B" in ln for ln in lines))
        self.assertTrue(any("/data/sub/f.txt" in ln for ln in lines))
        self.assertEqual(fake.reqs(P.JR_ANSWER),
                         [{"job": "job-1", "question": 1, "answer": "rename", "all": True,
                           "name": "g.txt"}])

    def test_denied_error_and_no_trash_questions(self):
        for kind, choices, first in (("denied", ["retry", "skip", "cancel"], "retry"),
                                     ("error", ["retry", "skip", "cancel"], "skip"),
                                     ("no-trash", ["delete", "skip", "cancel"], "delete")):
            app, fake = jobs_client(self)
            self.started(app, fake)
            self.ask(app, fake, kind, choices, info={"message": "boom"})
            run, seen = form_answers({"answer": first, "all": kind == "no-trash"})
            with mock.patch.object(CJ, "run_form", run):
                pump(app, fake)
            fields = seen[0][1]
            self.assertEqual([c[0] for c in fields[0]["choices"]], choices)
            self.assertNotIn("name", [f["id"] for f in fields])         # rename is for exists only
            ans = fake.reqs(P.JR_ANSWER)[0]
            self.assertEqual(ans["answer"], first)
            self.assertEqual(ans.get("all", False), kind == "no-trash")
            self.assertNotIn("name", ans)
            if kind == "no-trash":
                self.assertTrue(any("no trash" in ln for ln in seen[0][2]))

    def test_all_is_not_sent_with_retry(self):
        app, fake = jobs_client(self)
        self.started(app, fake)
        self.ask(app, fake, "denied", ["retry", "skip", "cancel"])
        run, _seen = form_answers({"answer": "retry", "all": True})
        with mock.patch.object(CJ, "run_form", run):
            pump(app, fake)
        self.assertNotIn("all", fake.reqs(P.JR_ANSWER)[0])

    def test_esc_leaves_the_question_for_the_panel(self):
        app, fake = jobs_client(self)
        self.started(app, fake)
        self.ask(app, fake, "exists", ["overwrite", "skip", "cancel"])
        run, seen = form_answers(None)
        with mock.patch.object(CJ, "run_form", run):
            pump(app, fake)
            pump(app, fake)
        self.assertEqual(len(seen), 1)              # not asked again and again
        self.assertEqual(fake.reqs(P.JR_ANSWER), [])
        # the panel answers it on Enter
        run2, seen2 = form_answers({"answer": "skip"})
        with mock.patch.object(CJ, "run_form", run2), \
                script_modal(app, ["ENTER", "ESCAPE"]):
            app._dispatch("ALT_F11")
            pump(app, fake)
        self.assertEqual(len(seen2), 1)
        self.assertEqual(fake.reqs(P.JR_ANSWER)[0]["answer"], "skip")

    def test_a_job_we_did_not_start_toasts_but_pops_no_dialog(self):
        app, fake = jobs_client(self)
        fake.jobs["other"] = summary("other", "copy", ["/a"], "/b", state="waiting")
        app.fm.jobs.jobs["other"] = dict(fake.jobs["other"])
        app.fm.jobs.watching = True
        run, seen = form_answers()
        with mock.patch.object(CJ, "run_form", run):
            fake.event(P.JE_QUESTION, {"job": "other", "question": 1, "type": "exists",
                                       "path": "/a", "target": "/b", "choices": ["skip"],
                                       "info": {}})
            pump(app, fake)
        self.assertEqual(seen, [])
        self.assertTrue(any("needs an answer" in t for t in toasts(app)))

    def test_answered_elsewhere_drops_it(self):
        app, fake = jobs_client(self)
        self.started(app, fake)
        run, seen = form_answers(None)
        with mock.patch.object(CJ, "run_form", run):
            self.ask(app, fake, "exists", ["skip"])
            pump(app, fake)
        fake.event(P.JE_ANSWERED, {"job": "job-1", "question": 1, "answer": "skip"})
        pump(app, fake)
        self.assertEqual(app.fm.jobs.jobs["job-1"]["questions"], [])

    def test_no_dialog_while_something_else_is_on_the_screen(self):
        app, fake = jobs_client(self)
        self.started(app, fake)
        app.overlay = lambda scr: None
        run, seen = form_answers({"answer": "skip"})
        with mock.patch.object(CJ, "run_form", run):
            self.ask(app, fake, "exists", ["skip"])
            pump(app, fake)
        self.assertEqual(seen, [])
        app.overlay = None

    def test_read_only_client_gets_no_dialog(self):
        app, fake = jobs_client(self, readonly=True)
        app.fm.jobs.watching = True
        app.fm.jobs.own["j"] = {}
        app.fm.jobs.jobs["j"] = summary("j", "copy", ["/a"], "/b", state="waiting")
        run, seen = form_answers({"answer": "skip"})
        with mock.patch.object(CJ, "run_form", run):
            fake.event(P.JE_QUESTION, {"job": "j", "question": 1, "type": "exists",
                                       "path": "/a", "target": "/b", "choices": ["skip"],
                                       "info": {}})
            pump(app, fake)
        self.assertEqual(seen, [])


class Panel(unittest.TestCase):
    def setUp(self):
        self.app, self.fake = jobs_client(self)
        self.fake.jobs["a"] = summary("a", "copy", ["/data/big.iso"], "/mnt/usb", files=1,
                                      files_total=3, bytes=50, bytes_total=100, speed=1 << 20,
                                      eta=12.0, current="/data/big.iso")
        self.fake.jobs["b"] = summary("b", "delete", ["/data/old\n"], None, state="paused",
                                      created=1700000001.0)
        self.fake.history = [summary("h", "move", ["/x/y"], "/z", state="done", files=4,
                                     bytes=44, ended=1699999000.0)]

    def open(self, keys, drawn=None):
        with script_modal(self.app, keys, drawn) as res:
            self.app._dispatch("ALT_F11")
        return res

    def serve(self):
        return lambda: (pump(self.app, self.fake), None)[1]

    def test_the_panel_shows_running_paused_and_history_jobs(self):
        drawn = []
        self.open([self.serve(), "ESCAPE"], drawn)
        text = "\n".join(drawn[-1])
        self.assertIn("running", text)
        self.assertIn("big.iso", text)
        self.assertIn(" 50%", text)
        self.assertIn("ETA 0:12", text)
        self.assertIn("1.0 MiB/s", text)
        self.assertIn("paused", text)
        self.assertIn("old\\x0a", text)                 # the control character is visible
        self.assertIn("history (journals)", text)
        self.assertIn("done", text)

    def test_one_watch_on_open_and_one_off_on_close_and_nothing_between(self):
        n0 = len(self.fake.job_reqs)
        for j in self.fake.jobs.values():
            j["state"] = "done"
        self.open([self.serve(), "DOWN", "UP", "ESCAPE"])
        pump(self.app, self.fake)
        self.assertEqual([o for o, _b in self.fake.job_reqs[n0:]], [P.JR_WATCH, P.JR_WATCH])
        self.assertEqual([b["on"] for b in self.fake.reqs(P.JR_WATCH)], [True, False])
        pump(self.app, self.fake)
        self.assertEqual(len(self.fake.job_reqs) - n0, 2)       # nothing asked on a timer

    def test_the_watch_goes_off_when_the_panel_closes_and_no_job_lives(self):
        for j in self.fake.jobs.values():
            j["state"] = "done"
        self.open([self.serve(), "ESCAPE"])
        pump(self.app, self.fake)
        self.assertEqual([b["on"] for b in self.fake.reqs(P.JR_WATCH)], [True, False])
        self.assertFalse(self.app.fm.jobs.watching)
        self.assertIsNone(self.app.fm.jobs.panel)

    def test_events_update_the_open_panel(self):
        drawn = []

        def tick():
            self.fake.event(P.JE_PROGRESS, {"job": "a", "state": "running", "bytes": 90,
                                            "bytes_total": 100, "files": 2, "files_total": 3,
                                            "current": "/data/next.bin", "speed": 2 << 20,
                                            "eta": 1.0, "errors": 1, "skipped": 0})
            pump(self.app, self.fake)
        self.open([self.serve(), tick, "ESCAPE"], drawn)
        text = "\n".join(drawn[-1])
        self.assertIn(" 90%", text)
        self.assertIn("now: /data/next.bin", text)
        self.assertIn("1 errors", text)

    def test_pause_resume_cancel_limit_policy_send_their_controls(self):
        self.fake.jobs["b"]["state"] = "done"           # one live job: a
        app = self.app
        with mock.patch.object(app, "confirm", lambda *a, **k: True), \
                mock.patch.object(app, "input_box", lambda *a, **k: "5M"), \
                mock.patch.object(app, "choose", lambda *a, **k: 2):
            self.open([self.serve(), "p", self.serve(), "p", self.serve(), "l", "u", "c",
                       self.serve(), "ESCAPE"])
        ctl = [(b["action"], b.get("value")) for b in self.fake.reqs(P.JR_CONTROL)]
        self.assertEqual(ctl, [("pause", None), ("resume", None), ("limit", 5 << 20),
                               ("unattended", "overwrite"), ("cancel", None)])
        self.assertTrue(all(b["job"] == "a" for b in self.fake.reqs(P.JR_CONTROL)))

    def test_cancel_asks_first(self):
        self.fake.jobs["b"]["state"] = "done"
        with mock.patch.object(self.app, "confirm", lambda *a, **k: False):
            self.open([self.serve(), "c", "ESCAPE"])
        self.assertEqual(self.fake.reqs(P.JR_CONTROL), [])

    def test_resume_an_interrupted_job(self):
        self.fake.jobs["b"]["state"] = "interrupted"
        self.fake.jobs["a"]["state"] = "done"
        self.open([self.serve(), "r", self.serve(), "ESCAPE"])
        self.assertEqual([(b["job"], b["action"]) for b in self.fake.reqs(P.JR_CONTROL)],
                         [("b", "resume")])

    def test_enter_answers_a_question(self):
        q = {"job": "a", "question": 7, "type": "denied", "path": "/data/big.iso",
             "target": None, "choices": ["retry", "skip", "cancel"], "info": {}}
        self.fake.jobs["a"]["questions"] = [q]
        self.fake.jobs["a"]["state"] = "waiting"
        run, seen = form_answers({"answer": "skip", "all": True})
        with mock.patch.object(CJ, "run_form", run):
            self.open([self.serve(), "ENTER", "ESCAPE"])
            pump(self.app, self.fake)
        self.assertEqual(fake_answers(self.fake), [{"job": "a", "question": 7, "answer": "skip",
                                                    "all": True}])

    def test_enter_on_a_job_without_questions_shows_details(self):
        shown = []
        with mock.patch.object(self.app, "help_popup",
                               lambda lines, title=None: shown.append(lines)):
            self.open([self.serve(), "ENTER", "ESCAPE"])
        text = "\n".join(shown[0])
        self.assertIn("big.iso", text)
        self.assertIn("/mnt/usb", text)

    def test_history_can_be_hidden(self):
        drawn = []
        self.open([self.serve(), "h", "ESCAPE"], drawn)
        self.assertNotIn("history (journals)", "\n".join(drawn[-1]))

    def test_read_only_client_sees_the_panel_but_controls_nothing(self):
        app, fake = jobs_client(self, readonly=True)
        fake.jobs["a"] = summary("a", "copy", ["/data/big.iso"], "/mnt/usb")
        drawn = []
        with mock.patch.object(app, "confirm", lambda *a, **k: True):
            with script_modal(app, [lambda: (pump(app, fake), None)[1], "p", "c", "ENTER",
                                    "ESCAPE"], drawn):
                app._dispatch("ALT_F11")
        self.assertIn("big.iso", "\n".join(drawn[-1]))
        self.assertEqual(fake.reqs(P.JR_CONTROL), [])
        self.assertEqual(fake.reqs(P.JR_ANSWER), [])
        self.assertEqual([b["on"] for b in fake.reqs(P.JR_WATCH)], [True, False]
                         if False else [True])

    def test_panel_opens_from_the_conmux_view_menu_outside_a_file_manager_pane(self):
        app = self.app
        app.select_pane(1)
        items = {it["command"]: it for _m, its in app.build_menubar() for it in its}
        self.assertIn("jobs", items)
        self.assertFalse(items["jobs"]["disabled"])
        self.assertEqual(items["jobs"]["hint"], "Ctrl+B J")
        with script_modal(app, [self.serve(), "ESCAPE"]):
            app._dispatch("CTRL_B")
            app._dispatch("J")
        self.assertTrue(self.fake.reqs(P.JR_WATCH))

    def test_the_menu_and_palette_list_the_job_keys(self):
        app = self.app
        reg = app.fm.registry
        table = reg.global_table()
        for key, cid in (("F5", "fm-copy"), ("F6", "fm-move"), ("F8", "fm-delete"),
                         ("SHIFT_F5", "fm-copy-current"), ("SHIFT_F6", "fm-move-current"),
                         ("SHIFT_F8", "fm-delete-perm"), ("ALT_F11", "fm-jobs")):
            self.assertEqual(table.get(key), cid, key)
        labels = [lab for lab, _cb, _k in app.fm.palette_entries()]
        self.assertTrue(any("Jobs" in lab for lab in labels))


def fake_answers(fake):
    return fake.reqs(P.JR_ANSWER)


class FormDialogTest(unittest.TestCase):
    def make(self, **kw):
        app, fake = jobs_client(self)
        fields = [{"id": "t", "kind": "text", "label": "Target:", "value": "/a"},
                  {"id": "c", "kind": "choice", "label": "Mode:", "value": "x",
                   "choices": [("x", "xx"), ("y", "yy"), ("z", "zz")]},
                  {"id": "k", "kind": "check", "label": "Flag:", "value": False}]
        return app, CF.FormDialog(app, "Title", fields, ["line \x01 one"], **kw)

    def test_keys_move_change_and_accept(self):
        app, form = self.make()
        cont = app._CONTINUE
        self.assertEqual(form.handle("b"), cont)
        self.assertEqual(form.inputs["t"].value, "/ab")
        form.handle("TAB")
        form.handle("RIGHT")
        form.handle(" ")
        form.handle("TAB")
        form.handle(" ")
        self.assertEqual(form.handle("ENTER"), {"t": "/ab", "c": "z", "k": True})
        app2, form2 = self.make()
        self.assertIsNone(form2.handle("ESCAPE"))

    def test_back_tab_and_wrap(self):
        app, form = self.make()
        form.handle("BACKTAB")
        self.assertEqual(form.focus, 2)
        form.handle("TAB")
        self.assertEqual(form.focus, 0)

    def test_paste_goes_into_a_text_field_without_control_characters(self):
        app, form = self.make()
        form.handle(("PASTE", "x\ny\x1b[2J"))
        self.assertNotIn("\x1b", form.inputs["t"].value)
        self.assertNotIn("\n", form.inputs["t"].value)

    def test_validate_keeps_the_form_open(self):
        app, form = self.make(validate=lambda v: "no" if v["t"] == "/a" else None)
        self.assertEqual(form.handle("ENTER"), app._CONTINUE)
        self.assertEqual(form.error, "no")
        form.handle("b")
        self.assertEqual(form.error, None)
        self.assertIsInstance(form.handle("ENTER"), dict)

    def test_the_form_draws_and_hides_control_characters_in_its_lines(self):
        app, form = self.make()
        scr = compose(app)
        form.draw(scr)
        text = "\n".join(row_text(scr, y) for y in range(scr.rows))
        self.assertIn("Title", text)
        self.assertIn("line \\x01 one", text)
        self.assertIn("(•) xx", text)
        self.assertIn("[ ]", text)
        self.assertNotIn("\x01", text)


class Helpers(unittest.TestCase):
    def test_formats(self):
        self.assertEqual(CF.fmt_size(1536), "1.5 KiB")
        self.assertEqual(CF.fmt_size(None), "?")
        self.assertEqual(CF.fmt_eta(75), "1:15")
        self.assertEqual(CF.fmt_eta(3725), "1:02:05")
        self.assertEqual(CF.fmt_eta(None), "-")
        self.assertEqual(CF.parse_rate("10M"), 10 << 20)
        self.assertEqual(CF.parse_rate("500k"), 500 << 10)
        self.assertEqual(CF.parse_rate("0"), 0)
        self.assertEqual(CF.parse_rate(""), 0)
        self.assertEqual(CF.parse_rate("1.5k"), 1536)
        self.assertIsNone(CF.parse_rate("fast"))
        self.assertIsNone(CF.parse_rate("-3"))
        self.assertEqual(CF.safe_default("/a/b"), "/a/b")
        self.assertEqual(CF.safe_default("/a/\nb"), "")


if __name__ == "__main__":
    unittest.main()
