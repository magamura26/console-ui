"""
Smoke test for tests/bench/syntax_bench.py: the frame bench
runs once on a small screen and small documents, the CLI parses, and the G2
benches (tokenize, cold, key, big, profile) run once on small inputs. Keeps
the script from rotting; it measures nothing.
"""
import importlib.util
import io
import json
import os
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401  (real module on Unix)
except Exception:  # noqa: BLE001  - Windows: stub both (tty imports termios too)
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")


def _load():
    path = os.path.join(HERE, "bench", "syntax_bench.py")
    spec = importlib.util.spec_from_file_location("syntax_bench_smoke_mod", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


bench = _load()


class SyntaxBenchSmoke(unittest.TestCase):

    def test_frame_small(self):
        data = bench.run_frame(cols=60, rows=16, reps=1, warmup=0,
                               py_lines=120, md_lines=80)
        self.assertEqual(data["size"], [60, 16])
        self.assertEqual(set(data["results"]), {"TextArea", "TextView", "MarkdownView"})
        for name, r in data["results"].items():
            for sc in bench.SCENARIOS:
                m = r[sc]
                for k in ("draw_ms", "settle_ms", "render_ms", "frame_ms", "full_render_ms"):
                    self.assertGreaterEqual(m[k], 0.0, (name, sc, k))
                self.assertGreater(m["full_bytes"], 0, (name, sc))
            self.assertEqual(r["still"]["bytes"], 0, name)   # unchanged frame
            self.assertGreater(r["scroll"]["bytes"], 0, name)
        env = data["env"]
        self.assertIn(env["core_backend"], ("py", "rust"))
        self.assertTrue(env["python"])

    def test_frame_highlight_textarea(self):
        for gutter in (True, False):
            data = bench.run_frame(cols=60, rows=16, reps=1, warmup=0, py_lines=120,
                                   md_lines=80, highlight=True, line_numbers=gutter)
            r = data["results"]["TextArea"]
            self.assertTrue(r["highlight"].startswith("Highlighter('python')"))
            self.assertEqual(r["highlight"].endswith("+ line_numbers"), gutter)
            self.assertEqual(data["line_numbers"], gutter)
            self.assertEqual(r["still"]["bytes"], 0)
            self.assertGreater(r["scroll"]["bytes"], 0)

    def test_documents_deterministic(self):
        self.assertEqual(bench.python_source(50), bench.python_source(50))
        self.assertEqual(len(bench.python_source(300).split("\n")), 300)
        md = bench.markdown_source(200)
        self.assertIn("```python", md)
        self.assertEqual(md, bench.markdown_source(200))

    def test_cli_json(self):
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "r.json")
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = bench.main(["frame", "--reps", "1", "--warmup", "0", "--cols", "40",
                                 "--rows", "10", "--py-lines", "60", "--md-lines", "40",
                                 "--json", out])
            self.assertEqual(rc, 0)
            with open(out, encoding="utf-8") as f:
                self.assertEqual(json.load(f)["bench"], "frame")

    def _run(self, argv):
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "r.json")
            buf = io.StringIO()
            with redirect_stdout(buf):
                self.assertEqual(bench.main(argv + ["--json", out]), 0)
            with open(out, encoding="utf-8") as f:
                return json.load(f)

    def test_g2_benches_small(self):
        t = self._run(["tokenize", "--reps", "1", "--warmup", "0", "--bytes", "500",
                       "--lang", "python,json"])
        self.assertEqual(set(t["results"]), {"python", "json"})
        for r in t["results"].values():
            self.assertGreater(r["line"]["lines_per_s"], 0)
            self.assertGreater(r["chunk60"]["mb_per_s"], 0)
        self.assertIn("kernel_on", t["env"])
        c = self._run(["cold", "--reps", "1", "--warmup", "0"])["results"]["python_screen"]
        self.assertEqual((c["rows"], c["cols"]), (60, 80))
        self.assertGreater(c["compile_ms"], 0)
        k = self._run(["key", "--reps", "1", "--warmup", "0"])["results"]["python"]
        self.assertEqual(k["same_state"]["tokenized"], 1)       # the edited line only
        self.assertGreater(k["open_string"]["tokenized"], 1)    # the lines below too
        self.assertGreater(k["textarea_highlight"]["ms"], 0)
        b = self._run(["big", "--reps", "1", "--warmup", "0", "--lines", "3000",
                       "--window", "200", "--mem-lines", "300"])["results"]["python"]
        self.assertTrue(b["jump_end_approximate"] or b["lines"] <= 20000)
        self.assertTrue(b["exact_after_refine"])
        self.assertGreater(b["per_line_b"], 0)
        self.assertLessEqual(b["total_100k_cached_lines"], 200 + 50)

    def test_profile_and_compare(self):
        p = bench.run_profile(frames=1)
        self.assertIn("TextArea", p["results"])
        for name, r in p["results"].items():
            for sc in bench.SCENARIOS:
                self.assertGreaterEqual(r[sc]["paint_share"], 0.0, name)
                self.assertLessEqual(r[sc]["paint_share"], 1.0, name)
        rows = bench.compare_rows({"a": {"x_ms": 2.0}}, {"a": {"x_ms": 1.0}})
        self.assertEqual(rows, [("a.x_ms", 2.0, 1.0, -1.0, -50.0)])

    def test_merge_rounds(self):
        m = bench.merge_rounds([{"a": 1.0, "n": 3, "s": "x", "samples": [1]},
                                {"a": 3.0, "n": 5, "s": "y", "samples": [2]},
                                {"a": 2.0, "n": 4, "s": "z"}])
        self.assertEqual(m, {"a": 2.0, "n": 4, "s": "x"})

    def test_highlight_flag_reports_na_or_runs(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            data = bench.run_frame(cols=40, rows=10, reps=1, warmup=0,
                                   py_lines=60, md_lines=40, highlight=True)
        for r in data["results"].values():
            self.assertTrue(r["highlight"] == bench.NA or "still" in r)


if __name__ == "__main__":
    unittest.main()
