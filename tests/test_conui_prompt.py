"""
I2: ``console_ui.prompt`` (``prompt``, ``confirm``, ``choose``).

Keys are scripted (``Prompt.run(read_key=...)``); what is drawn is replayed
through ``console_ui.vt`` to check the screen, and the raw bytes are checked
to use only ``\\r``, ``ESC [ K`` and relative moves. Then: editing,
history (list and file, de-duplicated, capped), Ctrl+R, completion,
validation refusal, masking (the secret never reaches the output),
Ctrl+C / Ctrl+D, rebinding through ``keys`` and the config file, the pipe
fallback, the headless import, and a real PTY on POSIX.
"""
import contextlib
import io
import json
import os
import re
import select
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from console_ui import keyboard  # noqa: E402
from console_ui import prompt as pm  # noqa: E402
from console_ui.prompt import History, Prompt, choose, confirm  # noqa: E402
from console_ui.vt import Vt  # noqa: E402

POSIX = os.name == "posix" and sys.platform != "win32"
#: A config path that does not exist: no user overrides.
NO_CONFIG = os.path.join(tempfile.gettempdir(), "conui-no-such-dir", "config.json")
# Every escape the prompt may write: CUU / CUF with a count, EL.
_ALLOWED = re.compile(r"\x1b\[(\d+[AC]|K)")


def run(script, width=40, **kw):
    """(result or exception, output, Prompt)."""
    it = iter(script)
    out = io.StringIO()
    kw.setdefault("keys", {})
    p = Prompt(out=out, width=width, **kw)
    try:
        res = p.run(read_key=lambda: next(it), raw=contextlib.nullcontext())
    except (KeyboardInterrupt, EOFError) as e:
        res = e
    return res, out.getvalue(), p


def screen(output, cols=40, rows=8, pre=""):
    v = Vt(cols, rows)
    v.feed(pre + output)
    return [r.rstrip() for r in v.text()], v.cursor()


class Drawing(unittest.TestCase):
    def test_only_cr_el_and_relative_moves(self):
        _r, out, _p = run(list("hello") + ["LEFT", "HOME", "x", "TAB", "ENTER"],
                          message="> ", completer=["xa", "xb"])
        rest = _ALLOWED.sub("", out)
        self.assertNotIn("\x1b", rest)
        self.assertTrue(set(c for c in rest if ord(c) < 32) <= {"\r", "\n"})
        self.assertNotIn("\x1b[H", out)

    def test_screen_shows_one_line_and_cursor_below_at_the_end(self):
        res, out, _p = run(list("abc") + ["ENTER"], message="Name: ")
        self.assertEqual(res, "abc")
        rows, cur = screen(out, pre="$ tool\r\n")
        self.assertEqual(rows[:3], ["$ tool", "Name: abc", ""])
        self.assertEqual(cur[:2], (0, 2))

    def test_message_with_leading_lines(self):
        res, out, _p = run(["ENTER"], message="Choose an index\n> ", default="main")
        rows, _ = screen(out)
        self.assertEqual(rows[:2], ["Choose an index", "> main"])

    def test_long_line_scrolls_horizontally(self):
        text = "abcdefghijklmnopqrstuvwxyz0123456789"
        p = Prompt(width=20, message="> ", keys={})
        for k in text:
            p.feed(k)
        rows = p._rows()[0]
        self.assertTrue(all(pm._width(r) <= 19 for r in rows))
        self.assertTrue(rows[0].startswith("> "))
        self.assertTrue(rows[0].endswith("789"))
        # caret back to the start: the start is shown again
        for _ in range(len(text)):
            p.feed("LEFT")
        self.assertTrue(p._rows()[0][0].startswith("> abc"))

    def test_wide_characters_place_the_caret_by_cells(self):
        p = Prompt(width=40, message="> ", keys={})
        p.feed("日")
        p.feed("本")
        rows, crow, ccol = p._rows()
        self.assertEqual((rows[0], ccol), ("> 日本", 6))


