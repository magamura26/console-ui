"""
A panic in the native core ends one call, not the process (security review
of 2026-12-13, M2).

The release profile of the accelerator unwinds (``rust/Cargo.toml``), so
PyO3 catches a panic where the call entered Rust and raises
``console_ui_core.PanicException``. Before, a panic ended the process:
every pane of the application for one bug in one of them.

* a panic is an exception and the process lives (checked in a child
  process, where an abort is an exit status and not the end of the tests);
* ``scale_rgba(b"", 2**62, 1, 1, 1, True)``, where ``sw * sh * 4`` wrapped
  to 0, passed the size check and ended the process at an index past the
  end, is ``ValueError``: the sizes are multiplied with a check. (The
  release build does not check all arithmetic: that cost the emulator up
  to 18 % of its throughput. Where it wraps and an index goes wrong after
  it, that is a panic, and so an exception.)
* the pane a panic came from may be half changed: it is marked
  (``failed``) and every later call raises ``RuntimeError``;
* ``console_ui.vt.Vt`` raises ``RuntimeError`` for the panic itself, so
  code that guards a call with ``except Exception`` sees it.

The panics are asked for with ``VtCore._panic(how)``, a method of the
native class that is there for these tests.

Skipped when the accelerator is not active.
"""
import gc
import json
import os
import subprocess
import sys
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)

from console_ui import _accel, vt, vt_core  # noqa: E402

core = _accel.core
NATIVE = core is not None and vt.Vt is not vt.PyVt

#: the ways ``_panic`` can fail a call, and a piece of each panic's text
#: ("overflow" is not one of them in a build without overflow checks)
HOWS = (("panic", "asked for"), ("detached", "asked for"), ("index", "index out of bounds"))

#: every method of the native class with arguments it takes, and every
#: property; ``test_the_table_is_whole`` keeps it complete
CALLS = {
    "feed": (b"x",), "resize": (10, 5), "compressed": (1, None), "styles_since": (0,),
    "links_since": (0,), "rows_since": (0,), "row": (0,), "_row_key": (0,), "cursor": (),
    "text": (), "history_text": (), "history_rows": (), "lines": (0, 1), "row_wrapped": (0,),
    "text_range": (0, 0, 0, 1), "logical_lines": (), "_history_chunk": (0,), "history_stats": (),
    "housekeep": (), "set_history": (), "_modes": (), "_wrap_dump": (), "_hist_dump": (),
    "_intern_style": ((0, 0, 0, 0, 0),), "_set_pen": (0,), "_link_id": ("u",), "_get": ("_rows",),
    "blit": ([], [], [], [], 0, 1, 0, 0, 0, 1),
}
PROPERTIES = (
    "cols", "rows", "gen", "top", "epoch", "cx", "cy", "bells", "unknown", "title", "cwd",
    "spill_errors", "compress_errors", "history_limit", "history_bytes", "warm_rows",
    "history_first", "bulk", "narrow", "marks", "unknown_log", "default_fg", "default_bg",
    "cursor_color", "styles", "links")
#: properties that can be assigned, with a value
SETTERS = {
    "bells": 1, "unknown": 1, "title": "t", "cwd": "c", "history_limit": 5, "history_bytes": 5,
    "warm_rows": 5, "bulk": True, "narrow": True, "default_fg": (1, 2, 3), "default_bg": (1, 2, 3),
    "cursor_color": (1, 2, 3)}
#: what a failed pane still gives: the mark itself and the four callbacks
PLAIN = ("failed", "on_reply", "on_clipboard", "on_spill", "on_compress")
#: not called on a healthy pane by the table test
OWN_TEST = ("_panic", "_import", "blit_into")


def pane(cols=20, rows=5):
    v = vt.Vt(cols, rows)
    v.feed("one\r\ntwo \x1b[31mred\x1b[0m\r\n")
    return v


def fail(v, how="index"):
    """Fail the pane with a panic of the core, as raw as PyO3 raises it."""
    try:
        core.VtCore._panic(v, how)
    except core.PanicException as exc:
        return exc
    raise AssertionError("_panic(%r) did not panic" % (how,))


