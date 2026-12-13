"""F7.8: copy and move between hosts (a job that runs in the client), end to end."""
import os
import signal
import time
import unittest

from tests import support
from tests.remote_support import HOST, LOC, REM, RemoteBase, sha, tree_digest
from tests.support import LINUX

WEIRD = [b"sp ace", b"qu'ote", b'dq"uote', b"new\nline", b"bad\xff\xfebytes", b"tab\tname", b"-dash"]


@unittest.skipUnless(LINUX, "conmux is Linux only")
class Copy(RemoteBase):
    def make_tree(self, root, big=0):
        src = os.path.join(root, "src")
        os.mkdir(src)
        bs = os.fsencode(src)
        for i, n in enumerate(WEIRD):
            with open(os.path.join(bs, n), "wb") as f:
                f.write(b"data %d " % i * (i + 1) * 50)
        os.mkdir(os.path.join(bs, b"sub dir"))
        os.mkdir(os.path.join(bs, b"empty"))
        with open(os.path.join(bs, b"sub dir", b"in.txt"), "wb") as f:
            f.write(b"inside\n")
        os.symlink(b"sub dir/in.txt", os.path.join(bs, b"link-in"))
        with open(os.path.join(root, "outside.txt"), "wb") as f:
            f.write(b"outside the tree\n")
        os.symlink(b"../outside.txt", os.path.join(bs, b"link-out"))
        os.chmod(os.path.join(bs, b"sub dir", b"in.txt"), 0o750)
        if big:
            with open(os.path.join(bs, b"big.bin"), "wb") as f:
                f.write(os.urandom(big))
        return src

    def start(self, big=0):
        self.start_remote()
        self.src = self.make_tree(self.lroot, big)
        a, fm = self.new_client()
        self.right_to_remote(a, fm, self.rroot)
        return a, fm

    def select_src_and_copy(self, a, fm, key="F5", form=(), side=0):
        """The cursor on ``src`` of panel ``side``, then F5 (``key``), the form (``form``: keys
        pressed in it before Enter)."""
        a.keys("ALT_s")
        a.wait_fm(fm, **{"sides__%d__cursor" % side: "src", "sides__%d__resolving" % side: False})
        a.keys("ESCAPE")
        a.keys(key)
        a.ok("wait_jobs", expect={"overlay": True})
        a.keys(*form)
        a.keys("ENTER")

    def test_copy_a_tree_local_to_remote(self):
        a, fm = self.start()
        self.select_src_and_copy(a, fm)
        a.ok("wait_xfer", expect={"states": ["done"]})
        got = tree_digest(os.path.join(self.rtree, "src"))
        want = tree_digest(self.src)
        # the link that leaves the tree became the file it points to
        self.assertEqual(got[b"link-in"], want[b"link-in"])
        self.assertEqual(got[b"link-out"][0], "f")
        del got[b"link-out"], want[b"link-out"]
        self.assertEqual(got, want)

    def test_copy_a_tree_remote_to_local(self):
        self.start_remote()
        self.src = self.make_tree(self.rtree)
        a, fm = self.new_client()
        self.right_to_remote(a, fm, self.rroot)
        a.keys("TAB")
        a.wait_fm(fm, active=1, sides__1__rows="src")
        a.keys("ALT_s")
        a.wait_fm(fm, sides__1__cursor="src", sides__1__resolving=False)
        a.keys("ESCAPE", "F5")
        a.ok("wait_jobs", expect={"overlay": True})
        a.keys("ENTER")
        a.ok("wait_xfer", expect={"states": ["done"]})
        got = tree_digest(os.path.join(self.lroot, "src"))
        want = tree_digest(self.src)
        self.assertEqual(got[b"link-in"], want[b"link-in"])
        self.assertEqual(got[b"link-out"][0], "f")
        del got[b"link-out"], want[b"link-out"]
        self.assertEqual(got, want)
        # nothing was left behind: no temporary files on either side
        for root in (self.lroot, self.rtree):
            for d, dirs, files in os.walk(os.fsencode(root)):
                self.assertEqual([f for f in files if f.startswith(b".conmux-")], [])

    def answer_questions(self, a, answers):
        """The dialogs a job of this client asks come up one at a time: each is answered with
        the keys of the next entry of ``answers`` (the choices are overwrite, skip, rename,
        newer, cancel; Right moves to the next)."""
        import time
        end = time.monotonic() + 30
        n = 0
        while n < len(answers):
            r = a.call("jobs")
            if r["overlay"] and any(j.get("questions") for j in r["jobs"].values()):
                a.keys(*answers[n])
                n += 1
            elif time.monotonic() > end:
                self.fail("no question %d: %r" % (n, r))
            else:
                a.call("wait_frame", timeout=0.3)

    def test_an_existing_file_asks_and_the_answer_is_obeyed(self):
        self.start_remote()
        self.src = self.make_tree(self.lroot)
        os.mkdir(os.path.join(self.rtree, "src"))
        for n in (b"sp ace", b"qu'ote"):
            with open(os.path.join(os.fsencode(self.rtree), b"src", n), "wb") as f:
                f.write(b"OLD")
        a, fm = self.new_client()
        self.right_to_remote(a, fm, self.rroot)
        self.select_src_and_copy(a, fm)
        # asked in the order of the names: qu'ote (overwrite), then sp ace (skip)
        self.answer_questions(a, [["ENTER"], ["RIGHT", "ENTER"]])
        a.ok("wait_xfer", expect={"states": ["done"]})
        rd = os.path.join(os.fsencode(self.rtree), b"src")
        with open(os.path.join(rd, b"qu'ote"), "rb") as f:
            self.assertNotEqual(f.read(), b"OLD")                 # overwritten
        with open(os.path.join(rd, b"sp ace"), "rb") as f:
            self.assertEqual(f.read(), b"OLD")                    # skipped
        info = a.call("remote")["xfers"]
        self.assertEqual(list(info.values())[0]["skipped"], 1)


    def _timed_big(self, direction):
        """One 50 MB file across: returns (seconds, MB/s). Prints the raw numbers."""
        import time
        size = int(os.environ.get("CONMUX_XFER_BIG", 50 << 20))
        self.start_remote()
        srcroot = self.lroot if direction == "up" else self.rtree
        src = os.path.join(srcroot, "src")
        os.mkdir(src)
        with open(os.path.join(src, "big.bin"), "wb") as f:
            for _ in range(size >> 20):
                f.write(os.urandom(1 << 20))
        a, fm = self.new_client()
        self.right_to_remote(a, fm, self.rroot)
        if direction == "down":
            a.keys("TAB")
            a.wait_fm(fm, active=1, sides__1__rows="src")
        side = 0 if direction == "up" else 1
        a.keys("ALT_s")
        a.wait_fm(fm, **{"sides__%d__cursor" % side: "src", "sides__%d__resolving" % side: False})
        a.keys("ESCAPE", "F5")
        a.ok("wait_jobs", expect={"overlay": True})
        load0 = os.getloadavg()
        t0 = time.monotonic()
        a.keys("ENTER")
        a.ok("wait_xfer", expect={"states": ["done"]}, timeout=120)
        dt = time.monotonic() - t0
        dst = os.path.join(self.rtree if direction == "up" else self.lroot, "src", "big.bin")
        self.assertEqual(sha(dst), sha(os.path.join(src, "big.bin")))
        mbs = size / dt / (1 << 20)
        print("\nXFER %s %d MB in %.2f s = %.1f MB/s (load average before %s, after %s)"
              % (direction, size >> 20, dt, mbs, "%.2f" % load0[0], "%.2f" % os.getloadavg()[0]))
        return dt, mbs

    def test_a_50_mb_file_each_way_is_equal_by_sha256(self):
        self._timed_big("up")

    def test_a_50_mb_file_the_other_way(self):
        self._timed_big("down")


    def test_move_local_to_remote_deletes_the_sources_after_the_copy(self):
        a, fm = self.start()
        self.select_src_and_copy(a, fm, key="F6")
        a.ok("wait_xfer", expect={"states": ["done"]})
        got = tree_digest(os.path.join(self.rtree, "src"))
        self.assertIn(b"sub dir/in.txt", got)
        end = __import__("time").monotonic() + 15
        while os.path.exists(self.src) and __import__("time").monotonic() < end:
            a.call("wait_frame", timeout=0.2)
        self.assertFalse(os.path.exists(self.src))              # the source went, after the copy

    def test_move_keeps_the_source_when_something_could_not_be_copied(self):
        a, fm = self.start()
        os.mkfifo(os.path.join(self.src, "a-fifo"))              # not a regular file: skipped
        self.select_src_and_copy(a, fm, key="F6")
        a.ok("wait_xfer", expect={"states": ["done"]})
        info = list(a.call("remote")["xfers"].values())[0]
        self.assertEqual(info["skipped"], 1)
        self.assertTrue(os.path.exists(os.path.join(self.src, "sp ace")))   # nothing was deleted

    def test_move_keeps_the_source_of_a_skipped_file(self):
        self.start_remote()
        self.src = self.make_tree(self.lroot)
        os.mkdir(os.path.join(self.rtree, "src"))
        with open(os.path.join(self.rtree, "src", "sp ace"), "wb") as f:
            f.write(b"OLD")
        before = tree_digest(self.src)
        a, fm = self.new_client()
        self.right_to_remote(a, fm, self.rroot)
        self.select_src_and_copy(a, fm, key="F6")
        self.answer_questions(a, [["RIGHT", "ENTER"]])                       # skip
        a.ok("wait_xfer", expect={"states": ["done"]})
        with open(os.path.join(self.rtree, "src", "sp ace"), "rb") as f:
            self.assertEqual(f.read(), b"OLD")
        self.assertEqual(tree_digest(self.src), before)                      # nothing was deleted
        info = list(a.call("remote")["xfers"].values())[0]
        self.assertIn("1 of 1 sources stay", info["message"])

    def test_sha256_verification_runs_a_checksum_job_on_each_side(self):
        from conmux import proto as P
        from tests import jobs_support
        a, fm = self.start()
        self.select_src_and_copy(a, fm, form=("TAB", "TAB", "RIGHT"))
        a.ok("wait_xfer", expect={"states": ["done"]})
        info = list(a.call("remote")["xfers"].values())[0]
        self.assertEqual(info["errors"], 0, info)
        for name, sock in ((LOC, self.env.socket(LOC)), (REM, self.renv.socket(REM))):
            c = jobs_support.JobClient(sock)
            self.addCleanup(c.close)
            c.hello()
            ok, res = c.job(P.JR_LIST)
            ops = [j["op"] for j in res["jobs"]]
            self.assertIn("checksum", ops, (name, ops))

    def test_both_panels_on_the_same_host_copy_with_the_hosts_own_job_host(self):
        self.start_remote()
        self.src = self.make_tree(self.rtree)
        os.mkdir(os.path.join(self.rtree, "to"))
        a, fm = self.new_client()
        self.right_to_remote(a, fm, self.rroot)
        a.keys("ALT_F10")                                         # the left panel too
        a.ok("wait_jobs", expect={"overlay": True})
        a.keys("DOWN", "ENTER")                                   # the host used before
        a.wait_fm(fm, sides__0__rhost=HOST, sides__0__rup=True)
        self.goto(a, self.rroot)
        a.wait_fm(fm, sides__0__shown=self.rroot, sides__0__rows="src")
        a.keys("ALT_t")
        a.wait_fm(fm, sides__0__cursor="to", sides__0__resolving=False)
        a.keys("ESCAPE", "ENTER")
        a.wait_fm(fm, sides__0__shown=os.path.join(self.rroot, "to"))
        a.keys("TAB")
        a.keys("ALT_s")
        a.wait_fm(fm, sides__1__cursor="src", sides__1__resolving=False)
        a.keys("ESCAPE", "F5")
        a.ok("wait_jobs", expect={"overlay": True})
        a.keys("ENTER")
        end = __import__("time").monotonic() + 15
        while not os.path.exists(os.path.join(self.rtree, "to", "src", "sub dir", "in.txt")):
            a.call("wait_frame", timeout=0.2)
            self.assertLess(__import__("time").monotonic(), end)
        self.assertEqual(a.call("remote")["xfers"], {})           # no transfer through this client

    def test_pause_and_cancel_from_the_jobs_panel_text(self):
        a, fm = self.start()
        os.mkdir(os.path.join(self.rtree, "src"))
        with open(os.path.join(self.rtree, "src", "sp ace"), "wb") as f:
            f.write(b"OLD")
        self.select_src_and_copy(a, fm)
        a.ok("wait_xfer", expect={"any": "waiting"})
        a.keys("ESCAPE")
        a.ok("jobctl", action="pause")
        a.ok("wait_xfer", expect={"states": ["paused"]})
        a.keys("ALT_F11")                                         # the jobs panel says it plainly
        a.ok("wait_jobs", expect={"panel": True, "line": "paused"})
        text = " ".join(a.call("jobs")["panel_lines"])
        self.assertIn("host to host", " ".join(j.get("message", "") for j in
                                              a.call("remote")["xfers"].values()))
        a.keys("ESCAPE")
        a.ok("jobctl", action="resume")
        a.ok("wait_xfer", expect={"states": ["waiting"]})
        a.keys("ESCAPE")
        a.ok("jobctl", action="cancel")
        a.ok("wait_xfer", expect={"states": ["cancelled"]})

    def test_f4_on_a_remote_file_offers_to_copy_it_here_and_edit_it(self):
        self.start_remote()
        with open(os.path.join(self.rtree, "note.txt"), "wb") as f:
            f.write(b"remote note\n")
        a, fm = self.new_client()
        self.right_to_remote(a, fm, self.rroot)
        a.keys("TAB")
        a.wait_fm(fm, active=1, sides__1__rows="note.txt")
        a.keys("DOWN", "F4")
        a.ok("wait_jobs", expect={"overlay": True})               # the offer (No is the default)
        a.keys("y")
        a.wait_fm(fm, model__editor__path=os.path.join(self.lroot, "note.txt"))
        with open(os.path.join(self.lroot, "note.txt"), "rb") as f:
            self.assertEqual(f.read(), b"remote note\n")


