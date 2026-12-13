import os
import shutil
import stat
import tempfile
import unittest
from unittest import mock

from conmux import paths

POSIX = hasattr(os, "getuid")


@unittest.skipUnless(POSIX, "POSIX only")
class TestPaths(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="conmux-test-", dir="/tmp")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.rt = os.path.join(self.tmp, "run")
        self.st = os.path.join(self.tmp, "state")
        os.mkdir(self.rt, 0o777)
        os.chmod(self.rt, 0o777)  # like WSL's /mnt/wslg/runtime-dir
        env = {"XDG_RUNTIME_DIR": self.rt, "XDG_STATE_HOME": self.st}
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)

    def mode(self, path):
        return stat.S_IMODE(os.lstat(path).st_mode)

    def test_runtime_dir_created_0700(self):
        d = paths.runtime_dir()
        self.assertEqual(d, os.path.join(self.rt, "conmux"))
        self.assertEqual(self.mode(d), 0o700)
        self.assertEqual(os.listdir(d), [])

    def test_state_dir_created_0700_with_parents(self):
        d = paths.state_dir()
        self.assertEqual(d, os.path.join(self.st, "conmux"))
        self.assertEqual(self.mode(d), 0o700)

    def test_fallbacks(self):
        with mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": "", "XDG_STATE_HOME": "relative"}):
            self.assertEqual(paths.runtime_dir_path(), "/tmp/conmux-%d" % os.getuid())
            self.assertEqual(paths.state_dir_path(),
                             os.path.join(os.path.expanduser("~"), ".local", "state", "conmux"))

    def test_loose_mode_is_fixed(self):
        d = os.path.join(self.rt, "conmux")
        os.mkdir(d)
        os.chmod(d, 0o755)
        self.assertEqual(paths.runtime_dir(), d)
        self.assertEqual(self.mode(d), 0o700)

    def test_symlink_refused(self):
        target = os.path.join(self.tmp, "elsewhere")
        os.mkdir(target, 0o700)
        os.symlink(target, os.path.join(self.rt, "conmux"))
        with self.assertRaises(paths.PathError):
            paths.runtime_dir()
        os.makedirs(self.st)
        os.symlink(target, os.path.join(self.st, "conmux"))
        with self.assertRaises(paths.PathError):
            paths.state_dir()

    def test_not_a_directory_refused(self):
        open(os.path.join(self.rt, "conmux"), "w").close()
        with self.assertRaises(paths.PathError):
            paths.runtime_dir()

    def test_foreign_owner_refused(self):
        d = os.path.join(self.rt, "conmux")
        os.mkdir(d, 0o700)
        real = os.lstat(d)

        class Fake:
            st_mode = real.st_mode
            st_uid = os.getuid() + 1

        with mock.patch("conmux.paths.os.lstat", return_value=Fake):
            with self.assertRaises(paths.PathError):
                paths.runtime_dir()

    def test_drvfs_refused_and_nothing_created(self):
        for base in ("/mnt/c/Users/x/run", "/mnt/d"):
            with mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": base}):
                with self.assertRaises(paths.PathError):
                    paths.runtime_dir()
        self.assertFalse(os.path.exists("/mnt/c/Users/x/run/conmux"))

    def test_wslg_accepted_by_the_drive_rule(self):
        self.assertFalse(paths._is_drvfs("/mnt/wslg/runtime-dir/conmux"))
        self.assertTrue(paths._is_drvfs("/mnt/c/x"))
        self.assertTrue(paths._is_drvfs("/mnt/c"))
        self.assertFalse(paths._is_drvfs("/mnt/cc/x"))
        self.assertFalse(paths._is_drvfs("/home/mnt/c/x"))

    def test_socket_and_lock_paths(self):
        d = paths.runtime_dir()
        self.assertEqual(paths.socket_path(), os.path.join(d, "default.sock"))
        self.assertEqual(paths.lock_path("w.1"), os.path.join(d, "w.1.lock"))
        self.assertEqual(os.listdir(d), [])

    def test_socket_path_too_long(self):
        with mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": os.path.join(self.rt, "d" * 90)}):
            with self.assertRaises(paths.PathError):
                paths.socket_path("x")


class TestNames(unittest.TestCase):
    def test_valid(self):
        for n in ("default", "a", "A.b-c_9", "x" * 64):
            self.assertEqual(paths.valid_name(n), n)

    def test_invalid(self):
        for n in ("", "x" * 65, "a/b", "a b", "a\n", "é", "a:b", None):
            with self.subTest(name=n), self.assertRaises(paths.PathError):
                paths.valid_name(n)
