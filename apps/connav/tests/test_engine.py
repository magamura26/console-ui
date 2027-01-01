"""The engine's Python side: loading it and what happens without it, the
command line, errors, locations, the byte source for the viewer, the pump,
and what the engine leaves behind (threads, handles, a process that ends
while it works)."""
import gc
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
import weakref

import connav_support as support
from connav_support import REPO, WINDOWS, Tree, core, idle, names, run, settle

from console_ui.bytesource import PENDING as NO_BYTES  # noqa: E402
from console_ui.widgets_files import FileList  # noqa: E402

from apps.connav import __version__, text  # noqa: E402
from apps.connav.core import engine, jobs  # noqa: E402

BIG = os.path.join(os.environ.get("SystemRoot", "C:\\Windows"), "System32") if WINDOWS \
    else "/usr/bin"


class Loader(unittest.TestCase):
    def test_the_engine_is_of_this_interface(self):
        self.assertEqual(core.ENGINE_ABI, engine.ENGINE_ABI)
        self.assertEqual(core.__version__, __version__)
        self.assertIs(engine.load(), core)
        self.assertIs(engine.get(), engine.get())

    def test_help_and_version(self):
        code, out, err = run("--help")
        self.assertEqual((code, err), (0, ""))
        for word in ("left", "right", "--desk", "--layout NAME", "--version"):
            self.assertIn(word, out)
        code, out, err = run("--version")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("connav %s" % __version__, out)

    def test_without_a_terminal_it_names_the_folders(self):
        code, out, err = run(".", "apps")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(len(out.splitlines()), 1)
        self.assertIn(os.path.join(REPO, "apps"), out)
        self.assertEqual(run("--desk", "--layout", "work")[0], 0)
        self.assertEqual(run("--no-such-switch")[0], 2)

    def test_without_the_engine_one_message_names_the_build_script(self):
        for args in (["--help"], [], ["--version"], ["."]):
            code, out, err = run(*args, CONNAV_ENGINE="none")
            self.assertEqual(code, 2, args)
            self.assertEqual(out, "")
            self.assertEqual(len(err.splitlines()), 1, err)
            self.assertIn(engine.build_script(), err)

    def test_an_engine_of_another_interface_is_refused(self):
        import importlib
        real, kept = importlib.import_module, engine._core
        fake = types.ModuleType("_core")
        fake.ENGINE_ABI = engine.ENGINE_ABI + 1

        def find(name, package=None):
            return fake if name == "._core" else real(name, package)
        engine._core = None
        importlib.import_module = find
        try:
            with self.assertRaises(engine.EngineMissing) as e:
                engine.load()
            self.assertIn(engine.build_script(), str(e.exception))
            self.assertIn(str(engine.ENGINE_ABI + 1), str(e.exception))

            def gone(name, package=None):
                if name == "._core":
                    raise ImportError("No module named '_core'")
                return real(name, package)
            importlib.import_module = gone
            with self.assertRaises(engine.EngineMissing) as e:
                engine.load()
            self.assertIn(engine.build_script(), str(e.exception))
        finally:
            importlib.import_module = real
            engine._core = kept
        self.assertIs(engine.load(), core)

    def test_an_engine_file_of_the_interface_before_gets_the_build_message(self):
        # the interface is 8 since the secret store is there, with its calls
        # and its error codes (7: a job has the number of all results, the
        # calls of the search, of multi-rename and of the temp panels are
        # there, and `away` is the links that may be passed, each with
        # its text; 6: a listing, `stat` and a reader stop at a
        # link that leads away from this machine unless they are told that
        # the user named the place, and `roots` asks the drives of this
        # machine only; 5: the calls that wait for an archive take a
        # timeout; 4: a row of the leftover search has four values; 3:
        # archives brought calls, a kind of job and a kind of question that
        # an older engine file does not have)
        self.assertEqual((engine.ENGINE_ABI, core.ENGINE_ABI), (18, 18))
        # a copy of the package whose engine file says 6, as one that was
        # built before does
        top = os.path.realpath(tempfile.mkdtemp(prefix="connav-test-"))
        self.addCleanup(shutil.rmtree, top, True)
        shutil.copytree(os.path.join(REPO, "apps", "connav"), os.path.join(top, "apps", "connav"),
                        ignore=shutil.ignore_patterns("_core*", "tests", "__pycache__"))
        with open(os.path.join(top, "apps", "connav", "_core.py"), "w") as f:
            f.write("ENGINE_ABI = 6\n__version__ = %r\n" % __version__)
        env = dict(os.environ, PYTHONPATH=REPO, PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1")
        for args in (["--help"], [], ["--version"], ["."]):
            p = subprocess.run([sys.executable, "-m", "apps.connav"] + args, cwd=top, env=env,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
            err = p.stderr.decode("utf-8", "replace")
            self.assertEqual((p.returncode, p.stdout), (2, b""), err)
            self.assertEqual(len(err.splitlines()), 1, err)
            self.assertEqual(err.strip(), text.t("engine.abi", found=6, wanted=18, script=engine.build_script()))
            self.assertIn("Build it again with " + engine.build_script(), err)

    def test_convu_comes_from_the_checkout(self):
        from apps.connav import _convu
        self.assertEqual(_convu.embed.__name__, "apps.convu.embed")
        self.assertTrue(hasattr(_convu.embed, "DocumentWorkspace"))

    def test_every_error_code_has_a_sentence(self):
        for code in ("not-found", "permission", "exists", "not-empty", "not-a-directory",
                     "is-a-directory", "busy", "no-space", "read-only", "cross-device", "loop",
                     "not-ready", "timed-out", "disconnected", "invalid-name", "invalid-mask",
                     "invalid-argument", "unsupported", "cancelled", "closed", "corrupt", "limit",
                     "internal", "io"):
            self.assertTrue(text.has("error." + code), code)
        self.assertEqual(text.error("not-found", "/x"), "Not found: /x")
        self.assertEqual(text.error("not-found"), "Not found")
        self.assertIn("new-code", text.error("new-code"))
        self.assertEqual(text.t("no.such.key"), "no.such.key")

    def test_a_text_that_does_not_take_its_values_reads_unformatted(self):
        kept = dict(text.TEXT)
        self.addCleanup(lambda: (text.TEXT.clear(), text.TEXT.update(kept)))
        # what a translation can get wrong: another name, a number, a stray
        # brace, a conversion that does not fit, an entry that is no text
        for wrong in ("{was}: {pfad}", "{0}: {1}", "{what}: {path", "}{", "{what:d}",
                      "{what.nope}", "{what[99]}", 5, None):
            text.TEXT["error.with_path"] = wrong
            self.assertEqual(text.t("error.with_path", what="a", path="b"), wrong)
            self.assertEqual(text.error("not-found", "/x"), wrong)
        text.TEXT["lines"] = ["{a} fits", "{b} does not", "plain"]
        self.assertEqual(text.t("lines", a=1), ["1 fits", "{b} does not", "plain"])
        self.assertEqual(text.t("no.such.key", a=1), "no.such.key")

    def test_a_bad_folder_is_named_without_the_engines_own_words(self):
        code, out, err = run("sftp:-oProxyCommand=x/y")
        self.assertEqual((code, out), (2, ""))
        self.assertEqual(err.splitlines(), ["connav: sftp:-oProxyCommand=x/y: Not a valid name"])

    def test_at_most_two_marks_on_a_character(self):
        """More of them grow over the rows above and below; each reads as its
        escape, so no two names look the same."""
        shown = text.shown
        for fits in ("e\u0301\u0302x\u0303", "\u0928\u093c\u093f", "1\ufe0f\u20e3", "caf\u00e9"):
            self.assertEqual(shown(fits), fits)
        self.assertEqual(shown("e" + "\u0301" * 40 + "x\u0302"),
                         "e\u0301\u0301" + "\\u0301" * 38 + "x\u0302")
        self.assertEqual(shown("\u0301x"), "\\u0301x")                  # on nothing
        self.assertEqual(shown("a\u0301\n\u0301", lines=True), "a\u0301\n\\u0301")
        self.assertEqual(shown("a\u0301\u0301\u200d\u0301"), "a\u0301\u0301\u200d\\u0301")
        self.assertEqual(shown("a" + "\U0001e944" * 3), "a" + "\U0001e944" * 2 + "\\U0001e944")
        name = "a" + "\u0489" * 9
        self.assertEqual(text.unshown(shown(name), name), name)

    def test_the_two_ways_to_show_a_text(self):
        """The engine's is for a hint: one row, no escapes."""
        core = engine.load()
        self.assertEqual(core.shown("a\x1be" + "\u0301" * 5), "a?e\u0301\u0301???")
        self.assertEqual(core.shown("x" * 50, 10), "x" * 9 + "\u2026")

    def test_what_is_printed_outside_the_screen_moves_no_cursor(self):
        shown = text.shown
        self.assertEqual(shown("a\x1b[2Jb"), "a\\x1b[2Jb")
        self.assertEqual(shown("a\rb\nc\x00"), "a\\x0db\\x0ac\\x00")
        self.assertEqual(shown("\x7f\x80\x9b\x9f\xa0"), "\\x7f\\x80\\x9b\\x9f\xa0")
        self.assertEqual(shown("x\u202ey\u2066z\u2069\u2028\u2029\u200f"),
                         "x\\u202ey\\u2066z\\u2069\\u2028\\u2029\\u200f")
        self.assertEqual(shown("\udc80\ud800"), "\\udc80\\ud800")       # bytes that are no text
        self.assertEqual(shown("a\u3164\u2800\u200b\ufeff\U000e0041\U0001d173"),
                         "a\\u3164\\u2800\\u200b\\ufeff\\U000e0041\\U0001d173")
        self.assertEqual(shown("\u2764\ufe0f \U0001f469\u200d\U0001f4bb a\u3000b"),
                         "\u2764\ufe0f \U0001f469\u200d\U0001f4bb a\u3000b")
        self.assertEqual(shown("caf\u00e9 \u65e5\u672c C:\\dir\\f"), "caf\u00e9 \u65e5\u672c C:\\dir\\f")
        self.assertEqual(shown("two\nlines\x1b", lines=True), "two\nlines\\x1b")
        shown = text.shown_command
        self.assertEqual(shown("a\u3000b\xa0\u2003\ufe0f\u200d\u3164\x1b"),
                         "a\\u3000b\\xa0\\u2003\\ufe0f\\u200d\\u3164\\x1b")
        self.assertEqual(shown("a   b    c" + " " * 1500 + "d"), "a   b [4 blanks]c [1500 blanks]d")
        self.assertEqual(shown(7), "7")
        every = "".join(chr(n) for n in range(0x3000) if n != 0x0a) + "\ud800\udfff"
        out = shown(every)
        self.assertFalse([c for c in out if ord(c) < 0x20 or 0x7f <= ord(c) <= 0x9f
                          or 0x202a <= ord(c) <= 0x202e or 0x2066 <= ord(c) <= 0x2069
                          or ord(c) in (0x2028, 0x2029) or 0xd800 <= ord(c) <= 0xdfff])
        # through the command: a folder name, an error line, an argument argparse refuses
        def said(*args):
            """Exit code and what was written, without the end of the last line."""
            code, out, err = run(*args)
            return code, out.replace("\r\n", "\n").rstrip("\n"), err.replace("\r\n", "\n").rstrip("\n")
        for mark in ("\x1b[2J", "\r", "\x9b", "\u202e"):
            spelled = shown(mark)
            code, out, err = said("in" + mark + "side")
            self.assertEqual((code, err), (0, ""), ascii(mark))
            self.assertNotIn("\n", out)
            self.assertNotIn(mark, out)
            self.assertIn("in" + spelled + "side", out)
            code, out, err = said("sftp:-o" + mark + "x/y")
            self.assertEqual((code, out), (2, ""))
            self.assertNotIn(mark, err)
            self.assertEqual(err, "connav: sftp:-o" + spelled + "x/y: Not a valid name")
            code, out, err = said("--no" + mark + "switch")
            self.assertEqual((code, out), (2, ""))
            self.assertNotIn(mark, err)
            self.assertIn("--no" + spelled + "switch", err)
        # the help keeps its lines and has no control sequence of its own
        code, out, err = run("--help", FORCE_COLOR="1")
        self.assertEqual((code, err), (0, ""))
        self.assertGreater(len(out.splitlines()), 5)
        self.assertNotIn("\x1b", out)
        self.assertNotIn("\\x1b", out)

    @unittest.skipIf(WINDOWS, "the file system encoding of Windows is always UTF-8")
    def test_names_when_the_file_system_encoding_is_not_utf8(self):
        script = (
            "import os, sys, time\n"
            "sys.path.insert(0, sys.argv[1])\n"
            "from apps.connav.core import engine\n"
            "core = engine.load()\n"
            "print(sys.getfilesystemencoding())\n"
            "d = sys.argv[2]\n"
            "raws = [b'caf\\xc3\\xa9.txt', b'bad\\xff.txt', b'plain.txt', b'z.\\xce\\xa3']\n"
            "for raw in raws:\n"
            "    open(os.path.join(os.fsencode(d), raw), 'wb').close()\n"
            "src = engine.ListingSource(core.loc_local(d), check_every=None)\n"
            "end = time.monotonic() + 30\n"
            "while src.loading or src.busy:\n"
            "    assert time.monotonic() < end\n"
            "    src.poll() or time.sleep(0.001)\n"
            "src.poll()\n"
            "got = [src.row(i)[0] for i in range(1, src.count())]\n"
            "assert sorted(got) == sorted(os.listdir(d)), (got, os.listdir(d))\n"
            "assert sorted(os.fsencode(n) for n in got) == sorted(raws), got\n"
            "for i, name in enumerate(got):\n"
            "    assert src.index_of(name) == i + 1, ascii(name)\n"
            "    st = engine.get().stat(core.loc_join(src.location, name))\n"
            "    assert st[0] == name, (ascii(st[0]), ascii(name))\n"
            "    assert core.loc_name(core.loc_join(src.location, name)) == name\n"
            "assert src.names_matching('*.txt') == [n for n in got if n.endswith('.txt')]\n"
            "assert src.location == d, (src.location, d)\n"
            "src.close()\n"
            "print('same')\n")
        env = dict(os.environ, LC_ALL="C", PYTHONCOERCECLOCALE="0", PYTHONUTF8="0")
        env.pop("LANG", None)
        folder = os.path.realpath(tempfile.mkdtemp(prefix="connav-test-"))
        self.addCleanup(shutil.rmtree, folder, True)
        p = subprocess.run([sys.executable, "-c", script, REPO, folder], env=env, timeout=120,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        out = p.stdout.decode("ascii", "replace").split()
        self.assertEqual(p.returncode, 0, p.stderr.decode("ascii", "replace"))
        if out[:1] == ["utf-8"]:
            self.skipTest("this Python has a UTF-8 file system encoding in the C locale too")
        self.assertEqual(out[1:], ["same"], p.stderr)


class Errors(Tree):
    def test_an_error_has_a_code_and_what_it_is_about(self):
        with self.assertRaises(core.EngineError) as e:
            self.engine.stat(self.loc("missing"))
        err = e.exception
        self.assertIsInstance(err, Exception)
        self.assertEqual(err.code, "not-found")
        self.assertEqual(err.path, self.path("missing"))
        self.assertEqual(err.errno, 2)
        self.assertIn("not-found", str(err))
        self.assertEqual(err.args[0], "not-found")
        with self.assertRaises(core.EngineError) as e:
            self.engine.listing(self.loc(), mask="[z-a]")
        self.assertEqual(e.exception.code, "invalid-mask")
        with self.assertRaises(core.EngineError) as e:
            core.loc_parse("relative/path")
        self.assertEqual(e.exception.code, "invalid-name")
        with self.assertRaises(core.EngineError) as e:
            self.engine.reader(self.loc())
        self.assertEqual(e.exception.code, "is-a-directory")

    @unittest.skipUnless(hasattr(os, "mkfifo"), "no named pipes")
    def test_a_pipe_is_no_file_to_read(self):
        os.mkfifo(self.path("pipe"))
        os.symlink("pipe", self.path("to-pipe"))
        found = []

        def ask():
            for where in (self.loc("pipe"), self.loc("to-pipe"), "/dev/null", "/dev/zero"):
                try:
                    self.engine.reader(where).close()
                    found.append("opened")
                except core.EngineError as e:
                    found.append(e.code)
        # on a thread: an open that waits for the other end would never end
        t = threading.Thread(target=ask, daemon=True)
        t.start()
        t.join(support.LIMIT)
        self.assertFalse(t.is_alive(), "the open waits for a writer")
        self.assertEqual(found, ["unsupported"] * 4)
        # in a list it is a row like any other
        src = self.source()
        self.assertEqual(names(src), ["..", "pipe", "to-pipe"])

    def test_locations(self):
        here = self.loc()
        self.assertEqual(here, self.dir)
        self.assertEqual(core.loc_scheme(here), "file")
        self.assertEqual(core.loc_name(here), os.path.basename(self.dir))
        self.assertEqual(core.loc_parent(here), os.path.dirname(self.dir))
        self.assertEqual(core.loc_join(here, "x"), self.path("x"))
        self.assertEqual(core.loc_resolve(here, "x"), self.path("x"))
        self.assertEqual(core.loc_resolve(here, ".."), os.path.dirname(self.dir))
        root = core.loc_root(here)
        self.assertTrue(core.loc_is_root(root))
        self.assertFalse(core.loc_is_root(here))
        self.assertIsNone(core.loc_parent(root))
        self.assertTrue(core.mask_match("*.txt;*.md|b*", "a.MD"))
        self.assertFalse(core.mask_match("*.txt;*.md|b*", "b.md"))
        self.assertFalse(core.mask_match("*.md", "a.MD", True))

    def test_a_colon_in_a_name(self):
        """A stream of a file on Windows; a character like any other elsewhere."""
        here = self.loc()
        for name in ("secret.txt:hidden", "secret.txt::$DATA", "dir::$INDEX_ALLOCATION"):
            if WINDOWS:
                with self.assertRaises(core.EngineError) as e:
                    core.loc_join(here, name)
                self.assertEqual(e.exception.code, "invalid-name", name)
                try:
                    # a text that is typed: "dir:" reads as a scheme, and
                    # what it names is then no place on a disk
                    self.assertNotEqual(core.loc_scheme(core.loc_resolve(here, name)), "file")
                except core.EngineError as e:
                    self.assertEqual(e.code, "invalid-name", name)
                with self.assertRaises(core.EngineError) as e:
                    core.loc_parse(self.path(name))
                self.assertEqual(e.exception.code, "invalid-name", name)
            else:
                self.assertEqual(core.loc_join(here, name), self.path(name))
                self.assertEqual(core.loc_parse(self.path(name)), self.path(name))

    def test_the_site_of_a_remote_location(self):
        for bad in ("sftp:-oProxyCommand=calc/x", "sftp:/x", "sftp:a b/x", "sftp:a;b/x",
                    "sftp:$(x)/y", "sftp:a\nb/x"):
            with self.assertRaises(core.EngineError) as e:
                core.loc_parse(bad)
            self.assertEqual(e.exception.code, "invalid-name", bad)
        for good in ("sftp:host/x", "sftp:user@host.example.org/x", "sftp:my_box-2/"):
            self.assertEqual(core.loc_parse(good), good)

    def test_parsing_a_location_twice_changes_nothing(self):
        texts = [self.dir, self.path("a", "..", "b"), "sftp:host/a/../b", "/", "/a//b/./c/"]
        if WINDOWS:
            texts += ["\\\\?\\UNC\\server\\share\\x", "\\\\server\\share", "C:/x/./y",
                      "\\\\?\\C:\\Windows", "\\\\?\\UNC\\?\\C:\\Windows",
                      "\\\\?\\UNC\\.\\pipe\\x", "\\\\.\\pipe\\x", "\\\\?\\UNC\\?\\UNC\\a\\b"]
        for given in texts:
            try:
                once = core.loc_parse(given)
            except core.EngineError as e:
                self.assertEqual(e.code, "invalid-name", given)
                continue
            self.assertEqual(core.loc_parse(once), once, given)

    def test_stat_and_roots(self):
        self.file("f", 5)
        st = self.engine.stat(self.loc("f"))
        self.assertEqual(st[:2], ("f", 5))
        # the attribute bits of Windows: a number where there are such
        # bits, None on every other system (not 0)
        if os.name == "nt":
            self.assertIsInstance(st[11], int)
            self.assertFalse(st[11] & 0x10, "a file is no folder")
            self.assertTrue(self.engine.stat(self.loc())[11] & 0x10, "FILE_ATTRIBUTE_DIRECTORY")
        else:
            self.assertIsNone(st[11])
            self.assertIsNone(self.engine.stat(self.loc())[11])
        self.assertEqual(st[2], os.stat(self.path("f")).st_mtime_ns / 1e9)
        roots = self.engine.roots()
        self.assertTrue(roots)
        for loc, label, kind, fstype, total, free in roots:
            self.assertIsInstance(loc, str)
            self.assertIn(kind, ("fixed", "removable", "network", "cdrom", "ram", "unknown"))
        self.assertIn(core.loc_root(self.loc()) if WINDOWS else "/", [r[0] for r in roots])

    def test_roots_asks_the_roots_it_is_told_to(self):
        e = self.engine
        places = [r[0] for r in e.roots(False)]
        # `also` names roots that are asked whatever they are; it changes
        # nothing of which roots there are, and a place that is no root is
        # not asked
        for also in (None, [], places[:1], [self.loc()], [self.loc("no such folder")]):
            self.assertEqual([r[0] for r in e.roots(False, also=also)], places, also)
        # a network root that nobody named has nothing that needs its server
        e.roots(True)
        end = time.monotonic() + support.LIMIT
        home = core.loc_root(self.loc()) if WINDOWS else "/"
        while [r for r in e.roots(False) if r[0] == home][0][4] is None:
            self.assertLess(time.monotonic(), end, "the system's own root has no size")
            time.sleep(0.005)
        for loc, label, kind, fstype, total, free in e.roots(False):
            if kind == "network":
                self.assertEqual((total, free), (None, None), loc)
                if WINDOWS:
                    self.assertEqual((label, fstype), ("", ""), loc)
        with self.assertRaises(core.EngineError) as c:
            e.roots(False, also=["relative"])
        self.assertEqual(c.exception.code, "invalid-name")


class Away(Tree):
    """The engine stops at a link that leads away from this machine unless
    it was given that link with its text in ``away``. (The rules are tested in
    the engine, with a folder that is marked as such a place. From here only
    the device form of Windows can be made.)"""

    def link(self, target, *parts):
        """A link to the folder ``target`` of the test: a junction on Windows."""
        if WINDOWS:
            import _winapi
            _winapi.CreateJunction(self.path(target), self.path(*parts))
        else:
            os.symlink(self.path(target), self.path(*parts))

    def device_link(self, *parts):
        """A link whose text is the device form of a pipe that nobody made;
        the text. Skips the test where this user may make no such link."""
        held = "\\\\.\\pipe\\connav-test-%s" % os.urandom(8).hex()
        try:
            os.symlink(held, self.path(*parts), target_is_directory=True)
        except OSError:
            self.skipTest("symbolic links are not permitted here")
        return held

    def listed(self, location, **kw):
        """The listing of ``location`` when it has ended: (names, error)."""
        listing = self.engine.listing(location, check_every=None, **kw)
        self.addCleanup(listing.close)
        settle(listing)
        return sorted(n for n in names(listing) if n != ".."), listing.error

    def test_a_link_that_stays_on_this_machine_is_gone_through(self):
        e = self.engine
        self.folder("target")
        self.file(os.path.join("target", "f"), 3)
        self.link("target", "link")
        for away in (None, (), False, [("some/link", "text")]):
            self.assertEqual(e.stat(self.loc("link", "f"), False, away=away)[:2], ("f", 3))
            self.assertEqual(e.stat(self.loc("link", "f"), follow=True, away=away)[:2], ("f", 3))
            reader = e.reader(self.loc("link", "f"), away=away)
            self.assertEqual(reader.read(0, 10), b"xxx")
            reader.close()
            self.assertEqual(self.listed(self.loc("link"), away=away), (["f"], None))
        # the text of the link, as the link holds it
        held = self.path("target")
        self.assertEqual(e.link_text(self.loc("link")), held)
        self.assertEqual(e.link_text(self.loc("link"), away=[(self.loc("link"), held)]), held)
        for where, code in ((self.loc("target"), "invalid-argument"), (self.loc("none"), "not-found")):
            with self.assertRaises(core.EngineError) as c:
                e.link_text(where)
            self.assertEqual((c.exception.code, c.exception.path), (code, where))

    def test_why_a_place_is_away(self):
        e = self.engine
        for here in (self.loc(), self.loc("none"), "tmp:3"):
            self.assertIsNone(e.away_reason(here))
        self.assertRaises(core.EngineError, e.away_reason, "no location")
        # with the links on the way
        self.folder("target")
        self.link("target", "link")
        for here in (self.loc(), self.loc("none", "x"), self.loc("link"), self.loc("link", "none"), "tmp:3"):
            self.assertIsNone(e.away_reason(here, links=True))
        if WINDOWS and Tree.link(self, "\\\\.\\connav-none\\x", "device", True):
            for there in (self.loc("device"), self.loc("device", "below"),
                          core.loc_archive(self.loc("device", "z.zip"), "zip")):
                self.assertIsNone(e.away_reason(there))
                self.assertEqual(e.away_reason(there, links=True), "unknown")
        self.assertRaises(TypeError, e.away_reason, self.loc(), True)
        self.assertIsNone(core.EngineError("io").reason)
        error = core.EngineError("network-link", 0, "p", None, None, "t", "server")
        self.assertEqual((error.link, error.reason), ("t", "server"))
        self.assertIn(error.reason, engine.AWAY_REASONS)

    def test_numbers_that_are_none(self):
        e = self.engine
        self.file("f", data=b"abc")
        reader = e.reader(self.loc("f"))
        self.addCleanup(reader.close)
        for bad in (-1, 1 << 70, 1.5, "1"):
            for call in (lambda: e.listing(self.loc(), sync_limit=bad), lambda: reader.read(bad, 1),
                         lambda: reader.read(0, bad)):
                with self.assertRaises(core.EngineError, msg=bad) as c:
                    call()
                self.assertEqual(c.exception.code, "invalid-argument", bad)

    def test_away_and_also_are_given_by_name(self):
        e = self.engine
        self.folder("d")
        where = self.loc("d")
        for call, args in ((e.stat, (where, True, True)), (e.listing, (where, True, None, 1.0, 4096, True)),
                           (e.reader, (where, True)), (e.link_text, (where, True)), (e.roots, (False, [where]))):
            with self.assertRaises(TypeError, msg=args):
                call(*args)

    def test_away_is_pairs_and_nothing_else(self):
        e = self.engine
        self.folder("d")
        where = self.loc("d")
        listing = e.listing(where, check_every=None)
        self.addCleanup(listing.close)
        asks = [lambda away: e.stat(where, away=away), lambda away: e.listing(where, away=away),
                lambda away: e.reader(where, away=away), lambda away: e.link_text(where, away=away),
                lambda away: core.rename_place(e, where, None, away=away),
                lambda away: core.archive_probe(e, where, away=away), lambda away: listing.set_away(away),
                lambda away: core.temp_confirm(e, 9, ["x"], away=away),
                lambda away: core.temp_add(e, 9, [where], confirmed=True, away=away),
                lambda away: e.submit("size", [where], None, {"away": away})]
        # (there is no "whatever is there")
        for bad in (True, 1, "ab", where, ["ab"], [where], [(where,)], [(where, None)], [(where, "a", "b")], [(1, "a")]):
            for at, ask in enumerate(asks):
                with self.assertRaises(core.EngineError, msg=(at, bad)) as c:
                    ask(bad)
                self.assertEqual(c.exception.code, "invalid-argument", (at, bad))
        for good in (None, [], (), [(where, "text")], ((where, "text"), [where, "other"])):
            self.assertEqual(e.stat(where, away=good)[0], "d")
        self.assertEqual(self.listed(where, away={(where, "text")}), ([], None))
        with self.assertRaises(core.EngineError):
            engine.ListingSource(where, engine=e, away=True)

    @unittest.skipUnless(WINDOWS, "the device form is one of Windows")
    def test_a_link_to_a_device_ends_the_way(self):
        e = self.engine
        self.folder("d")
        held = self.device_link("d", "link")
        link = self.loc("d", "link")

        def refused(call, *args, **kw):
            with self.assertRaises(core.EngineError) as c:
                call(*args, **kw)
            said = "\\\\?\\" + held[4:]           # as the engine reads it
            self.assertEqual((c.exception.code, c.exception.path, c.exception.link), ("network-link", link, said), args)
            self.assertEqual(c.exception.reason, "unknown")

        for where in (link, self.loc("d", "link", "below"), self.loc("d", "link", "below", "deeper")):
            refused(e.stat, where, True)
            refused(e.reader, where)
            names_, error = self.listed(where)
            self.assertEqual((names_, error[0], error[2], error[5]), ([], "network-link", link, e.link_text(link)))
            if where != link:
                refused(e.stat, where)
                refused(e.link_text, where)
        # the link itself is an entry, and its text can be read: the one
        # the system would follow, which is not always the one that is shown
        self.assertEqual(e.stat(link)[0], "link")
        self.assertEqual(e.link_text(link), held.replace("\\\\.\\", "\\\\?\\"))
        self.assertEqual(self.listed(self.loc("d"))[0], ["link"])
        # with another text, or for another link, the pair is none
        below, text = self.loc("d", "link", "below"), e.link_text(link)
        for pair in ((link, text + "x"), (link, text.upper()), (self.loc("d"), text), (below, text)):
            refused(e.stat, below, away=[pair])
            refused(e.reader, below, away=[pair])
            self.assertEqual(self.listed(below, away=[pair])[1][0], "network-link")
        # the pair of the error: the system is asked, and finds no such pipe
        yes = [(link, text)]
        names_, error = self.listed(below, away=yes)
        self.assertEqual(names_, [])
        self.assertNotEqual(error[0], "network-link")
        for call, args in ((e.stat, (below, False)), (e.stat, (below, True)), (e.reader, (below,)), (e.link_text, (below,))):
            with self.assertRaises(core.EngineError) as c:
                call(*args, away=yes)
            self.assertNotEqual(c.exception.code, "network-link", args)


    @unittest.skipUnless(WINDOWS, "the device form is one of Windows")
    def test_a_source_and_a_job_say_which_link_it_is(self):
        self.folder("d")
        self.device_link("d", "link")
        link = self.loc("d", "link")
        pair = link, self.engine.link_text(link)
        src = engine.ListingSource(core.loc_join(link, "below"), engine=self.engine, check_every=None)
        self.addCleanup(src.close)
        settle(src)
        self.assertEqual((src.away, src.error_code, src.error_link), ((), "network-link", pair))
        self.assertEqual(src.error_reason, "unknown")
        src.set_away([pair])
        src.refresh()
        settle(src)
        self.assertEqual((src.away, src.error_link), ((pair,), None))
        self.assertNotEqual(src.error_code, "network-link")
        run = jobs.Jobs(self.engine)
        job = run.wait(run.submit("size", [core.loc_join(link, "below")], errors="skip"), support.LIMIT)
        self.assertEqual([(x.code, x.kind, x.link) for x in run.log(job.id)], [("network-link", "left-out", pair)])
        job = run.wait(run.submit("size", [core.loc_join(link, "below")], errors="skip", away=src.away), support.LIMIT)
        self.assertEqual([(x.kind, x.link) for x in run.log(job.id)], [("error", None)])
        # the destination: the job fails before it writes
        self.file("f", 1)
        job = run.wait(run.submit("copy", [self.loc("f")], core.loc_join(link, "below")), support.LIMIT)
        self.assertEqual((job.state, job.error.code, job.error.path, job.error.link), ("failed", "network-link") + pair)
        self.assertEqual(job.error.reason, "unknown")


class Bytes(Tree):
    def wait(self, src, off, n):
        """Read until the bytes are there."""
        got = threading.Event()

        def told(_src, what):
            got.set()
        src.subscribe(told)
        try:
            end = time.monotonic() + support.LIMIT
            while True:
                data = src.read(off, n)
                if data is not NO_BYTES:
                    return data
                self.assertIsNone(src.error, src.error)
                self.assertLess(time.monotonic(), end, "the bytes never came")
                got.wait(0.05)
                got.clear()
        finally:
            src.unsubscribe(told)

    def source(self, name, **kw):
        src = engine.EngineSource(self.loc(name), engine=self.engine, **kw)
        self.addCleanup(src.close)
        self.until(lambda: src.opened or src.error, "the file is never opened")
        return src

    def until(self, done, why):
        end = time.monotonic() + support.LIMIT
        while not done():
            self.assertLess(time.monotonic(), end, why)
            time.sleep(0.002)

    def test_blocks_come_from_a_thread(self):
        data = bytes(bytearray((i * 7 + i // 251) % 256 for i in range(300000)))
        self.file("f.bin", data=data)
        src = self.source("f.bin", block_size=4096)
        self.assertEqual(src.size, len(data))
        # asked for, not waited for (the thread may have been quick, though)
        self.assertIn(src.read(0, 10), (NO_BYTES, data[:10]))
        self.assertEqual(self.wait(src, 0, 10), data[:10])
        self.assertEqual(self.wait(src, 4090, 5000), data[4090:9090])
        self.assertEqual(self.wait(src, len(data) - 3, 100), data[-3:])
        self.assertEqual(src.read(len(data), 5), b"")
        self.assertEqual(src.read(0, 10), data[:10])    # cached now
        told = []
        src.subscribe(lambda s, what: told.append((what, threading.current_thread().name)))
        self.assertEqual(self.wait(src, 100000, 20), data[100000:100020])
        self.assertIn(("data", "connav-reader"), told)

    def test_reads_from_many_threads(self):
        data = os.urandom(200000)
        self.file("f.bin", data=data)
        src = self.source("f.bin", block_size=8192)
        bad = []

        def reader(k):
            try:
                for off in range(k * 1000, len(data), 17001):
                    if self.wait(src, off, 300) != data[off:off + 300]:
                        bad.append(off)
            except Exception as e:  # noqa: BLE001
                bad.append(e)
        threads = [threading.Thread(target=reader, args=(k,)) for k in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(support.LIMIT)
        self.assertEqual(bad, [])

    def test_a_shown_file_can_be_replaced_renamed_and_deleted(self):
        self.file("f.txt", data=b"first version")
        src = self.source("f.txt")
        self.assertEqual(self.wait(src, 0, 100), b"first version")
        with open(self.path("f.txt"), "ab") as f:       # it grows: it is the same file
            f.write(b", longer")
        sizes = threading.Event()
        src.subscribe(lambda s, what: sizes.set() if what == "size" else None)
        self.assertFalse(src.refresh())
        self.assertTrue(sizes.wait(support.LIMIT))
        self.assertEqual(src.size, 21)
        self.assertEqual(self.wait(src, 0, 100), b"first version, longer")
        support.patient(os.rename, self.path("f.txt"), self.path("g.txt"))
        support.patient(os.remove, self.path("g.txt"))
        src.drop_cache()
        errors = threading.Event()
        src.subscribe(lambda s, what: errors.set() if what == "error" else None)
        self.assertIs(src.read(0, 3), NO_BYTES)
        self.assertTrue(errors.wait(support.LIMIT))
        self.assertEqual(src.error[0], "fetch")
        self.assertIn("Not found", src.error[1])

    def test_no_page_of_two_files(self):
        """A file that another program replaced, or cut off: what was read of
        the old one stays, and nothing of the new one comes beside it."""
        def replaced():
            self.file("new", data=b"N" * 9000)
            support.patient(os.replace, self.path("new"), self.path("f.txt"))

        def shorter():
            with open(self.path("f.txt"), "r+b") as f:
                f.truncate(5000)

        for change in (replaced, shorter):
            with self.subTest(change.__name__):
                self.file("f.txt", data=b"O" * 9000)
                src = self.source("f.txt", block_size=4096)
                self.assertEqual(self.wait(src, 0, 10), b"O" * 10)
                change()
                for off in (4096, 8192):
                    self.assertIs(src.read(off, 10), NO_BYTES)
                    self.until(lambda: src.error, "nobody is told")
                self.assertEqual((src.error[0], src.error_code), ("fetch", "changed"))
                src.retry()
                src.refresh()
                self.until(lambda: src.error_code == "changed", "it is another file for good")
                self.assertEqual(src.read(0, 10), b"O" * 10)
                self.assertEqual(self.wait(self.source("f.txt"), 4500, 5),
                                 (b"N" if change is replaced else b"O") * 5)

    def test_a_file_replaced_while_it_is_opened(self):
        """What is read is one file, the one that was opened; when that
        happens after the open, the read says it."""
        self.file("f.txt", data=b"old")
        self.file("new", data=b"new, and longer")
        test = self

        class Between(object):
            stat = staticmethod(self.engine.stat)

            def reader(self, location):
                support.patient(os.replace, test.path("new"), test.path("f.txt"))
                return test.engine.reader(location)

        src = engine.EngineSource(self.loc("f.txt"), engine=Between())
        self.addCleanup(src.close)
        self.until(lambda: src.opened, "it is never opened")
        self.assertEqual((self.wait(src, 0, 100), src.error), (b"new, and longer", None))
        self.file("newer", data=b"newer, and as long")
        support.patient(os.replace, self.path("newer"), self.path("f.txt"))
        src.refresh()
        self.until(lambda: src.error_code == "changed", "the page would be of two files")

    def test_a_file_written_where_it_is(self):
        """As long as before, with its time put back or not; a longer one is a
        log that grew, and that is said."""
        at = self.path("f.txt")
        self.file("f.txt", data=b"first page")
        for data, later, changed in ((b"first page, and more", 10 ** 9, False),
                                     (b"other page, and less", 10 ** 9, True),
                                     (b"third page, no longer", 0, False),
                                     (b"FOURTH PAGE, no longe", 0, True)):
            with self.subTest(data):
                src = engine.EngineSource(self.loc("f.txt"), engine=self.engine)
                self.addCleanup(src.close)
                self.until(lambda: src.opened, "it is never opened")
                self.assertFalse(src.grown)
                before = os.stat(at)
                with open(at, "r+b") as f:
                    f.write(data)
                os.utime(at, ns=(before.st_atime_ns, before.st_mtime_ns + later))
                self.assertEqual(os.stat(at).st_ino, before.st_ino)
                src.refresh()
                if changed:
                    self.until(lambda: src.error_code == "changed", "nobody saw the write")
                    self.assertFalse(src.grown)
                else:
                    self.until(lambda: src.size == len(data), "it does not grow")
                    self.assertIsNone(src.error)
                    self.assertTrue(src.grown)

    def test_what_makes_a_longer_file_another(self):
        """Only its length and its times may be others; a block that was read
        says that the file grew, too."""
        was = (7, 8, 10, 1000, 500, 2000)
        log = (7, 8, 30, 1000, 500, 3000)
        cases = [(log, True), (was, False), ((7, 8, 30, 900, 500, 3000), True),
                 ((7, 9) + log[2:], None), ((6,) + log[1:], None),
                 (log[:4] + (501, 3000), None),             # made anew
                 (was[:5] + (2001,), None),                 # as long, another change time
                 (was[:3] + (1001,) + was[4:], None), ((7, 8, 9) + was[3:], None)]
        # a system that has no time of the making says the change time there
        cases += [((7, 8, 30, 1000, 3000, 3000), True)]
        for now, grown in cases:
            with self.subTest(now):
                before = was if now[4] != now[5] else was[:4] + (2000, 2000)
                reader = type("R", (), {"facts": lambda self: now})()
                box = [reader, before]
                if grown is None:
                    with self.assertRaises(engine.load().EngineError) as said:
                        engine._the_same("x", box)
                    self.assertEqual((said.exception.code, box[1]), ("changed", before))
                else:
                    self.assertEqual((engine._the_same("x", box), box[1]), (grown, now))

    def test_a_block_of_a_file_that_grew(self):
        self.file("f.txt", data=b"a" * 9000)
        src = self.source("f.txt", block_size=4096)
        self.assertEqual(self.wait(src, 0, 5), b"a" * 5)
        with open(self.path("f.txt"), "ab") as f:
            f.write(b"b")
        told = []
        src.subscribe(lambda s, what: told.append((what, s.grown)))
        self.assertEqual(self.wait(src, 5000, 5), b"a" * 5)
        self.until(lambda: ("size", True) in told, "nobody is told")

    def test_a_file_that_is_not_there(self):
        told = []
        src = engine.EngineSource(self.loc("missing"), engine=self.engine)      # raises nothing
        self.addCleanup(src.close)
        src.subscribe(lambda s, what: told.append(what))
        self.until(lambda: src.error, "the failed open never shows")
        self.assertEqual(src.error, ("io", "Not found: %s" % self.path("missing")))
        self.assertEqual(src.error_code, "not-found")
        self.assertFalse(src.opened)
        self.assertEqual(src.size, 0)
        self.assertIs(src.read(0, 10), NO_BYTES)
        self.assertEqual(src.read(0, 0), b"")
        # the detail is beside the sentence, never in it
        with self.assertRaises(core.EngineError) as e:
            self.engine.reader(self.loc("missing"))
        self.assertEqual(src.error_detail, e.exception.detail)
        # the file appears: asking again opens it
        self.file("missing", data=b"here now")
        src.retry()
        self.assertIsNone(src.error)
        self.assertIsNone(src.error_code)
        self.assertEqual(self.wait(src, 0, 100), b"here now")
        self.assertTrue(src.opened)
        self.assertEqual(src.size, 8)
        self.assertIn("size", told)
        self.assertIsNone(src.error)
        # a folder: the same way
        d = engine.EngineSource(self.loc(), engine=self.engine)
        self.addCleanup(d.close)
        self.until(lambda: d.error, "the failed open never shows")
        self.assertEqual((d.error[0], d.error_code), ("io", "is-a-directory"))

    def test_an_empty_file(self):
        self.file("empty")
        told = []
        src = engine.EngineSource(self.loc("empty"), engine=self.engine)
        self.addCleanup(src.close)
        src.subscribe(lambda s, what: told.append(what))
        self.until(lambda: src.opened, "the file is never opened")
        self.until(lambda: "data" in told or src.read(0, 5) == b"", "nobody is told")
        self.assertEqual((src.size, src.read(0, 5), src.error), (0, b"", None))

    def test_the_constructor_waits_for_nothing(self):
        """A share that went away answers an open after its timeout."""
        self.file("f.bin", data=b"0123456789" * 50)
        real = self.engine
        gate, asked = threading.Event(), threading.Event()
        self.addCleanup(gate.set)

        class Slow(object):
            stat = staticmethod(real.stat)

            def reader(self, location):
                asked.set()
                if not gate.wait(support.LIMIT * 4):
                    raise RuntimeError("the test never let the open go on")
                return real.reader(location)

        src = engine.EngineSource(self.loc("f.bin"), engine=Slow(), block_size=64)
        # we are here: the constructor did not wait for the open
        self.assertTrue(asked.wait(support.LIMIT), "nobody opens the file")
        self.assertFalse(gate.is_set())
        told = []
        src.subscribe(lambda s, what: told.append(what))
        self.assertFalse(src.opened)
        self.assertEqual(src.size, 0)
        self.assertIs(src.read(0, 10), NO_BYTES)
        self.assertIs(src.read(400, 10), NO_BYTES)
        self.assertFalse(src.refresh())
        self.assertIsNone(src.error)
        # one that is closed while its open waits: at once, and for good
        other = engine.EngineSource(self.loc("f.bin"), engine=Slow())
        began = time.monotonic()
        other.close()
        self.assertLess(time.monotonic() - began, support.LIMIT / 2)
        gate.set()
        self.assertEqual(self.wait(src, 0, 10), b"0123456789")
        self.assertTrue(src.opened)
        self.assertEqual(src.size, 500)
        self.assertEqual(told[:2], ["size", "data"])
        self.assertEqual(self.wait(src, 495, 10), b"56789")
        self.assertFalse(other.opened)
        self.assertIs(other.read(0, 10), NO_BYTES)
        src.close()
        self.until(lambda: not any(t.name == "connav-reader" for t in threading.enumerate()),
                   "a reader thread stays")

    @unittest.skipUnless(hasattr(os, "mkfifo"), "no named pipes")
    def test_a_pipe_shows_as_an_error_of_the_source(self):
        os.mkfifo(self.path("pipe"))
        src = engine.EngineSource(self.loc("pipe"), engine=self.engine)
        self.addCleanup(src.close)
        self.until(lambda: src.error, "the open waits for a writer")
        self.assertEqual(src.error, ("io", "Not possible here: %s" % self.path("pipe")))
        self.assertEqual(src.error_code, "unsupported")
        self.assertFalse(src.opened)

    def test_a_subscriber_that_raises_does_not_stop_the_source(self):
        data = bytes(bytearray(range(256))) * 8
        self.file("f.bin", data=data)
        src = self.source("f.bin", block_size=64)
        thread = src._thread
        for failure in (RuntimeError("subscriber bug"), KeyboardInterrupt(), SystemExit(3)):
            calls, others = [], []

            def bad(_src, what, failure=failure):
                calls.append(what)
                if len(calls) == 1:
                    raise failure

            def good(_src, what):
                others.append(what)
            src.subscribe(bad)
            src.subscribe(good)
            off = 64 * (5 + len(src.cached()))
            self.assertIs(src.read(off, 10), NO_BYTES)
            self.until(lambda: src.error, "the failure does not show")
            # the one after it was told, the bytes are kept, and the failure
            # is the source's error for that read
            self.assertEqual(others[0], "data")
            self.assertEqual(src.error, ("fetch", "The file engine failed"))
            self.assertEqual(src.error_code, "internal")
            self.assertIn(type(failure).__name__, src.error_detail)
            self.until(lambda: "error" in calls, "the subscriber is not told of the error")
            self.assertEqual(src.read(off, 10), data[off:off + 10])
            # the thread serves on: another block comes, then the error goes
            self.assertEqual(self.wait_through(src, off + 640, 10), data[off + 640:off + 650])
            src.retry()
            self.assertEqual((src.error, src.error_code, src.error_detail), (None, None, None))
            src.unsubscribe(bad)
            src.unsubscribe(good)
        self.assertIs(src._thread, thread)
        self.assertTrue(thread.is_alive())

        # one that raises every time: nothing more can be told, the thread
        # still serves
        def worse(_src, what):
            raise ValueError("always")
        src.subscribe(worse)
        self.assertIs(src.read(64 * 30, 10), NO_BYTES)
        self.until(lambda: src.error, "the failure does not show")
        self.until(lambda: src.read(64 * 30, 10) is not NO_BYTES, "the bytes never came")
        self.assertIs(src.read(64 * 31, 10), NO_BYTES)
        self.until(lambda: src.read(64 * 31, 10) is not NO_BYTES, "the thread stopped")
        self.assertTrue(thread.is_alive())
        src.unsubscribe(worse)

    def wait_through(self, src, off, n):
        """``wait`` for a source whose error is set."""
        end = time.monotonic() + support.LIMIT
        while True:
            data = src.read(off, n)
            if data is not NO_BYTES:
                return data
            self.assertLess(time.monotonic(), end, "the bytes never came")
            time.sleep(0.002)

    def test_one_try_at_a_time_and_an_open_that_succeeds_clears_the_error(self):
        gate = threading.Event()

        class File(object):
            size = 5

            def read(self, off, n):
                return b"hello"[off:off + n]

            def refresh(self):
                return 5

            def facts(self):
                return None                     # it has no identities

            def close(self):
                pass

        class Scripted(object):
            """An engine whose ``reader`` answers when the test lets it."""

            def __init__(self, answers):
                self.answers, self.calls = list(answers), 0

            def reader(self, location):
                self.calls += 1
                gate.wait(support.LIMIT)
                answer = self.answers.pop(0)
                if isinstance(answer, Exception):
                    raise answer
                return answer

        eng = Scripted([core.EngineError("not-found", 2, "nowhere"), File()])
        src = engine.EngineSource(self.loc("nowhere"), engine=eng)
        self.addCleanup(src.close)
        self.addCleanup(gate.set)
        seen = []
        src.subscribe(lambda s, what: seen.append((what, s.opened, s.size)))
        self.until(lambda: eng.calls == 1, "the file is never opened")
        # the open is under way: asking again adds no second one
        src.retry()
        src.retry()
        self.assertEqual(src._jobs.qsize(), 0)
        gate.set()
        self.until(lambda: src.error, "the failed open never shows")
        self.assertEqual((src.error[0], src.error_code, eng.calls), ("io", "not-found", 1))
        time.sleep(0.05)
        self.assertEqual((eng.calls, src._jobs.qsize(), src.opened), (1, 0, False))
        # a look at the length opens the file, and what the first try said is over
        del seen[:]
        self.assertFalse(src.refresh())
        self.until(lambda: src.opened, "the file is never opened")
        self.assertIsNone(src.error)
        self.assertIsNone(src.error_code)
        self.assertEqual(eng.calls, 2)
        self.assertEqual(self.wait(src, 0, 5), b"hello")
        # the length was there before the source said it is open
        sizes = [s for s in seen if s[0] == "size"]
        self.assertEqual(sizes[0], ("size", False, 5))
        self.assertIn(("data", True, 5), seen)
        # a retry that fails once more can be asked again
        eng2 = Scripted([core.EngineError("not-found", 2, "x"), core.EngineError("permission", 5, "x"), File()])
        again = engine.EngineSource(self.loc("x"), engine=eng2)
        self.addCleanup(again.close)
        self.until(lambda: again.error, "the failed open never shows")
        again.retry()
        self.until(lambda: again.error_code == "permission", "the second failure never shows")
        again.retry()
        self.until(lambda: again.opened, "the file is never opened")
        self.assertEqual((again.error, eng2.calls), (None, 3))

    def test_retry_asks_again_when_a_subscriber_raises(self):
        src = engine.EngineSource(self.loc("later"), engine=self.engine)
        self.addCleanup(src.close)
        self.until(lambda: src.error, "the failed open never shows")
        self.file("later", data=b"now")
        raised = []

        def bad(s, what):
            if not raised:
                raised.append(what)
                raise RuntimeError("subscriber bug")
        src.subscribe(bad)
        self.assertRaises(RuntimeError, src.retry)
        self.until(lambda: src.opened, "the file is not tried again")
        self.assertEqual(self.wait(src, 0, 10), b"now")

    def test_a_request_that_waits_when_the_thread_ends_is_served(self):
        data = b"0123456789" * 100
        self.file("f.bin", data=data)
        src = self.source("f.bin", block_size=100)
        self.assertEqual(self.wait(src, 0, 10), data[:10])
        first = src._thread
        real, gate, died = engine._serve_one, threading.Event(), []

        def once(*args):
            engine._serve_one = real
            gate.wait(support.LIMIT)
            raise MemoryError("no room for anything")
        self.addCleanup(setattr, engine, "_serve_one", real)
        self.addCleanup(setattr, threading, "excepthook", threading.excepthook)
        self.addCleanup(gate.set)
        threading.excepthook = lambda a: died.append(a.exc_type.__name__)
        engine._serve_one = once
        self.assertIs(src.read(500, 10), NO_BYTES)          # in the thread's hand when it ends
        self.until(lambda: src._jobs.qsize() == 0, "the request is never taken")
        self.assertIs(src.read(700, 10), NO_BYTES)          # waits behind it
        self.assertEqual(src._jobs.qsize(), 1)
        gate.set()
        first.join(support.LIMIT)
        self.assertEqual(died, ["MemoryError"])
        # nobody asks for anything more: the one that waited gets its thread
        end = time.monotonic() + support.LIMIT
        while 700 not in src._blocks:
            self.assertLess(time.monotonic(), end, "the request that waited was never served")
            time.sleep(0.002)
        self.assertEqual(src.read(700, 10), data[700:710])
        self.assertIsNot(src._thread, first)

    def test_a_thread_that_ends_is_followed_by_another(self):
        data = b"0123456789" * 100
        self.file("f.bin", data=data)
        src = self.source("f.bin", block_size=100)
        self.assertEqual(self.wait(src, 0, 10), data[:10])
        first = src._thread
        real, died = engine._serve_one, []

        def once(*args):
            engine._serve_one = real
            raise MemoryError("no room for anything")
        self.addCleanup(setattr, engine, "_serve_one", real)
        self.addCleanup(setattr, threading, "excepthook", threading.excepthook)
        threading.excepthook = lambda a: died.append(a.exc_type.__name__)
        engine._serve_one = once
        self.assertIs(src.read(500, 10), NO_BYTES)
        first.join(support.LIMIT)
        self.assertFalse(first.is_alive())
        self.assertEqual(died, ["MemoryError"])
        # the read it had in hand failed, and says so
        self.assertEqual(src.error, ("fetch", "The file engine failed"))
        self.assertEqual(src.error_code, "internal")
        self.assertIsNone(src._thread)
        self.assertIs(src.read(500, 10), NO_BYTES)
        # the next request starts a thread, on the file that is open already
        src.retry()
        self.assertEqual(self.wait(src, 500, 10), data[500:510])
        self.assertIsNot(src._thread, first)
        self.assertTrue(src._thread.is_alive())
        self.assertFalse(src.refresh())
        src.close()
        self.until(lambda: not any(t.name == "connav-reader" for t in threading.enumerate()),
                   "a reader thread stays")

    def test_close_ends_the_thread(self):
        self.file("f", 100000)
        before = handles_after_gc()
        for _ in range(30):
            src = engine.EngineSource(self.loc("f"), engine=self.engine, block_size=4096)
            self.wait(src, 0, 10)
            src.close()
            src.close()
            self.assertIs(src.read(50000, 10), NO_BYTES)        # nothing comes any more
        idle_src = engine.EngineSource(self.loc("f"), engine=self.engine)
        idle_src.close()                                        # never read
        dropped = engine.EngineSource(self.loc("f"), engine=self.engine)
        self.wait(dropped, 0, 10)
        del dropped                                             # not closed, just gone
        end = time.monotonic() + support.LIMIT
        while any(t.name == "connav-reader" for t in threading.enumerate()):
            gc.collect()
            self.assertLess(time.monotonic(), end, "a reader thread stays")
            time.sleep(0.005)
        self.assertLessEqual(handles_after_gc(), before + 4)


def handles_after_gc():
    gc.collect()
    time.sleep(0.02)
    return support.handles()


class Pumping(Tree):
    def test_the_pump_brings_rows_and_asks_for_a_redraw(self):
        for i in range(30):
            self.file("f%02d" % i)
        app = support.FakeApp()
        pump = engine.pump(app, self.engine)
        self.addCleanup(pump.close)
        self.assertEqual(len(app.timers), 1)            # the slow look only
        src = engine.ListingSource(self.loc(), engine=self.engine, check_every=None)
        self.addCleanup(src.close)
        pump.watch(src)
        self.assertEqual(len(app.timers), 2)            # and the fast one while it loads
        self.assertTrue(app.spin(lambda: src.count() == 31))
        self.assertGreaterEqual(app.draws, 1)
        self.assertTrue(app.spin(lambda: len(app.timers) == 1), "the fast timer stays")
        draws = app.draws
        # a sort the engine does later kicks the pump by itself
        src.close()
        big = engine.ListingSource(self.loc(), engine=self.engine, check_every=None, sync_limit=0)
        self.addCleanup(big.close)
        pump.watch(big)
        self.assertTrue(app.spin(lambda: not big.loading and len(app.timers) == 1))
        epoch = big.epoch
        big.sort("size", True, False)
        self.assertEqual(len(app.timers), 2)
        self.assertTrue(app.spin(lambda: big.epoch != epoch))
        self.assertGreater(app.draws, draws)
        self.assertTrue(app.spin(lambda: len(app.timers) == 1))

    def test_a_change_on_disk_reaches_a_list_through_the_slow_timer(self):
        self.file("one")
        class Quick(engine.Pump):
            SLOW = 0.05

        app = support.FakeApp()
        pump = Quick(app, self.engine)
        self.addCleanup(pump.close)
        src = engine.ListingSource(self.loc(), engine=self.engine, check_every=0.05)
        self.addCleanup(src.close)
        pump.watch(src)
        panel = FileList(0, 0, 40, 10, source=src)
        self.assertTrue(app.spin(lambda: not src.loading and len(app.timers) == 1))
        self.file("two")
        self.assertTrue(app.spin(lambda: "two" in names(src)))
        self.assertEqual(panel.source, src)

    def test_events_go_to_their_subscribers(self):
        # an engine of its own: its first look at the drives finds something
        # new for certain (a later look says so only when a drive changed)
        eng = core.Engine()
        app = support.FakeApp()
        pump = engine.pump(app, eng)
        self.addCleanup(pump.close)
        got = []

        def roots(*event):
            got.append(event)
        pump.subscribe("roots", roots)
        other = []
        pump.subscribe("no-such-kind", other.append)
        eng.roots(True)
        pump.kick()
        self.assertTrue(app.spin(lambda: got and not eng.busy()))
        self.assertTrue(all(e[0] == "roots" and e[1] == 0 for e in got))
        self.assertEqual(other, [])
        n = len(got)
        pump.unsubscribe("roots", roots)
        eng.roots(True)
        pump.kick()
        self.assertTrue(app.spin(lambda: not eng.busy() and len(app.timers) == 1))
        self.assertEqual(len(got), n)
        pump.close()
        self.assertEqual(app.timers, [])
        pump.kick()                                     # closed: no timer comes back
        self.assertEqual(app.timers, [])

    def test_a_subscriber_that_raises_loses_no_event(self):
        events = [("found", 1, "a"), ("found", 2, "b"), ("asked", 7), ("found", 3, "c")]

        class Queued(object):
            """An engine with four events waiting."""

            def __init__(self):
                self.waiting = list(events)

            def poll(self):
                out, self.waiting = self.waiting, []
                return out

            def busy(self):
                return False

        for failure in (RuntimeError("subscriber bug"), SystemError("worse")):
            app = support.FakeApp()
            eng = Queued()
            pump = engine.Pump(app, eng)
            self.addCleanup(pump.close)
            first, second, questions, reported = [], [], [], []

            def bad(*event):
                first.append(event)
                if len(first) == 1:
                    raise failure
            pump.subscribe("found", bad)
            pump.subscribe("found", lambda *event: second.append(event))
            pump.subscribe("asked", lambda *event: questions.append(event))
            pump.on_error = lambda exc, event: reported.append((exc, event))
            self.assertFalse(pump.step())                   # raises nothing
            found = [e for e in events if e[0] == "found"]
            self.assertEqual(first, found)
            self.assertEqual(second, found)
            self.assertEqual(questions, [("asked", 7)])
            self.assertEqual(eng.waiting, [])
            self.assertEqual(reported, [(failure, events[0])])
            self.assertEqual(pump.failures, 1)
            self.assertEqual(pump.last_failure, (events[0], failure))
            self.assertEqual(len(app.timers), 1)            # the slow look goes on

            # every one raises, and so does the report: still no event lost
            def always(*event):
                raise failure
            pump.on_error = always
            pump.subscribe("asked", always)
            eng.waiting = list(events)
            self.assertFalse(pump.step())
            self.assertEqual(len(first), 6)
            self.assertEqual(questions, [("asked", 7)] * 2)
            self.assertEqual(pump.failures, 3)              # the subscriber, and the report
            pump.on_error = None
            eng.waiting = list(events)
            self.assertFalse(pump.step())
            self.assertEqual(pump.failures, 4)

        # the user's way out is raised, after everybody had their events
        app = support.FakeApp()
        eng = Queued()
        pump = engine.Pump(app, eng)
        self.addCleanup(pump.close)
        seen = []

        def stop(*event):
            raise KeyboardInterrupt()
        pump.subscribe("found", stop)
        pump.subscribe("found", lambda *event: seen.append(event))
        self.assertRaises(KeyboardInterrupt, pump.step)
        self.assertEqual(len(seen), 3)

    def test_a_source_that_raises_holds_up_no_other(self):
        class Idle(object):
            def poll(self):
                return []

            def busy(self):
                return False

        class Source(object):
            busy = False

            def __init__(self, failure=None):
                self.failure, self.polls = failure, 0

            def poll(self):
                self.polls += 1
                if self.failure is not None:
                    raise self.failure
                return True

        class Odd(BaseException):
            """Neither an Exception nor one of the two that pass."""

        for failure in (RuntimeError("source bug"), Odd()):
            app = support.FakeApp()
            pump = engine.Pump(app, Idle())
            self.addCleanup(pump.close)
            # a set has no order: whichever comes first, the good ones are polled
            sources = [Source(), Source(failure), Source(), Source(failure), Source()]
            for s in sources:
                pump.watch(s)
            reported = []
            pump.on_error = lambda exc, event: reported.append((exc, event))
            for look in (1, 2, 3):
                self.assertFalse(pump.step())               # raises nothing, every tick
                self.assertEqual([s.polls for s in sources], [look] * 5)
                self.assertEqual(pump.failures, 2 * look)
                self.assertEqual(app.draws, look)
            self.assertEqual(pump.last_failure, (("source", 0), failure))
            self.assertEqual(reported, [(failure, ("source", 0))] * 3)

        # the user's way out, from a subscriber: raised when everybody was served
        class Queued(Idle):
            def __init__(self):
                self.waiting = [("found", 1), ("found", 2)]

            def poll(self):
                out, self.waiting = self.waiting, []
                return out

        for way_out in (KeyboardInterrupt(), SystemExit(3)):
            app = support.FakeApp()
            eng = Queued()
            pump = engine.Pump(app, eng)
            self.addCleanup(pump.close)
            good, bad, seen, reported = Source(), Source(ValueError("x")), [], []

            def stop(*event):
                seen.append(event)
                raise way_out
            pump.subscribe("found", stop)
            pump.watch(good)
            pump.watch(bad)
            pump.on_error = lambda exc, event: reported.append(type(exc))
            with self.assertRaises(type(way_out)) as e:
                pump.step()
            self.assertIs(e.exception, way_out)
            self.assertEqual(len(seen), 2)
            self.assertEqual((good.polls, bad.polls, app.draws), (1, 1, 1))
            self.assertEqual(reported, [ValueError])        # the first that is no way out
            self.assertEqual(pump.failures, 3)
            # from a source
            pump.unsubscribe("found", stop)
            bad.failure = way_out
            self.assertRaises(type(way_out), pump.step)
            self.assertEqual((good.polls, bad.polls), (2, 2))
            # from the report: it passes too; anything else it raises is dropped and counted
            bad.failure = ValueError("y")

            def report(exc, event):
                raise way_out
            pump.on_error = report
            before = pump.failures
            self.assertRaises(type(way_out), pump.step)
            self.assertEqual(pump.failures, before + 2)

            def odd(exc, event):
                raise Odd()
            pump.on_error = odd
            self.assertFalse(pump.step())
            self.assertEqual(pump.failures, before + 4)

    def test_a_pump_goes_with_its_app(self):
        class Idle(object):
            def poll(self):
                return []

            def busy(self):
                return False

        eng = Idle()
        app = support.FakeApp()
        pump = engine.pump(app, eng)
        key = (id(app), id(eng))
        self.assertIs(engine._pumps.get(key), pump)
        self.assertIs(pump.app, app)
        self.assertIs(engine.pump(app, eng), pump)
        gone = weakref.ref(app)
        del app
        gc.collect()
        self.assertIsNone(gone(), "the pump keeps its app alive")
        self.assertIsNone(pump.app)
        self.assertNotIn(key, engine._pumps)
        self.assertTrue(pump._closed)
        self.assertFalse(pump.step())                       # a look without an app raises nothing
        pump.kick()
        self.assertIsNone(pump._fast)
        # the engine goes with the pump
        gone = weakref.ref(eng)
        del eng, pump
        gc.collect()
        self.assertIsNone(gone(), "something keeps the engine of a pump whose app is gone")
        # an app at the address of one that is gone gets a pump of its own
        app = support.FakeApp()
        eng = Idle()
        stale = engine.Pump(support.FakeApp(), eng)
        engine._pumps[(id(app), id(eng))] = stale
        fresh = engine.pump(app, eng)
        self.addCleanup(fresh.close)
        self.assertIsNot(fresh, stale)
        self.assertIs(fresh.app, app)
        self.assertTrue(stale._closed)

    def test_the_timer_lives_on_after_a_subscriber_that_raises(self):
        class Working(object):
            """An engine that is busy while events wait."""

            def __init__(self):
                self.waiting = []

            def poll(self):
                out, self.waiting = self.waiting, []
                return out

            def busy(self):
                return bool(self.waiting)

        app = support.FakeApp()
        eng = Working()
        pump = engine.pump(app, eng)
        self.addCleanup(pump.close)
        got = []

        def found(*event):
            got.append(event)
            raise RuntimeError("subscriber bug")
        pump.subscribe("found", found)
        for round_ in (1, 2, 3):
            eng.waiting = [("found", round_, i) for i in range(3)]
            pump.kick()
            self.assertEqual(len(app.timers), 2)
            # a timer whose function raised would end the spin with it
            self.assertTrue(app.spin(lambda: len(got) == 3 * round_ and len(app.timers) == 1))
            self.assertEqual(pump.failures, 3 * round_)
        self.assertEqual(eng.waiting, [])

    def test_one_pump_for_an_app_and_an_engine(self):
        app, other = support.FakeApp(), support.FakeApp()
        pump = engine.pump(app, self.engine)
        self.addCleanup(pump.close)
        self.assertIs(engine.pump(app, self.engine), pump)
        self.assertIs(engine.pump(app), pump)               # the engine of the process
        self.assertEqual(len(app.timers), 1)
        second = engine.pump(other, self.engine)
        self.addCleanup(second.close)
        self.assertIsNot(second, pump)
        self.assertEqual((len(app.timers), len(other.timers)), (1, 1))
        # closed: forgotten, and the next call makes a new one
        pump.close()
        self.assertEqual(app.timers, [])
        again = engine.pump(app, self.engine)
        self.addCleanup(again.close)
        self.assertIsNot(again, pump)
        self.assertIs(engine.pump(app, self.engine), again)
        self.assertIs(engine.pump(other, self.engine), second)
        again.close()
        second.close()
        self.assertFalse([k for k, v in engine._pumps.items() if v in (pump, again, second)])

    def test_a_real_app_has_what_the_pump_uses(self):
        from console_ui.app import App
        self.assertTrue(callable(getattr(App, "call_every", None)))
        self.assertTrue(callable(getattr(App, "invalidate", None)))
        # the pump refers to its app weakly, and a timer handle does not hold the app
        self.assertTrue(App.__weakrefoffset__)
        from console_ui.app import TimerHandle
        self.assertNotIn("app", TimerHandle.__slots__)


class Hygiene(Tree):
    def test_two_hundred_listings_leave_no_thread_and_no_handle(self):
        for i in range(20):
            self.file("f%02d" % i)
        self.folder("d")
        one = engine.ListingSource(self.loc(), engine=self.engine)
        settle(one)
        one.close()
        del one
        self.assertTrue(idle())
        before = handles_after_gc()
        for i in range(200):
            src = engine.ListingSource(self.loc(), engine=self.engine)
            if i % 3 == 0:
                settle(src)
                src.sort("size", True, False)
                src.cell(1, "owner")
            if i % 2:
                src.close()
            del src
        self.assertTrue(idle(), "%d engine threads stay" % core.Engine.threads())
        self.engine.poll()
        self.assertLessEqual(handles_after_gc(), before + 4)

    def test_dropping_a_listing_in_the_middle_of_a_scan(self):
        if not os.path.isdir(BIG):
            self.skipTest("no large folder")
        for _ in range(20):
            src = engine.ListingSource(core.loc_local(BIG), engine=self.engine)
            self.assertTrue(src.loading)
            del src
        began = time.monotonic()
        self.assertTrue(idle(10.0), "the scans did not stop")
        self.assertLess(time.monotonic() - began, 5.0)

    def test_the_process_ends_while_a_scan_runs(self):
        if not os.path.isdir(BIG):
            self.skipTest("no large folder")
        script = (
            "import sys\n"
            "sys.path.insert(0, %r)\n"
            "from apps.connav.core import engine\n"
            "core = engine.load()\n"
            "eng = engine.get()\n"
            "keep = [eng.listing(core.loc_local(%r)) for _ in range(8)]\n"
            "eng.roots()\n"
            "assert core.Engine.threads() > 0\n"
            "print('bye')\n"
            "%s\n")
        for ending in ("", "sys.exit(3)", "del keep, eng", "raise SystemExit(0)"):
            began = time.monotonic()
            p = subprocess.run([sys.executable, "-c", script % (REPO, BIG, ending)],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
            self.assertEqual(p.stdout.strip(), b"bye", p.stderr)
            self.assertEqual(p.stderr, b"", ending)
            self.assertEqual(p.returncode, 3 if "3" in ending else 0, ending)
            self.assertLess(time.monotonic() - began, 30.0)


class AwayAsked(unittest.TestCase):
    """``away`` reaches the engine with every call, as it was given."""

    PAIRS = (("link", "text"),)

    def setUp(self):
        self.asked = asked = []
        looked = []

        class Asked:
            loading, error, size = False, ("network-link", 0, "x", None), 3

            def count(self):
                return 0

            def poll(self):
                return False

            def close(self):
                pass

            def read(self, offset, size):
                return b"abc"

            def listing(self, at, hidden=True, check_every=None, away=()):
                asked.append((at, away))
                return self

            def reader(self, at, away=()):
                asked.append((at, away))
                return self

            def stat(self, at, follow=False, away=()):
                looked.append((at, follow, away))
                return (None,) * 12 + (1, 2)
        self.engine, self.looked = Asked(), looked

    def test_the_folders_that_are_read_at_once(self):
        self.assertEqual(engine.read_rows(self.engine, "x", 1)[1][0], "network-link")
        engine.read_rows(self.engine, "x", 1, away=list(self.PAIRS))
        list(engine.read_many(self.engine, ["x", "y"], 1, away=iter(self.PAIRS)))
        self.assertEqual(self.asked, [("x", ()), ("x", self.PAIRS), ("x", self.PAIRS), ("y", self.PAIRS)])

    def test_the_bytes_of_a_file(self):
        x = core.loc_local(os.path.abspath("x"))
        for away in ((), self.PAIRS):
            src = engine.EngineSource(x, engine=self.engine, away=away)
            self.addCleanup(src.close)
            end = time.monotonic() + 10
            while not src.opened and time.monotonic() < end:
                time.sleep(0.001)
        self.assertEqual(self.asked, [(x, ()), (x, self.PAIRS)])
        # what the file is comes with the bytes: no look by its name
        self.assertEqual(self.looked, [])


if __name__ == "__main__":
    unittest.main()