@unittest.skipUnless(LINUX, "conmux is Linux only")
class Interrupted(RemoteBase):
    """A transfer that stops half way: 20 small files go over, the last one finds a file on
    the target and waits for an answer. Then the job is cancelled, the link is killed or the
    client dies, and the transfer is taken up again: the 20 are not copied a second time."""
    N = 20

    def setUp(self):
        RemoteBase.setUp(self)
        self.start_remote()
        self.src = os.path.join(self.lroot, "src")
        os.mkdir(self.src)
        for i in range(self.N):
            with open(os.path.join(self.src, "f%02d" % i), "wb") as f:
                f.write(os.urandom(3000 + i))
        with open(os.path.join(self.src, "zz-conflict"), "wb") as f:
            f.write(b"NEW" * 100)
        os.mkdir(os.path.join(self.rtree, "src"))
        with open(os.path.join(self.rtree, "src", "zz-conflict"), "wb") as f:
            f.write(b"OLD")
        self.dst = os.path.join(self.rtree, "src")

    def start_copy(self):
        a, fm = self.new_client()
        self.right_to_remote(a, fm, self.rroot)
        a.keys("ALT_s")
        a.wait_fm(fm, sides__0__cursor="src", sides__0__resolving=False)
        a.keys("ESCAPE", "F5")
        a.ok("wait_jobs", expect={"overlay": True})
        a.keys("ENTER")
        a.ok("wait_xfer", expect={"any": "waiting"})
        return a, fm

    def finger(self):
        """The inode and mtime of every copied file: a file copied again gets new ones."""
        out = {}
        for i in range(self.N):
            st = os.stat(os.path.join(self.dst, "f%02d" % i))
            out[i] = (st.st_ino, st.st_mtime_ns)
        return out

    def check_done(self):
        for i in range(self.N):
            self.assertEqual(sha(os.path.join(self.dst, "f%02d" % i)),
                             sha(os.path.join(self.src, "f%02d" % i)))
        self.assertEqual(sha(os.path.join(self.dst, "zz-conflict")),
                         sha(os.path.join(self.src, "zz-conflict")))
        left = [n for n in os.listdir(self.dst) if n.startswith(".conmux-")]
        self.assertEqual(left, [])

    def test_cancel_in_the_middle_and_resume(self):
        a, fm = self.start_copy()
        info = list(a.call("remote")["xfers"].values())[0]
        self.assertEqual(info["files"], self.N)
        a.keys("ESCAPE")                                # leave the question open, close its dialog
        a.ok("jobctl", action="cancel")
        a.ok("wait_xfer", expect={"states": ["cancelled"]})
        before = self.finger()
        with open(os.path.join(self.dst, "zz-conflict"), "rb") as f:
            self.assertEqual(f.read(), b"OLD")          # the file that waited was never touched
        a.ok("jobctl", action="resume")
        self.answer_questions(a, [["ENTER"]])
        a.ok("wait_xfer", expect={"states": ["done"]})
        self.assertEqual(self.finger(), before)         # not copied again
        self.check_done()

    answer_questions = Copy.answer_questions

    def test_the_link_dies_in_the_middle_and_the_transfer_resumes_after_reconnecting(self):
        a, fm = self.start_copy()
        before = self.finger()
        os.kill(self.standin_runs()[0]["pid"], __import__("signal").SIGKILL)
        a.ok("wait_xfer", expect={"states": ["interrupted"]})
        a.keys("ESCAPE")
        a.wait_fm(fm, sides__1__placeholder=True)
        job = list(a.call("remote")["xfers"].values())[0]
        self.assertIn("r resumes", job["message"])
        a.keys("TAB", "ENTER")                          # the "not connected" row connects again
        a.wait_fm(fm, sides__1__rup=True, sides__1__placeholder=False)
        a.ok("jobctl", action="resume")
        self.answer_questions(a, [["ENTER"]])
        a.ok("wait_xfer", expect={"states": ["done"]})
        self.assertEqual(self.finger(), before)
        self.check_done()
        self.assertEqual(len(self.standin_runs()), 2)

    def test_the_client_is_killed_and_a_new_client_offers_the_transfer(self):
        a, fm = self.start_copy()
        before = self.finger()
        a.proc.kill()
        a.proc.wait()
        b = self.driver(["attach", "-L", LOC, "-t", "s"])
        b.ok("wait_panes", count=1)
        fmb = self.fm_pane(b)
        b.wait_fm(fmb, sides__1__rup=True)              # nobody held the link: this client does
        b.ok("wait_xfer", expect={"states": ["interrupted"]})
        b.ok("jobctl", action="resume")
        self.answer_questions(b, [["ENTER"]])
        b.ok("wait_xfer", expect={"states": ["done"]})
        self.assertEqual(self.finger(), before)
        self.check_done()


