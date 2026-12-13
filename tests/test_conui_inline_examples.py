"""
I3: the examples of inline mode and prompt() run.

* ``examples/cli_prompt.py`` with piped input (prompt's line fallback): the
  commands run, validation refuses a bad one, the history file is written;
* ``examples/inline_progress.py`` on a real PTY (POSIX): the table is drawn
  under the shell's line, the jobs finish and the final frame stays with
  the closing message below it.
"""
import os
import select
import subprocess
import sys
import tempfile
import time
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

POSIX = os.name == "posix" and sys.platform != "win32"


class CliPrompt(unittest.TestCase):
    def test_piped_session(self):
        home = tempfile.mkdtemp()
        env = dict(os.environ, HOME=home, USERPROFILE=home, PYTHONIOENCODING="utf-8",
                   CONUI_CONFIG=os.path.join(home, "none", "config.json"))
        script = "indexes\nbogus\nset earliest=-7d\nsearch index=main error\nexport\n3\nquit\n"
        out = subprocess.run([sys.executable, os.path.join(REPO, "examples", "cli_prompt.py")],
                             input=script, capture_output=True, text=True, env=env,
                             timeout=60, encoding="utf-8").stdout
        self.assertIn("main  _internal", out)
        self.assertIn("unknown command 'bogus'", out)
        self.assertIn("earliest = -7d", out)
        self.assertIn("events  (index=main error, earliest=-7d)", out)
        self.assertIn('[{"host": ', out)
        self.assertTrue(out.rstrip().endswith("bye"))
        with open(os.path.join(home, ".conui_logq_history"), encoding="utf-8") as f:
            self.assertEqual(f.read().splitlines(),
                             ["indexes", "set earliest=-7d", "search index=main error",
                              "export", "quit"])


@unittest.skipUnless(POSIX, "PTYs are POSIX only")
class InlineProgress(unittest.TestCase):
    def test_runs_on_a_pty(self):
        from console_ui import ptyproc
        from console_ui.vt import Vt
        env = dict(os.environ, TERM="xterm-256color")
        env.pop("COLUMNS", None)
        env.pop("LINES", None)
        pid, fd = ptyproc.spawn([sys.executable, os.path.join(REPO, "examples",
                                                              "inline_progress.py"),
                                 "--jobs", "3"], 70, 20, env=env)
        v = Vt(70, 20, on_reply=lambda b: os.write(fd, b))
        end = time.monotonic() + 30
        try:
            while time.monotonic() < end:
                if not select.select([fd], [], [], 0.1)[0]:
                    if os.waitpid(pid, os.WNOHANG)[0]:
                        pid = None
                        break
                    continue
                try:
                    data = os.read(fd, 65536)
                except OSError:
                    break
                if not data:
                    break
                v.feed(data)
        finally:
            os.close(fd)
            if pid:
                os.waitpid(pid, 0)
        rows = [r.rstrip() for r in v.text()]
        self.assertEqual(rows[0], "$ log-export --all")
        self.assertIn("Exporting 3 indexes", rows[1])
        self.assertTrue(all("done" in rows[i] for i in (2, 3, 4)), rows)
        self.assertIn("All 3 exports finished.", rows[5])
        self.assertEqual(rows[6], "export finished")


if __name__ == "__main__":
    unittest.main()
