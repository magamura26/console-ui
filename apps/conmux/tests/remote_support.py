"""Test helpers for the remote panel (F7.8), Linux only.

``RemoteBase`` sets up two machines on one box: the *local* one (a TempEnv,
a server called ``loc``, the headless client processes) and the *remote* one
(its own TempEnv, its own HOME, a server called ``rem``). ``ssh`` is the
stand-in of X7.13 (``ssh_support``) with ``STANDIN_ENV`` pointing the remote
command at the remote machine's XDG directories, so ``conmux proxy -L rem``
reaches the second server and nothing else. Real ssh is not used.

    self.lroot / self.rroot          the trees each side holds files in
    self.driver(args)                a client process (``FmDriver``)
    self.open_remote_panel(d, fm)    right panel -> remote host, at ``self.rroot``
"""
import hashlib
import json
import os
import signal
import time
import unittest

from tests import support
from tests import ssh_support
from tests.test_fm_e2e import FmDriver
from tests.test_mvp import TIMEOUT

LOC = "loc"
REM = "rem"
HOST = "remote.example"
SIZE = (120, 40)


def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(1 << 20)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def tree_digest(root):
    """``{relative path (bytes): ("d",) | ("l", target) | ("f", size, sha, mode)}`` of a
    tree, names as bytes (they need not be UTF-8)."""
    root = os.fsencode(root)
    out = {}
    for d, dirs, files in os.walk(root):
        for n in dirs + files:
            p = os.path.join(d, n)
            rel = os.path.relpath(p, root)
            st = os.lstat(p)
            import stat as S
            if S.S_ISLNK(st.st_mode):
                out[rel] = ("l", os.readlink(p))
            elif S.S_ISDIR(st.st_mode):
                out[rel] = ("d",)
            else:
                out[rel] = ("f", st.st_size, sha(p), S.S_IMODE(st.st_mode))
    return out


class RemoteBase(unittest.TestCase):
    """See the module text."""

    def setUp(self):
        self.env = support.TempEnv()                 # the machine the client runs on
        self.renv = support.TempEnv()                # the other one
        self.addCleanup(self.env.close)
        self.addCleanup(self.renv.close)
        self.addCleanup(self._stop_everything)
        root, rroot = self.env.root, self.renv.root
        self.home = os.path.join(root, "home")
        self.rhome = os.path.join(rroot, "home")
        for d in (self.home, self.rhome, os.path.join(root, "config"), os.path.join(rroot, "config"),
                  os.path.join(root, "data"), os.path.join(rroot, "data")):
            os.mkdir(d, 0o700)
        self.lroot = os.path.join(root, "tree")
        self.rtree = os.path.join(rroot, "tree")
        os.mkdir(self.lroot)
        os.mkdir(self.rtree)
        self.rroot = self.rtree
        self.standin = ssh_support.write_standin(root)
        self.log = os.path.join(root, "standin.log")
        remote_env = {"XDG_RUNTIME_DIR": self.renv.runtime, "XDG_STATE_HOME": self.renv.state,
                      "XDG_CONFIG_HOME": os.path.join(rroot, "config"),
                      "XDG_DATA_HOME": os.path.join(rroot, "data"), "HOME": self.rhome,
                      "SHELL": "/bin/sh", "PS1": "$ ", "ENV": ""}
        self.cenv = support.child_env(self.env, SHELL="/bin/sh", HOME=self.home,
                                      XDG_CONFIG_HOME=os.path.join(root, "config"),
                                      XDG_DATA_HOME=os.path.join(root, "data"),
                                      PS1="$ ", ENV="", CONUI_NO_BELL="1", LANG="C.UTF-8",
                                      CONMUX_SSH=self.standin, STANDIN_LOG=self.log,
                                      STANDIN_ENV=json.dumps(remote_env))
        for k in ("CONUI_CONFIG", "TMUX", "BASH_ENV", "CONMUX_REMOTE"):
            self.cenv.pop(k, None)
        self.servers = []

    def _stop_everything(self):
        for env in (self.env, self.renv):
            for needle in (b"conmux.jobhost", b"conmux.server"):
                for pid in support.pids_with_env("XDG_RUNTIME_DIR", env.runtime, needle):
                    try:
                        os.kill(pid, signal.SIGKILL)
                    except OSError:
                        pass
            support.kill_conmux(env.runtime)

    # ---- servers and clients -------------------------------------------------------------
    def start_remote(self):
        """The remote server (the stand-in's ``proxy -L rem`` finds it)."""
        srv = support.ServerProc(self.renv, REM, extra_env={"SHELL": "/bin/sh", "HOME": self.rhome,
                                                           "PS1": "$ ", "ENV": ""})
        self.addCleanup(srv.stop)
        self.rsrv = srv
        return srv

    def driver(self, args, cwd=None, size=SIZE):
        d = FmDriver(self.env, args, size, self.cenv, cwd or self.lroot)
        self.addCleanup(d.close)
        return d

    def rctl(self):
        """A control connection to the remote server (to look at it directly)."""
        c = support.RawClient(self.renv.socket(REM))
        self.addCleanup(c.close)
        c.hello(mode="control")
        return c

    def lctl(self):
        c = support.RawClient(self.env.socket(LOC))
        self.addCleanup(c.close)
        c.hello(mode="control")
        return c

    def standin_runs(self):
        try:
            with open(self.log) as f:
                return [json.loads(line) for line in f.read().splitlines()]
        except OSError:
            return []

    def fm_pane(self, a):
        end = time.monotonic() + TIMEOUT
        while True:
            panes = a.fm()["panes"]
            if panes:
                return int(list(panes)[0])
            if time.monotonic() > end:
                self.fail("no file-manager pane")
            a.call("wait_frame", timeout=0.5)

    def open_fm(self, a, session="s"):
        """A file-manager pane in the new session; returns its pane id."""
        a.ok("wait_panes", count=1)
        a.keys("CTRL_B", "f")
        fm = self.fm_pane(a)
        a.wait_fm(fm, sides__0__path=self.lroot, inflight=0)
        return fm

    def new_client(self, session="s"):
        a = self.driver(["new", "-L", LOC, "-s", session])
        fm = self.open_fm(a, session)
        return a, fm

    def right_to_remote(self, a, fm, path=None, host=HOST):
        """The right panel switched to the remote host (Alt+F10, the host form),
        then to ``path`` there (Ctrl+G)."""
        a.keys("TAB")
        a.wait_fm(fm, active=1)
        a.keys("ALT_F10")
        a.ok("wait_jobs", expect={"overlay": True})
        a.type(host)
        a.keys("TAB", *(["BACKSPACE"] * 7))
        a.type(REM + "\r")
        a.wait_fm(fm, sides__1__rhost=host, sides__1__rup=True, inflight=0)
        if path is not None:
            self.goto(a, path)
        a.wait_fm(fm, sides__1__shown=path or self.rhome)
        a.keys("TAB")
        a.wait_fm(fm, active=0)

    def goto(self, a, path):
        """Ctrl+G in the active panel: the box holds the current folder; clear it and type."""
        a.keys("CTRL_G")
        a.ok("wait_jobs", expect={"overlay": True})
        a.keys(*(["BACKSPACE"] * 300))
        a.type(path + "\r")
