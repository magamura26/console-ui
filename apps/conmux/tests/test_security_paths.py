"""X4.2 security checklist: the runtime subdirectory, the state dir and the
private files in it (log, spill files; X6's recordings use the same
``paths.open_private``)."""
import errno
import os
import socket
import stat
import sys
import tempfile
import unittest
from unittest import mock

from tests import support

LINUX = sys.platform.startswith("linux")


class TempDirs(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="conmux-sec-", dir="/tmp" if LINUX else None)
        self.addCleanup(__import__("shutil").rmtree, self.root, True)
        self.saved = {k: os.environ.get(k) for k in ("XDG_RUNTIME_DIR", "XDG_STATE_HOME")}
        self.addCleanup(self._restore)

    def _restore(self):
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def mode(self, path):
        return stat.S_IMODE(os.lstat(path).st_mode)


@unittest.skipUnless(LINUX, "Linux only")
class RuntimeDir(TempDirs):
    def test_runtime_subdir_checks(self):
        from conmux import paths
        # XDG_RUNTIME_DIR itself may be 0777 (it is on WSL): the subdir is 0700
        base = os.path.join(self.root, "run")
        os.mkdir(base)
        os.chmod(base, 0o777)
        os.environ["XDG_RUNTIME_DIR"] = base
        old = os.umask(0)
        try:
            d = paths.runtime_dir()
        finally:
            os.umask(old)
        st = os.lstat(d)
        self.assertEqual((d, self.mode(d), st.st_uid), (os.path.join(base, "conmux"), 0o700,
                                                        os.getuid()))
        self.assertTrue(stat.S_ISDIR(st.st_mode))
        self.assertEqual(self.mode(base), 0o777)            # left as it is
        # a loose mode of our own directory is fixed
        os.chmod(d, 0o755)
        paths.runtime_dir()
        self.assertEqual(self.mode(d), 0o700)
        # not owned by the caller: refused
        with mock.patch("os.getuid", return_value=os.getuid() + 1):
            with self.assertRaisesRegex(paths.PathError, "not owned by you"):
                paths.runtime_dir()
        # a symbolic link (checked with lstat, even to a good directory): refused
        os.rmdir(d)
        good = os.path.join(self.root, "elsewhere")
        os.mkdir(good, 0o700)
        os.symlink(good, d)
        with self.assertRaisesRegex(paths.PathError, "symbolic link"):
            paths.runtime_dir()
        with self.assertRaisesRegex(paths.PathError, "symbolic link"):
            paths.socket_path("x")
        os.unlink(d)
        open(d, "w").close()
        with self.assertRaisesRegex(paths.PathError, "not a directory"):
            paths.runtime_dir()
        os.unlink(d)
        # under /mnt/<drive> (WSL drvfs): refused before anything is created,
        # also when the base is a link that resolves there
        for drv in ("/mnt/c/Users/someone/run", "/mnt/D/x"):
            os.environ["XDG_RUNTIME_DIR"] = drv
            with self.assertRaisesRegex(paths.PathError, "drvfs"):
                paths.runtime_dir()
        if os.path.isdir("/mnt/c"):
            link = os.path.join(self.root, "to-c")
            os.symlink("/mnt/c", link)
            os.environ["XDG_RUNTIME_DIR"] = os.path.join(link, "sub")
            with self.assertRaisesRegex(paths.PathError, "drvfs"):
                paths.runtime_dir()
            self.assertFalse(os.path.exists("/mnt/c/sub/conmux"))
        # /mnt/wslg is not a drive
        self.assertFalse(paths._is_drvfs("/mnt/wslg/runtime-dir/conmux"))

    def test_socket_and_lock_only_in_the_runtime_dir(self):
        """Points to the server's own test: the runtime dir holds the socket
        (0600) and the lock, nothing else."""
        from tests.test_server_daemon import TestForeground
        self.assertTrue(hasattr(TestForeground, "test_runtime_dir_holds_socket_and_lock_only"))