class Editing(unittest.TestCase):
    def test_moves_and_deletes(self):
        res, _o, _p = run(list("hello world") + ["CTRL_LEFT", "CTRL_W", "END", "BACKSPACE",
                                                 "HOME", "DELETE", "ENTER"])
        # Ctrl+W at the start of "world" cuts "hello "
        self.assertEqual(res, "orl")

    def test_kill_and_yank(self):
        res, _o, _p = run(list("abcdef") + ["LEFT", "LEFT", "CTRL_K", "HOME", "CTRL_Y",
                                            "ENTER"])
        self.assertEqual(res, "efabcd")
        res, _o, _p = run(list("abc") + ["CTRL_U", "x", "CTRL_Y", "ENTER"])
        self.assertEqual(res, "xabc")

    def test_default_and_paste(self):
        res, _o, _p = run([("PASTE", "one\ntwo\tthree"), "ENTER"], default="> ")
        self.assertEqual(res, "> one two three")

    def test_ctrl_c_and_ctrl_d(self):
        res, out, _p = run(list("ab") + ["CTRL_C"])
        self.assertIsInstance(res, KeyboardInterrupt)
        self.assertTrue(out.endswith("\r\n"))
        res, _o, _p = run(["CTRL_D"])
        self.assertIsInstance(res, EOFError)
        res, _o, _p = run(list("ab") + ["HOME", "CTRL_D", "ENTER"])
        self.assertEqual(res, "b")
        res, _o, _p = run(["EOF"])
        self.assertIsInstance(res, EOFError)

    def test_ctrl_z_is_eof_on_windows_only(self):
        ids = dict((a[0], a[1]) for a in pm.PROMPT_ACTIONS)
        self.assertEqual("CTRL_Z" in ids["prompt.eof"], sys.platform == "win32")

    def test_multiline(self):
        res, out, _p = run(list("ab") + ["ENTER"] + list("cd") + ["ENTER", "ENTER"],
                           multiline=True, message="> ")
        self.assertEqual(res, "ab\ncd")
        rows, _ = screen(out)
        self.assertEqual(rows[:3], ["> ab", "  cd", ""])
        res, _o, _p = run(list("ab") + ["ENTER", "x", "UP", "y", "ALT_\r"], multiline=True)
        self.assertEqual(res, "ayb\nx")      # UP keeps the column


class HistoryTests(unittest.TestCase):
    def test_up_down_and_draft(self):
        h = ["one", "two"]
        res, _o, _p = run(list("dr") + ["UP", "UP", "UP", "DOWN", "DOWN", "DOWN", "ENTER"],
                          history=h)
        self.assertEqual(res, "dr")
        self.assertEqual(h, ["one", "two", "dr"])
        res, _o, _p = run(["UP", "UP", "ENTER"], history=h)
        self.assertEqual(res, "two")
        self.assertEqual(h, ["one", "dr", "two"])      # de-duplicated, moved to the end

    def test_cap(self):
        h = History(["e%d" % i for i in range(1005)])
        self.assertEqual(len(h), 1000)
        self.assertEqual(h[0], "e5")
        h.add("new")
        self.assertEqual((len(h), h[-1], h[0]), (1000, "new", "e6"))

    def test_file_round_trip(self):
        d = tempfile.mkdtemp()
        path = os.path.join(d, "sub", "hist")
        res, _o, _p = run(list("a\\b") + ["ENTER"], history=path)
        res, _o, _p = run(list("x") + ["ENTER"], history=path)
        res, _o, _p = run(list("a\\b") + ["ENTER"], history=path)
        with open(path, encoding="utf-8") as f:
            self.assertEqual(f.read(), "x\na\\\\b\n")
        h = History(path)
        h.add("two\nlines")
        self.assertEqual(History(path).items, ["x", "a\\b", "two\nlines"])

    def test_reverse_search(self):
        h = ["index=main error", "index=web", "stats count", "index=main warn"]
        res, out, _p = run(["CTRL_R", "m", "a", "i", "n", "CTRL_R", "ENTER"], history=list(h))
        self.assertEqual(res, "index=main error")
        self.assertIn("(search)'main': index=main warn", out)
        res, _o, _p = run(list("draft") + ["CTRL_R", "s", "t", "ESCAPE", "ENTER"],
                          history=list(h))
        self.assertEqual(res, "draft")
        res, _o, _p = run(["CTRL_R", "w", "e", "b", "END", "!", "ENTER"], history=list(h))
        self.assertEqual(res, "index=web!")
        res, _o, _p = run(["CTRL_R", "w", "x", "BACKSPACE", "ENTER"], history=list(h))
        self.assertEqual(res, "index=main warn")

    def test_mask_turns_history_off(self):
        h = ["secret-old"]
        res, out, p = run(["UP", "s", "ENTER"], history=h, mask="*")
        self.assertEqual(res, "s")
        self.assertEqual(h, ["secret-old"])
        self.assertNotIn("secret-old", out)


