"""X7.4, the pure parts (every platform): OSC 133 marks, the questions over them, the snippets."""
import os
import shutil
import subprocess
import unittest

from conmux import notify, shellint

POSIX = os.name == "posix"


def _shell(name):
    """The full path of the shell ``name`` that a test may start, or None.

    On Windows a ``bash`` on PATH can be the starter of WSL (in ``System32``,
    ``SysWOW64`` or ``WindowsApps``); it would run in the user's real home
    there, so it is no shell for a test."""
    path = shutil.which(name)
    if not path:
        return None
    if os.name == "nt":
        low = os.path.normcase(os.path.abspath(path)).replace("/", "\\")
        for part in ("\\system32\\", "\\syswow64\\", "\\windowsapps\\"):
            if part in low:
                return None
    return path


def marks(*spec):
    return [(l, k, a) for l, k, a in spec]


class FakeVt(object):
    def __init__(self):
        self.marks = []


class Shell(unittest.TestCase):
    CYCLE = marks((0, "A", ""), (0, "B", ""), (1, "C", ""), (4, "D", "0"),
                  (4, "A", ""), (4, "B", ""), (5, "C", ""), (9, "D", "2"),
                  (9, "A", ""), (9, "B", ""))

    def test_prompt_jumps(self):
        m = self.CYCLE
        self.assertEqual(shellint.prompt_before(m, 9), 4)
        self.assertEqual(shellint.prompt_before(m, 4), 0)
        self.assertIsNone(shellint.prompt_before(m, 0))
        self.assertEqual(shellint.prompt_after(m, 0), 4)
        self.assertEqual(shellint.prompt_after(m, 4), 9)
        self.assertIsNone(shellint.prompt_after(m, 9))
        self.assertIsNone(shellint.prompt_before([], 5))

    def test_the_command_under_a_line(self):
        m = self.CYCLE
        r = shellint.command_range(m, 2, 11)           # inside the first command's output
        self.assertEqual((r["prompt"], r["c_line"], r["status"], r["running"]), (0, 1, 0, False))
        self.assertEqual(m[r["d"]], (4, "D", "0"))     # its D mark, by index
        r = shellint.command_range(m, 4, 11)           # its prompt line is the second's
        self.assertEqual((r["prompt"], r["c_line"], r["status"]), (4, 5, 2))
        self.assertEqual(m[r["d"]], (9, "D", "2"))
        r = shellint.command_range(m, 9, 11)           # the last prompt waits: the command before it
        self.assertEqual((r["prompt"], r["c_line"], r["status"]), (4, 5, 2))

    def test_running_command_has_no_d(self):
        m = marks((0, "A", ""), (0, "B", ""), (1, "C", ""))
        r = shellint.command_range(m, 1, 7)
        self.assertEqual((r["c_line"], r["running"], r["status"], r["d"]), (1, True, None, None))

    def test_empty_output_puts_c_d_and_the_next_prompt_on_one_line(self):
        # `true`, then a command printing three lines, then the waiting prompt
        m = marks((0, "A", ""), (0, "B", ""), (1, "C", ""), (1, "D", "0"), (1, "A", ""),
                  (1, "B", ""), (2, "C", ""), (5, "D", "7"), (5, "A", ""), (5, "B", ""))
        r = shellint.command_range(m, 5, 5)             # the prompt that waits: the command before
        self.assertEqual((r["prompt"], r["c_line"], r["status"], r["d"]), (1, 2, 7, 7))
        r = shellint.command_range(m, 1, 5)             # line 1 is where the second prompt began
        self.assertEqual((r["prompt"], r["status"]), (1, 7))
        r = shellint.command_range(m, 0, 5)
        self.assertEqual((r["prompt"], r["c_line"], r["status"], r["d"]), (0, 1, 0, 3))

    def test_one_line_output_and_no_marks(self):
        m = marks((0, "A", ""), (1, "C", ""), (1, "D", "0"), (1, "A", ""))
        r = shellint.command_range(m, 0, 3)
        self.assertEqual((r["c_line"], r["d"]), (1, 2))
        self.assertIsNone(shellint.command_range([], 0, 3))
        self.assertIsNone(shellint.command_range(marks((5, "A", "")), 2, 9))   # above every prompt

    def test_state_times_commands_from_marks(self):
        vt = FakeVt()
        sh = shellint.ShellState()
        self.assertEqual(sh.update(vt, 1.0), ())
        vt.marks.append((0, "A", ""))
        self.assertEqual(list(sh.update(vt, 2.0)), [])
        vt.marks.extend([(0, "B", ""), (1, "C", "")])
        self.assertEqual(sh.update(vt, 3.0), [("C", 3.0)])
        self.assertEqual(sh.running, 3.0)
        vt.marks.extend([(4, "D", "127"), (4, "A", "")])
        ev = sh.update(vt, 5.5)
        self.assertEqual(ev, [("D", 5.5, 127, 2.5)])
        self.assertEqual(sh.last, {"status": 127, "secs": 2.5})
        self.assertIsNone(sh.running)
        self.assertEqual(sh.finished, 1)
        # D without a C since the last prompt (an empty Enter) is not a command
        vt.marks.extend([(5, "D", "0"), (5, "A", "")])
        self.assertEqual(list(sh.update(vt, 9.0)), [])
        self.assertEqual(sh.finished, 1)
        self.assertEqual(sh.update(vt, 9.5), ())      # nothing new

    def test_state_survives_the_emulator_trimming_its_list(self):
        vt = FakeVt()
        sh = shellint.ShellState()
        vt.marks = [(i, "A", "") for i in range(4096)]
        sh.update(vt, 1.0)
        del vt.marks[:1024]                              # what the emulator does past 4096
        vt.marks.extend([(5000, "C", ""), (5002, "D", "0")])
        ev = sh.update(vt, 2.0)
        self.assertEqual([e[0] for e in ev], ["C", "D"])

    def test_status_parse(self):
        self.assertEqual(shellint.status_of((1, "D", "3;extra")), 3)
        self.assertIsNone(shellint.status_of((1, "D", "")))
        self.assertIsNone(shellint.status_of((1, "D", "x")))
        self.assertIsNone(shellint.status_of((1, "D")))

    def test_snippets_are_text_only(self):
        for sh in ("bash", "zsh"):
            t = shellint.snippet(sh)
            self.assertIn("133;A", t)
            self.assertIn("133;B", t)
            self.assertIn("133;C", t)
            self.assertIn("133;D", t)
            self.assertIn("]7;file://", t)
            self.assertIn("CONMUX", t)
            for bad in ("~/.bashrc'", ">>", "tee ", "sed -i"):
                self.assertNotIn(bad, t.replace("~/.bashrc, ", ""))
        with self.assertRaises(ValueError):
            shellint.snippet("fish")

    @unittest.skipUnless(_shell("bash"), "no bash, or only the starter of WSL")
    def test_bash_snippet_parses(self):
        r = subprocess.run([_shell("bash"), "-n"], input=shellint.snippet("bash").encode("utf-8"),
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(r.returncode, 0, r.stderr.decode("utf-8", "replace"))

    @unittest.skipUnless(_shell("zsh"), "no zsh")
    def test_zsh_snippet_parses(self):
        r = subprocess.run([_shell("zsh"), "-n"], input=shellint.snippet("zsh").encode("utf-8"),
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(r.returncode, 0, r.stderr.decode("utf-8", "replace"))

    def test_format_seconds(self):
        self.assertEqual(notify.fmt_secs(3.24), "3.2s")
        self.assertEqual(notify.fmt_secs(12.4), "12s")
        self.assertEqual(notify.fmt_secs(125), "2m05s")
        self.assertEqual(notify.fmt_secs(3780), "1h03m")
        self.assertEqual(notify.fmt_secs(None), "?")


if __name__ == "__main__":
    unittest.main()
