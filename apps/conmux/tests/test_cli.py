import contextlib
import io
import os
import sys
import unittest
from unittest import mock

from conmux import cli


def run(argv, platform="linux", env=None):
    err = io.StringIO()
    out = io.StringIO()
    environ = {k: v for k, v in os.environ.items() if k != "CONMUX"}
    environ.update(env or {})
    with mock.patch.object(sys, "platform", platform), \
            mock.patch.dict(os.environ, environ, clear=True), \
            contextlib.redirect_stderr(err), contextlib.redirect_stdout(out):
        status = cli.main(argv)
    return status, out.getvalue() + err.getvalue()


class TestParsing(unittest.TestCase):
    def parse(self, *argv):
        return cli.build_parser().parse_args(list(argv))

    def test_new(self):
        a = self.parse("new")
        self.assertEqual((a.command, a.session, a.force, a.server), ("new", None, False, "default"))
        a = self.parse("new", "-s", "work", "--force", "-L", "x")
        self.assertEqual((a.session, a.force, a.server), ("work", True, "x"))

    def test_attach(self):
        a = self.parse("attach")
        self.assertEqual((a.target, a.read_only, a.force), (None, False, False))
        a = self.parse("attach", "-t", "work", "-r", "--force")
        self.assertEqual((a.target, a.read_only, a.force), ("work", True, True))

    def test_ls_and_kill(self):
        self.assertEqual(self.parse("ls").command, "ls")
        self.assertEqual(self.parse("kill-server").command, "kill-server")
        a = self.parse("kill-session", "-t", "a.b-c_1")
        self.assertEqual((a.command, a.target), ("kill-session", "a.b-c_1"))

    def test_layout_and_restore_options(self):
        a = self.parse("new", "--layout", "dev", "-A", "-s", "w")
        self.assertEqual((a.layout, a.attach_or_restore, a.session), ("dev", True, "w"))
        a = self.parse("new")
        self.assertEqual((a.layout, a.attach_or_restore), (None, False))
        a = self.parse("restore", "a", "b", "-L", "x")
        self.assertEqual((a.names, a.list_only, a.server), (["a", "b"], False, "x"))
        self.assertEqual(self.parse("restore", "--list").list_only, True)
        self.assertEqual(self.parse("restore").names, [])
        a = self.parse("save-layout", "dev", "-t", "s", "--session", "--force")
        self.assertEqual((a.name, a.target, a.session_layout, a.force_save), ("dev", "s", True, True))
        self.assertEqual(self.parse("layouts", "dev").show, "dev")

    def test_replay(self):
        a = self.parse("replay", "x.cmrec")
        self.assertEqual((a.command, a.file), ("replay", "x.cmrec"))

    def test_errors_exit_2(self):
        for argv in ([], ["bogus"], ["replay"], ["new", "-s", "bad/name"], ["ls", "-L", ""]):
            with self.subTest(argv=argv), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as cm:
                    self.parse(*argv)
                self.assertEqual(cm.exception.code, 2)

    def test_help_lists_every_command(self):
        text = cli.build_parser().format_help()
        for name in cli.DISPATCH:
            self.assertIn(name, text)

    def test_dispatch_covers_every_subcommand(self):
        sub = [a for a in cli.build_parser()._actions if a.dest == "command"][0]
        self.assertEqual(set(sub.choices), set(cli.DISPATCH))


class TestGuards(unittest.TestCase):
    def test_other_platforms(self):
        for plat in ("win32", "darwin"):
            status, text = run(["ls"], platform=plat)
            self.assertEqual((status, text.strip()), (1, "conmux: Linux only"))

    def test_help_works_everywhere(self):
        for plat in ("win32", "linux"):
            with mock.patch.object(sys, "platform", plat), \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                with self.assertRaises(SystemExit) as cm:
                    cli.main(["--help"])
            self.assertEqual(cm.exception.code, 0)
            self.assertIn("usage: conmux", out.getvalue())

    def test_nested_refused(self):
        for argv in (["new"], ["attach"]):
            status, text = run(argv, env={"CONMUX": "/run/x/conmux/default.sock"})
            self.assertEqual(status, 1)
            self.assertIn("--force", text)

    def test_nested_force_passes_guard(self):
        from conmux import client
        for argv, fn in ((["new", "--force"], "new_session"), (["attach", "--force"], "attach")):
            with mock.patch.object(client, fn, return_value=0) as m:
                status, text = run(argv, env={"CONMUX": "/x"})
            self.assertEqual(status, 0, text)
            self.assertTrue(m.called)

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux only")
    def test_attach_without_a_server(self):
        import tempfile
        with tempfile.TemporaryDirectory(dir="/tmp") as d:
            status, text = run(["attach"], env={"XDG_RUNTIME_DIR": d, "XDG_STATE_HOME": d})
            self.assertEqual(os.listdir(os.path.join(d, "conmux")), [])
        self.assertEqual(status, 1)
        self.assertEqual(len(text.strip().splitlines()), 1)
        self.assertIn("conmux: no server running on", text)

    def test_nested_does_not_block_other_commands(self):
        status, text = run(["replay", "no-such-file.cmrec"], env={"CONMUX": "/x"})
        self.assertEqual(status, 1, text)
        self.assertIn("no such file", text)

    def test_no_command_is_a_stub_any_more(self):
        # new/attach (X3), ls/kill-* (X2) and replay (X6) are all implemented.
        src = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "conmux")
        for name in sorted(os.listdir(src)):
            if name.endswith(".py") and name != "stubs.py":
                with open(os.path.join(src, name), encoding="utf-8") as f:
                    self.assertNotIn("not_implemented(", f.read(), name)