class Completion(unittest.TestCase):
    WORDS = ["search", "select", "set", "stats"]

    def test_common_prefix_then_list(self):
        p = Prompt(width=40, keys={}, completer=self.WORDS)
        for k in ("s", "e", "TAB"):
            p.feed(k)
        self.assertIsNone(p.candidates)
        res, out, p = run(["s", "e", "TAB", "TAB", "a", "TAB", "ENTER"],
                          completer=self.WORDS)
        self.assertIn("search  select  set", out)
        self.assertEqual(res, "search")
        rows, _ = screen(out)
        self.assertEqual(rows[:2], ["search", ""])     # the candidate row is gone

    def test_extends_to_the_common_prefix(self):
        res, _o, _p = run(["s", "t", "TAB", "ENTER"], completer=["stats", "statsx"])
        self.assertEqual(res, "stats")

    def test_callable_gets_text_and_caret(self):
        seen = []

        def comp(text, caret):
            seen.append((text, caret))
            return ["index=main"] if text.endswith("index=m") else []
        res, _o, _p = run(list("x index=m") + ["TAB", "ENTER"], completer=comp)
        self.assertEqual(res, "x index=main")
        self.assertEqual(seen, [("x index=m", 9)])

    def test_many_candidates_fit_one_row(self):
        words = ["w%02d" % i for i in range(40)]
        p = Prompt(width=30, keys={}, completer=words)
        for k in ("w", "TAB", "TAB"):
            p.feed(k)
        rows = p._rows()[0]
        self.assertEqual(len(rows), 2)
        self.assertLessEqual(pm._width(rows[1]), 29)
        self.assertRegex(rows[1], r"\+\d+$")


class Validation(unittest.TestCase):
    def test_enter_refused_with_a_message_under_the_line(self):
        def v(t):
            return None if t.isdigit() else "digits only"
        keys = list("4x") + ["ENTER"]
        res, out, p = run(keys + ["BACKSPACE", "ENTER"], validate=v, message="Port: ")
        self.assertEqual(res, "4")
        self.assertIn("digits only", out)
        # at the moment Enter was refused: still not done, message shown
        p2 = Prompt(validate=v, width=40, keys={}, message="Port: ")
        for k in keys:
            p2.feed(k)
        self.assertFalse(p2.done)
        rows, _ = screen(p2.render())
        self.assertEqual(rows[:2], ["Port: 4x", "digits only"])
        p2.feed("BACKSPACE")
        self.assertIsNone(p2.error)

    def test_false_gives_the_generic_message(self):
        p = Prompt(validate=lambda t: False, width=40, keys={})
        p.feed("ENTER")
        self.assertEqual(p.error, pm.INVALID)


class Mask(unittest.TestCase):
    SECRET = "hunter2-Zq9"

    def test_secret_never_in_the_output(self):
        for tail in (["ENTER"], ["CTRL_C"], ["LEFT", "LEFT", "BACKSPACE", "ENTER"]):
            res, out, _p = run(list(self.SECRET) + tail, mask="*", message="Token: ")
            for k in range(3, len(self.SECRET) + 1):
                for i in range(len(self.SECRET) - k + 1):
                    self.assertNotIn(self.SECRET[i:i + k], out)
            self.assertIn("*" * 5, out)
        res, out, _p = run(list(self.SECRET) + ["ENTER"], mask="*")
        self.assertEqual(res, self.SECRET)
        rows, _ = screen(out)
        self.assertEqual(rows[0], "*" * len(self.SECRET))

    def test_default_secret_masked_and_empty_mask(self):
        res, out, _p = run(["ENTER"], mask="", default=self.SECRET, message="pw: ")
        self.assertEqual(res, self.SECRET)
        self.assertNotIn("hunter", out)
        rows, _ = screen(out)
        self.assertEqual(rows[0], "pw:")

    def test_no_completion_when_masked(self):
        res, out, _p = run(["h", "TAB", "TAB", "ENTER"], mask="*", completer=["hunter2"])
        self.assertEqual(res, "h")
        self.assertNotIn("hunter", out)