@unittest.skipUnless(LINUX, "conmux is Linux only")
class Hostile(RemoteBase):
    """The remote host is not to be trusted: its names are data (a stand-in server that lists
    ``../escape``, ``/abs``, ``a/b``, ``.``, ``..``, a name of 65 535 bytes, control characters);
    nothing is written outside the local target."""

    def setUp(self):
        RemoteBase.setUp(self)
        self.cenv["STANDIN_FAKE"] = "from tests.fake_remote import main; main()"
        self.cenv["FAKE_MODE"] = "hostile"

    def snapshot(self):
        out = set()
        for root in (self.env.root,):
            for d, dirs, files in os.walk(os.fsencode(root)):
                if b"/run" in d or b"/state" in d or b"/xdg-config" in d:
                    continue
                for n in dirs + files:
                    out.add(os.path.join(d, n))
        return out

    def copy_h(self, a, fm):
        a.keys("TAB")
        a.wait_fm(fm, active=1, sides__1__rows="h")
        a.keys("ALT_h")
        a.wait_fm(fm, sides__1__cursor="h", sides__1__resolving=False)
        a.keys("ESCAPE", "F5")
        a.ok("wait_jobs", expect={"overlay": True})
        a.keys("ENTER")

    def test_a_hostile_listing_writes_nothing_outside_the_target(self):
        a, fm = self.new_client()
        self.right_to_remote(a, fm, "/")
        before = self.snapshot()
        self.copy_h(a, fm)
        a.ok("wait_xfer", expect={"states": ["done"]})
        info = list(a.call("remote")["xfers"].values())[0]
        after = self.snapshot()
        new = sorted(after - before)
        inside = os.path.join(os.fsencode(self.lroot), b"h")
        for p in new:
            self.assertTrue(p == inside or p.startswith(inside + b"/"), p)
        names = sorted(os.listdir(inside))
        # what was a name arrived; what was not one is reported, never used as a path
        self.assertIn(b"ok.txt", names)
        self.assertIn(b"nl\nname", names)
        self.assertIn(b"esc\x1b[31mred", names)
        self.assertNotIn(b"escape", names)
        self.assertNotIn(b"abs", names)
        self.assertEqual([n for n in names if len(n) > 255], [])
        self.assertFalse(os.path.exists(os.path.join(self.env.root, "escape")))
        self.assertFalse(os.path.exists("/abs"))
        self.assertGreaterEqual(info["errors"], 5)              # ../escape /abs a/b . .. + the long one
        reasons = [e[1] for e in info["error_list"]]
        self.assertIn("bad-name", reasons)
        # a link that leaves the tree is not made: the file it points to is not there either
        # (the fake has none), and the one that stays inside is a link
        self.assertTrue(os.path.islink(os.path.join(inside, b"link-ok")))
        self.assertEqual(os.readlink(os.path.join(inside, b"link-ok")), b"ok.txt")
        self.assertFalse(os.path.lexists(os.path.join(inside, b"link-up")))
        with open(os.path.join(inside, b"sub", b"in.txt"), "rb") as f:
            self.assertEqual(f.read(), b"012")

    def test_a_host_that_lies_about_sizes_is_reported_and_leaves_no_partial_file(self):
        self.cenv["FAKE_MODE"] = "liar"
        a, fm = self.new_client()
        self.right_to_remote(a, fm, "/")
        self.copy_h(a, fm)
        a.ok("wait_xfer", expect={"any": "failed"})
        info = list(a.call("remote")["xfers"].values())[0]
        self.assertEqual(info["errors"], 2)
        self.assertEqual(sorted(e[1] for e in info["error_list"]), ["changed", "changed"])
        d = os.path.join(self.lroot, "h")
        self.assertEqual(os.listdir(d), [])                      # no file, no temporary file

    def test_a_host_without_a_file_system_service_is_refused_with_a_message(self):
        self.cenv["FAKE_MODE"] = "nocaps"
        a, fm = self.new_client()
        a.keys("TAB", "ALT_F10")
        a.ok("wait_jobs", expect={"overlay": True})
        a.type(HOST)
        a.keys("TAB", "ENTER")
        a.ok("wait_jobs", expect={"toast": "no file-system service"})
        self.assertIsNone(a.pane(fm)["sides"][1]["rhost"])