CHILD = r"""
import json, sys
import console_ui_core as core
out = {}
try:
    %s
except BaseException as exc:
    out = {"type": type(exc).__name__, "text": str(exc),
           "bases": [c.__name__ for c in type(exc).__mro__]}
else:
    out["type"] = None
out["alive"] = True
print(json.dumps(out))
"""


def child(statement):
    """Run one statement in a process of its own: (exit status, what it
    printed as a dict or None, the end of its stderr)."""
    env = dict(os.environ, PYTHONIOENCODING="utf-8",
               PYTHONPATH=os.pathsep.join([REPO] + [p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p]))
    got = subprocess.run([sys.executable, "-c", CHILD % statement], cwd=REPO, env=env,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True,
                         encoding="utf-8", errors="replace", timeout=60)
    lines = [t for t in got.stdout.splitlines() if t.startswith("{")]
    return got.returncode, (json.loads(lines[-1]) if lines else None), got.stderr[-400:]


class Quiet(unittest.TestCase):
    """Rust prints every panic on the standard error of the process (file
    descriptor 2): for the length of a test that goes nowhere."""

    def setUp(self):
        sys.stderr.flush()
        kept = os.dup(2)
        null = os.open(os.devnull, os.O_WRONLY)
        os.dup2(null, 2)
        os.close(null)

        def back():
            os.dup2(kept, 2)
            os.close(kept)
        self.addCleanup(back)


@unittest.skipUnless(NATIVE, "the accelerator is not active")
class TestAPanicIsAnException(Quiet):
    """The process lives."""

    def test_sizes_that_overflow_in_scale_rgba(self):
        for call in ("core.scale_rgba(b'', 2**62, 1, 1, 1, True)",
                     "core.scale_rgba(b'', 2**62, 4, 1, 1, False)",
                     "core.scale_rgba(bytes(4), 2**63 + 1, 2, 1, 1, True)",
                     "core.scale_rgba(bytes(4), 1, 1, 2**62, 4, True)"):
            status, out, err = child(call)
            self.assertEqual(status, 0, "%s: the process ended with status %r\n%s" % (call, status, err))
            self.assertEqual((out["alive"], out["type"]), (True, "ValueError"), (call, out))
            self.assertIn("bad sizes", out["text"])
        self.assertEqual(core.scale_rgba(bytes([1, 2, 3, 255] * 4), 2, 2, 1, 1, True), bytes([1, 2, 3, 255]))

    def test_arithmetic_that_overflows_in_a_pane(self):
        # a build with overflow checks panics; one without wraps and goes
        # on. Either way the process lives and the pane knows which it was.
        status, out, err = child("v = core.VtCore(20, 5); out['wrapped'] = v._panic('overflow') is False")
        self.assertEqual(status, 0, "the process ended with status %r\n%s" % (status, err))
        self.assertEqual(out["alive"], True)
        self.assertIn(out["type"], (None, "PanicException"))
        if out["type"] == "PanicException":
            self.assertIn("overflow", out["text"])
        v = pane()
        try:
            wrapped = core.VtCore._panic(v, "overflow") is False
        except core.PanicException:
            wrapped = False
        self.assertIs(v.failed, not wrapped)

    def test_every_kind_of_panic_in_a_pane(self):
        for how, text in HOWS:
            status, out, err = child("v = core.VtCore(20, 5); v._panic(%r)" % how)
            self.assertEqual(status, 0, "%s: the process ended with status %r\n%s" % (how, status, err))
            self.assertEqual((out["alive"], out["type"]), (True, "PanicException"), (how, out))
            self.assertIn(text, out["text"], how)
            self.assertIn("panicked at", err)       # where it was: on the standard error
            self.assertEqual(out["bases"][-2:], ["BaseException", "object"])
            self.assertNotIn("Exception", out["bases"])

    def test_the_exception_type(self):
        self.assertTrue(issubclass(core.PanicException, BaseException))
        self.assertFalse(issubclass(core.PanicException, Exception))

    def test_many_panics_in_one_process(self):
        # a panic leaves nothing behind that the next one trips over
        for i in range(40):
            v = vt.Vt(10, 3)
            with self.assertRaises(RuntimeError):
                v.feed("x")
                fail(v, HOWS[i % len(HOWS)][0])
                v.feed("y")
        gc.collect()
        self.assertEqual(pane().text()[0].rstrip(), "one")