class Keys(unittest.TestCase):
    def test_rebind_through_the_keys_dict(self):
        res, _o, _p = run(list("ab") + ["CTRL_J"], keys={"prompt.accept": "CTRL_J"})
        self.assertEqual(res, "ab")
        res, _o, _p = run(list("ab") + ["CTRL_B", "CTRL_B", "x", "ENTER"],
                          keys={"prompt.left": None, "prompt.accept": "ENTER"})
        self.assertEqual(res, "abx")

    def test_config_blocks(self):
        d = tempfile.mkdtemp()
        cfg = os.path.join(d, "config.json")
        with open(cfg, "w", encoding="utf-8") as f:
            json.dump({"apps": {"prompt": {"keys": {"prompt.accept": "CTRL_J"}},
                                "logq": {"keys": {"prompt.accept": "CTRL_O",
                                                     "app.quit": "CTRL_X"}}}}, f)
        with mock.patch.dict(os.environ, {"CONUI_CONFIG": cfg}):
            km = pm.prompt_keymap(None)
            self.assertEqual(km.keys_for("prompt.accept"), ("CTRL_J",))
            km = pm.prompt_keymap("logq")
            self.assertEqual(km.keys_for("prompt.accept"), ("CTRL_O",))
            self.assertNotIn("app.quit", km.overrides())
            res, _o, _p = run(list("q") + ["CTRL_O"], keys="logq")
            self.assertEqual(res, "q")

    def test_a_chord(self):
        res, _o, _p = run(list("ab") + ["CTRL_X", "CTRL_E"],
                          keys={"prompt.accept": "CTRL_X CTRL_E"})
        self.assertEqual(res, "ab")

    def test_keymap_argument(self):
        from console_ui.actions import ActionRegistry, Keymap
        km = Keymap(ActionRegistry())
        km.bind("prompt.accept", "F2")
        res, _o, _p = run(list("z") + ["F2"], keys=km)
        self.assertEqual(res, "z")


class Helpers(unittest.TestCase):
    def _go(self, fn, keys, *a, **kw):
        it = iter(keys)
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"CONUI_CONFIG": NO_CONFIG}):
            r = fn(*a, out=out, read_key=lambda: next(it), raw=contextlib.nullcontext(), **kw)
        return r, out.getvalue()

    def test_confirm(self):
        self.assertEqual(self._go(confirm, ["x", "Y"], "Go?")[0], True)
        self.assertEqual(self._go(confirm, ["ENTER"], "Go?", default=True)[0], True)
        r, out = self._go(confirm, ["n"], "Go?")
        self.assertEqual(r, False)
        rows, _ = screen(out)
        self.assertEqual(rows[:2], ["Go? [y/N] no", ""])
        with self.assertRaises(KeyboardInterrupt):
            self._go(confirm, ["CTRL_C"], "Go?")
        with self.assertRaises(EOFError):
            self._go(confirm, ["CTRL_D"], "Go?")

    def test_choose(self):
        r, out = self._go(choose, ["DOWN", "DOWN", "UP", "ENTER"], "Format:",
                          ["table", "json", ("CSV file", "csv")])
        self.assertEqual(r, "json")
        rows, cur = screen(out, pre="$ x\r\n")
        self.assertEqual(rows[:3], ["$ x", "Format: json", ""])
        self.assertEqual(cur[1], 2)
        r, _o = self._go(choose, ["3"], "F:", ["a", "b", ("CSV", "csv")])
        self.assertEqual(r, "csv")
        r, _o = self._go(choose, ["ENTER"], "F:", ["a", "b"], default=1)
        self.assertEqual(r, "b")