@unittest.skipUnless(LINUX, "conmux is Linux only")
class RemoteJobs(RemoteBase):
    """Delete, make folder, rename and attributes on the remote side are jobs of the remote
    server's own job host: they go on when the client detaches."""

    def setUp(self):
        RemoteBase.setUp(self)
        self.start_remote()

    def remote_panel(self):
        a, fm = self.new_client()
        self.right_to_remote(a, fm, self.rroot)
        a.keys("TAB")
        a.wait_fm(fm, active=1)
        return a, fm

    def jobclient(self):
        from tests import jobs_support
        c = jobs_support.JobClient(self.renv.socket(REM))
        self.addCleanup(c.close)
        c.hello(mode="files")
        return c

    def test_make_folder_on_the_remote_side(self):
        a, fm = self.remote_panel()
        a.keys("F7")
        a.ok("wait_jobs", expect={"overlay": True})
        a.type("new dir\r")
        a.wait_fm(fm, sides__1__rows="new dir")
        self.assertTrue(os.path.isdir(os.path.join(self.rtree, "new dir")))
        self.assertFalse(os.path.exists(os.path.join(self.lroot, "new dir")))

    def test_make_folder_on_the_remote_side_is_made_after_the_client_detached(self):
        a, fm = self.remote_panel()
        pid = self.rctl().ok("job-status", {"start": True})["pid"]
        a.keys("F7")
        a.ok("wait_jobs", expect={"overlay": True})
        os.kill(pid, signal.SIGSTOP)
        self.addCleanup(os.kill, pid, signal.SIGCONT)
        a.type("made later\r")
        a.ok("wait_xfer", expect={"starting": 1})
        a.keys("CTRL_B", "d")
        self.assertEqual(a.wait_exit()["exit"], 0)
        self.assertTrue(support.wait_exit(self.standin_runs()[0]["pid"]))
        self.assertFalse(os.path.exists(os.path.join(self.rtree, "made later")))
        os.kill(pid, signal.SIGCONT)
        end = time.monotonic() + 15
        c = self.jobclient()
        while not os.path.isdir(os.path.join(self.rtree, "made later")) and time.monotonic() < end:
            c.pump(0.1)
        self.assertTrue(os.path.isdir(os.path.join(self.rtree, "made later")))

    def test_delete_on_the_remote_side_goes_on_after_the_client_detached(self):
        """The remote job host is stopped (SIGSTOP) while the client asks for the delete and
        detaches; it is let go afterwards and runs the job with nobody attached."""
        from conmux import proto as P
        victim = os.path.join(self.rtree, "victim")
        os.makedirs(os.path.join(victim, "sub"))
        for i in range(30):
            with open(os.path.join(victim, "sub", "f%d" % i), "wb") as f:
                f.write(b"x")
        a, fm = self.remote_panel()
        a.wait_fm(fm, sides__1__rows="victim")
        a.keys("ALT_v")
        a.wait_fm(fm, sides__1__cursor="victim", sides__1__resolving=False)
        a.keys("ESCAPE")
        pid = self.rctl().ok("job-status", {"start": True})["pid"]
        a.keys("SHIFT_F8")
        a.ok("wait_jobs", expect={"overlay": True})
        os.kill(pid, signal.SIGSTOP)
        self.addCleanup(os.kill, pid, signal.SIGCONT)
        a.keys("ENTER")                                          # JR_START goes to the stopped host
        a.ok("wait_xfer", expect={"starting": 1})
        a.keys("CTRL_B", "d")
        self.assertEqual(a.wait_exit()["exit"], 0)
        self.assertTrue(support.wait_exit(self.standin_runs()[0]["pid"]))     # the link is closed
        self.assertTrue(os.path.exists(victim))                  # nothing ran: the host is stopped
        os.kill(pid, signal.SIGCONT)
        c = self.jobclient()
        end = time.monotonic() + 15
        while os.path.exists(victim) and time.monotonic() < end:
            c.pump(0.1)
        self.assertFalse(os.path.exists(victim))
        ok, res = c.job(P.JR_LIST)
        self.assertEqual([j["state"] for j in res["jobs"] if j["op"] == "delete"], ["done"])
        # a client that attaches later reconnects and its jobs panel shows that job, with its host
        b = self.driver(["attach", "-L", LOC, "-t", "s"])
        b.ok("wait_panes", count=1)
        fmb = self.fm_pane(b)
        b.wait_fm(fmb, sides__1__rup=True)
        b.keys("ALT_F11")
        b.ok("wait_jobs", expect={"panel": True, "line": "[%s]" % HOST})
        line = [t for t in b.call("jobs")["panel_lines"] if "[%s]" % HOST in t][0]
        self.assertIn("done", line)
        self.assertIn("delete", line)

    def test_rename_on_the_remote_side(self):
        for n in ("old1.txt", "old2.txt"):
            with open(os.path.join(self.rtree, n), "wb") as f:
                f.write(b"x")
        a, fm = self.remote_panel()
        a.wait_fm(fm, sides__1__rows="old2.txt")
        a.keys("DOWN", "INSERT", "INSERT")                       # old1.txt, old2.txt
        a.wait_fm(fm, sides__1__sel=["old1.txt", "old2.txt"])
        a.keys("CTRL_F8")
        a.ok("wait_jobs", expect={"overlay": True})
        a.keys("TAB", "TAB")                                     # name mask, extension mask, search
        a.type("old")
        a.keys("TAB")
        a.type("new\r")
        a.wait_fm(fm, sides__1__rows="new2.txt")
        self.assertEqual(sorted(n for n in os.listdir(self.rtree) if n.endswith(".txt")),
                         ["new1.txt", "new2.txt"])

    def test_attributes_on_the_remote_side(self):
        with open(os.path.join(self.rtree, "f.txt"), "wb") as f:
            f.write(b"x")
        os.chmod(os.path.join(self.rtree, "f.txt"), 0o644)
        a, fm = self.remote_panel()
        a.wait_fm(fm, sides__1__rows="f.txt")
        a.keys("DOWN", "CTRL_A")
        a.ok("wait_jobs", expect={"overlay": True})
        a.keys("TAB", "TAB", "TAB", "TAB", *(["BACKSPACE"] * 6))
        a.type("0600\r")
        import time
        end = time.monotonic() + 15
        while (os.stat(os.path.join(self.rtree, "f.txt")).st_mode & 0o7777) != 0o600:
            a.call("wait_frame", timeout=0.3)
            self.assertLess(time.monotonic(), end)


if __name__ == "__main__":
    unittest.main()