@unittest.skipUnless(NATIVE, "the accelerator is not active")
class TestAFailedPane(Quiet):
    """The pane a panic came from raises from then on."""

    def test_a_pane_is_not_failed(self):
        self.assertIs(pane().failed, False)
        self.assertIs(vt.PyVt(4, 2).failed, False)

    def test_the_table_is_whole(self):
        # every public and private name of the native class is in one of
        # the tables above: a new method comes with its line here
        names = set(n for n in dir(core.VtCore) if not n.startswith("__"))
        known = set(CALLS) | set(PROPERTIES) | set(PLAIN) | set(OWN_TEST)
        self.assertEqual(sorted(names - known), [])
        self.assertEqual(sorted(known - names), [])
        for name in PROPERTIES + PLAIN:
            self.assertEqual(type(getattr(core.VtCore, name)).__name__, "getset_descriptor", name)
        for name in list(CALLS) + list(OWN_TEST):
            self.assertEqual(type(getattr(core.VtCore, name)).__name__, "method_descriptor", name)

    def test_the_table_fits_a_healthy_pane(self):
        v = pane()
        for name, args in sorted(CALLS.items()):
            getattr(v, name)(*args)
        for name in PROPERTIES:
            getattr(v, name)
        for name, value in SETTERS.items():
            setattr(v, name, value)
        self.assertIs(v.failed, False)

    def test_every_call_raises_after_a_panic(self):
        for how, _text in HOWS:
            v = pane()
            fail(v, how)
            self.assertIs(v.failed, True, how)
            calls = dict(CALLS, _panic=("panic",), _import=(vt.PyVt(2, 2),), blit_into=(None, 0, 0))
            for name, args in sorted(calls.items()):
                for call in (getattr(v, name), getattr(core.VtCore, name).__get__(v)):
                    with self.assertRaises(RuntimeError, msg="%s after %s" % (name, how)) as cm:
                        call(*args)
                    self.assertIn("failed in an earlier call", str(cm.exception), name)
            for name in PROPERTIES:
                with self.assertRaises(RuntimeError, msg=name):
                    getattr(v, name)
            for name, value in SETTERS.items():
                with self.assertRaises(RuntimeError, msg=name):
                    setattr(v, name, value)
            # the Python parts of the class go through the same calls
            for call in (v.snapshot, lambda: v.restore(pane().snapshot()), lambda: v.modes,
                         lambda: list(v.history_chunks()), lambda: v._rows):
                with self.assertRaises(RuntimeError, msg=how):
                    call()
            # what stays: the mark and the callbacks
            self.assertIs(v.failed, True)
            for name in PLAIN[1:]:
                self.assertIsNone(getattr(v, name))
            v.on_reply = len
            self.assertIs(v.on_reply, len)

    def test_other_panes_do_not_care(self):
        a, b = pane(), pane()
        fail(a)
        b.feed("three")
        self.assertEqual([t.rstrip() for t in b.text()[:3]], ["one", "two red", "three"])
        self.assertIs(b.failed, False)
        c = vt.Vt.from_snapshot(b.snapshot())
        self.assertEqual(c.text(), b.text())
        del a
        gc.collect()
        self.assertEqual(pane().cursor()[:2], (0, 2))

    def test_the_pane_is_not_left_borrowed(self):
        # the failure is the mark, not a borrow that was never given back:
        # the message says what happened
        v = pane()
        fail(v, "detached")
        with self.assertRaises(RuntimeError) as cm:
            v.feed(b"x")
        self.assertNotIn("borrowed", str(cm.exception))
        self.assertIn("failed in an earlier call", str(cm.exception))

    def test_an_error_that_is_no_panic_fails_nothing(self):
        v = pane()
        with self.assertRaises(ValueError):
            core.VtCore._panic(v, "no such way")
        with self.assertRaises(ValueError):
            v.resize("a", "b")
        with self.assertRaises(IndexError):
            v.row(99)

        def reply(data):
            raise KeyError("from a callback")
        v.on_reply = reply
        with self.assertRaises(KeyError):
            v.feed("\x1b[6n")
        v.on_reply = None
        self.assertIs(v.failed, False)
        v.feed("still here")
        self.assertIn("still here", v.text()[2])


