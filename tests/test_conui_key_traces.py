"""Golden key traces: every key of a fixed list sent to an app
with each widget kind focused, the state after each key. Recorded before the
action tables existed (``tests/golden/make_key_traces.py``); the dispatch
and every migrated widget must reproduce them with the default keymap."""
import importlib.util
import json
import os
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location(
    "make_key_traces", os.path.join(HERE, "golden", "make_key_traces.py"))
mk = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mk)


class KeyTraces(unittest.TestCase):
    maxDiff = None

    def _compare(self, kind):
        with open(mk.path_of(kind), encoding="utf-8") as f:
            want = json.load(f)
        got = json.loads(mk.dump(mk.trace(kind)))
        self.assertEqual(got["keys"], want["keys"])
        for name in ("seq", "single"):
            for i, (g, w) in enumerate(zip(got[name], want[name])):
                self.assertEqual(g, w, "%s %s step %d key %r" % (kind, name, i, w["key"]))
            self.assertEqual(len(got[name]), len(want[name]))

    def test_every_kind_has_a_file_and_every_file_a_kind(self):
        files = sorted(f[5:-5] for f in os.listdir(os.path.join(HERE, "golden"))
                       if f.startswith("keys_") and f.endswith(".json"))
        self.assertEqual(files, sorted(mk.FACTORIES))


def _make(kind):
    def test(self):
        self._compare(kind)
    test.__name__ = "test_trace_%s" % kind
    return test


for _kind in sorted(mk.FACTORIES):
    setattr(KeyTraces, "test_trace_%s" % _kind, _make(_kind))
del _kind


if __name__ == "__main__":
    unittest.main()