class Entry(unittest.TestCase):
    def test_prompt_uses_raw_mode_plain_and_read_key(self):
        made = []

        class FakeRaw:
            def __init__(self, **kw):
                made.append(kw)

            def __enter__(self):
                return self

            def __exit__(self, *a):
                pass
        it = iter(list("ok") + ["ENTER"])
        out = io.StringIO()
        with mock.patch.object(keyboard, "RawMode", FakeRaw), \
                mock.patch.object(keyboard, "read_key", lambda *a, **k: next(it)), \
                mock.patch.object(pm, "_is_tty", lambda: True), \
                mock.patch.dict(os.environ, {"CONUI_CONFIG": NO_CONFIG}):
            self.assertEqual(pm.prompt("? ", out=out), "ok")
        self.assertEqual(made, [{"plain": True}])

    def test_pipe_fallback(self):
        out = io.StringIO()
        with mock.patch.object(sys, "stdin", io.StringIO("abc\n12\n\n")):
            self.assertEqual(pm.prompt("n: ", validate=lambda t: None if t.isdigit()
                                       else "digits", out=out), "12")
            self.assertEqual(pm.prompt("d: ", default="dflt", out=out), "dflt")
            with self.assertRaises(EOFError):
                pm.prompt("x: ", out=out)
        self.assertEqual(out.getvalue(), "n: digits\nn: d: x: ")

    def test_pipe_fallback_confirm_and_choose(self):
        out = io.StringIO()
        with mock.patch.object(sys, "stdin", io.StringIO("maybe\nyes\n2\n")):
            self.assertTrue(confirm("ok?", out=out))
            self.assertEqual(choose("pick", ["a", "b"], out=out), "b")

    def test_headless_import(self):
        code = ("import sys, json; import console_ui.prompt; "
                "print(json.dumps(sorted(m for m in sys.modules if m.startswith('console_ui'))))")
        env = dict(os.environ, PYTHONPATH=REPO)
        got = json.loads(subprocess.run([sys.executable, "-c", code], env=env, cwd=REPO,
                                        capture_output=True, text=True, timeout=60).stdout)
        for m in ("console_ui.app", "console_ui.widgets", "console_ui.screen"):
            self.assertNotIn(m, got)


CHILD = r"""
import sys
sys.path.insert(0, %(repo)r)
from console_ui.prompt import prompt, confirm
h = %(hist)r
a = prompt("Index: ", history=h, completer=["main", "_internal", "summary"])
b = prompt("Token: ", mask="*")
c = confirm("Run?")
print("RESULT %%r %%r %%r" %% (a, b, c))
"""


@unittest.skipUnless(POSIX, "PTYs are POSIX only")
class RealPty(unittest.TestCase):
    def test_prompt_on_a_pty(self):
        from console_ui import ptyproc
        d = tempfile.mkdtemp()
        hist = os.path.join(d, "hist")
        with open(hist, "w") as f:
            f.write("index=old\n")
        code = CHILD % {"repo": REPO, "hist": hist}
        env = dict(os.environ, TERM="xterm-256color", CONUI_CONFIG=NO_CONFIG)
        pid, fd = ptyproc.spawn([sys.executable, "-c", code], 60, 12, env=env)
        v = Vt(60, 12, on_reply=lambda b: os.write(fd, b))
        buf = b""

        def pump(until, timeout=10):
            nonlocal buf
            end = time.monotonic() + timeout
            while until not in buf and time.monotonic() < end:
                if select.select([fd], [], [], 0.05)[0]:
                    try:
                        data = os.read(fd, 65536)
                    except OSError:
                        return
                    if not data:
                        return
                    buf += data
                    v.feed(data)
        try:
            pump(b"Index: ")
            for chunk in (b"s", b"\t", b" x", b"\x7f\x7f", b"\x1b[A", b"\r"):
                os.write(fd, chunk)
                time.sleep(0.05)
            pump(b"Token: ")
            os.write(fd, b"s3cr3t-pw\r")
            pump(b"Run?")
            os.write(fd, b"y")
            pump(b"RESULT")
            pump(b"\n", timeout=2)
        finally:
            os.close(fd)
            os.waitpid(pid, 0)
        rows = [r.rstrip() for r in v.text()]
        self.assertIn("RESULT 'index=old' 's3cr3t-pw' True", "\n".join(rows))
        self.assertEqual(rows[0], "Index: index=old")
        self.assertEqual(rows[1], "Token: " + "*" * 9)
        self.assertEqual(rows[2], "Run? [y/N] yes")
        self.assertNotIn(b"s3cr3t", buf.split(b"RESULT")[0])
        with open(hist) as f:
            self.assertEqual(f.read(), "index=old\n")


if __name__ == "__main__":
    unittest.main()