@unittest.skipUnless(NATIVE, "the accelerator is not active")
class TestRuntimeErrorForThePanic(Quiet):
    """``console_ui.vt.Vt`` raises RuntimeError in place of the
    PanicException: ``except Exception`` sees it."""

    def tripping(self, *names):
        """A ``Vt`` class whose native methods ``names`` panic when they
        are called: ``vt_core.build`` over a core whose ``VtCore`` does
        so. The panic is a real one, under the borrow of a real call."""
        def trip(self, *args, **kw):
            return core.VtCore._panic(self, "detached")
        Trip = type("Trip", (core.VtCore,), dict((n, trip) for n in names))
        return vt_core.build(vt, types.SimpleNamespace(VtCore=Trip, PanicException=core.PanicException))

    def test_feed(self):
        V = self.tripping("feed")
        v = V(20, 5)
        with self.assertRaises(RuntimeError) as cm:
            v.feed(b"abc")
        self.assertIsInstance(cm.exception, Exception)
        text = str(cm.exception)
        self.assertIn("failed in feed", text)
        self.assertIn("asked for by VtCore._panic", text)       # the text of the panic
        self.assertIsInstance(cm.exception.__cause__, core.PanicException)
        self.assertIs(v.failed, True)
        # the next read of the pty: an ordinary error again
        with self.assertRaises(RuntimeError) as cm:
            v.feed(b"abc")
        self.assertIn("failed in an earlier call", str(cm.exception))

    def test_a_loop_that_guards_its_callbacks_goes_on(self):
        # what an application's reader callback sees: nothing that gets
        # past "except Exception"
        V = self.tripping("feed")
        panes = [V(20, 5), vt.Vt(20, 5), V(20, 5)]
        errors = []
        for _round in range(3):
            for v in panes:
                try:
                    v.feed(b"data\r\n")
                except Exception as exc:  # noqa: BLE001
                    errors.append(type(exc).__name__)
        self.assertEqual(errors, ["RuntimeError"] * 6)
        self.assertEqual(panes[1].text()[:3], ["data".ljust(20)] * 3)

    def test_the_other_methods(self):
        self.assertIn("resize", vt_core._GUARDED)
        calls = dict(CALLS, _import=(vt.PyVt(2, 2),), blit_into=(None, 0, 0))
        for name in vt_core._GUARDED + ("row",):
            V = self.tripping(name)
            v = V(20, 5)
            with self.assertRaises(RuntimeError, msg=name) as cm:
                getattr(v, name)(*calls[name])
            self.assertIn("failed in %s:" % name, str(cm.exception))
            self.assertIs(v.failed, True, name)

    def test_every_native_method_is_guarded(self):
        # the methods of the table, less the ones with their own code and
        # the test hook
        own = set(["feed", "row", "_row_key", "_panic"])
        self.assertEqual(sorted(set(vt_core._GUARDED)), sorted((set(CALLS) | set(OWN_TEST)) - own))
        self.assertEqual(len(vt_core._GUARDED), len(set(vt_core._GUARDED)))

    def test_what_is_no_panic_passes_as_it_is(self):
        v = pane()
        with self.assertRaises(IndexError):
            v.row(99)
        with self.assertRaises(ValueError):
            v.resize("a", 1)
        with self.assertRaises(ValueError):
            v.restore(b"no snapshot")
        with self.assertRaises(TypeError):
            v.lines()
        self.assertIs(v.failed, False)

    def test_a_core_that_aborts_has_nothing_to_guard(self):
        # an accelerator of the same interface version built before the
        # panic policy: no PanicException in it, and the class is as it was
        V = vt_core.build(vt, types.SimpleNamespace(VtCore=core.VtCore))
        self.assertIs(V.feed, core.VtCore.feed)
        self.assertIs(V.resize, core.VtCore.resize)
        v = V(10, 2)
        v.feed("abc")
        self.assertEqual(v.row(0)[0][:3], ["a", "b", "c"])


if __name__ == "__main__":
    unittest.main()