@unittest.skipUnless(LINUX, "Linux only")
class PrivateFiles(TempDirs):
    def test_state_dir_log_and_spill_files_private(self):
        from conmux import paths, server, spill
        os.environ["XDG_STATE_HOME"] = os.path.join(self.root, "state")
        os.environ["XDG_RUNTIME_DIR"] = os.path.join(self.root, "run")
        old = os.umask(0)
        self.addCleanup(os.umask, old)
        sd = paths.state_dir()
        self.assertEqual(self.mode(sd), 0o700)
        os.chmod(sd, 0o755)
        paths.state_dir()
        self.assertEqual(self.mode(sd), 0o700)

        # open_private: 0600 whatever the umask, O_EXCL, O_NOFOLLOW
        f = os.path.join(sd, "a.bin")
        fd = paths.open_private(f, os.O_WRONLY)
        os.close(fd)
        self.assertEqual(self.mode(f), 0o600)
        with self.assertRaises(FileExistsError):
            paths.open_private(f, os.O_WRONLY)
        os.chmod(f, 0o644)
        os.close(paths.open_private(f, os.O_WRONLY | os.O_APPEND, exist_ok=True))
        self.assertEqual(self.mode(f), 0o600)
        target = os.path.join(self.root, "target")
        with open(target, "w") as t:
            t.write("keep")
        os.chmod(target, 0o644)
        link = os.path.join(sd, "link.bin")
        os.symlink(target, link)
        with self.assertRaises(FileExistsError):              # never followed
            paths.open_private(link, os.O_WRONLY)
        with self.assertRaises(OSError) as cm:
            paths.open_private(link, os.O_WRONLY, exist_ok=True)
        self.assertEqual(cm.exception.errno, errno.ELOOP)
        dangling = os.path.join(sd, "dangling.bin")
        os.symlink(os.path.join(self.root, "not-there"), dangling)
        with self.assertRaises(FileExistsError):
            paths.open_private(dangling, os.O_WRONLY)
        self.assertFalse(os.path.exists(os.path.join(self.root, "not-there")))
        fifo = os.path.join(sd, "fifo")
        os.mkfifo(fifo, 0o600)
        with self.assertRaisesRegex(paths.PathError, "not a regular file"):
            paths.open_private(fifo, os.O_RDWR | os.O_NONBLOCK, exist_ok=True)

        # the server log: created 0600; a planted link is refused
        fd = server._open_log("one")
        os.close(fd)
        self.assertEqual(self.mode(os.path.join(sd, "one.log")), 0o600)
        os.symlink(target, os.path.join(sd, "two.log"))
        with self.assertRaises(server.StartError):
            server._open_log("two")

        # spill files: 0600, a planted name is skipped, never followed
        store = spill.SpillStore(sd, "srv", 7)
        planted = os.path.join(sd, "%s-0.spill" % store.stem)
        os.symlink(target, planted)
        store.add(0, 3, b"x" * 100)
        self.addCleanup(store.close)
        seg = store.segments[0]
        self.assertNotEqual(seg.path, planted)
        self.assertEqual(self.mode(seg.path), 0o600)
        self.assertTrue(stat.S_ISREG(os.lstat(seg.path).st_mode))
        with open(target) as t:
            self.assertEqual(t.read(), "keep")
        self.assertEqual(self.mode(target), 0o644)

    def test_the_daemon_log_is_private(self):
        """Points to the daemon test that checks ``<state>/<name>.log`` is
        0600 after a real start."""
        from tests.test_server_daemon import TestStart
        self.assertTrue(hasattr(TestStart, "test_twenty_starters_one_server"))


@unittest.skipUnless(LINUX, "Linux only")
class SocketFile(unittest.TestCase):
    def test_socket_file_mode(self):
        env = support.TempEnv()
        self.addCleanup(env.close)
        srv = support.ServerProc(env, "s")
        self.addCleanup(srv.stop)
        st = os.lstat(srv.socket)
        self.assertTrue(stat.S_ISSOCK(st.st_mode))
        self.assertEqual((stat.S_IMODE(st.st_mode), st.st_uid), (0o600, os.getuid()))
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(s.close)
        s.connect(srv.socket)


if __name__ == "__main__":
    unittest.main()
