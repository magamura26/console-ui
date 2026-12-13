"""
Limits of the terminal emulator that hostile output ran into
(console_ui/vt.py and the Rust emulator; security review of 2026-12-13).

M1  After a pane was made narrower a row keeps its cells beyond the width.
    A selector on a wide glyph that the new width cuts took the kept half
    for the glyph's second cell, gave it back and put the cursor on it: the
    cursor at column ``cols``. The next write was outside the row (the
    native emulator ended the process, the Python one raised out of
    ``feed``).
M6  The table of OSC 8 targets was held to a count only (65536 URLs of up
    to 4 kB). It is held to ``MAX_LINK_BYTES`` of URL text as well.

(H1, the code points of one cell, is in tests/test_conui_vt_narrow.py.)

A native emulator that fails may take its process with it, so the cases of
M1 run in a process of their own (``python tests/test_conui_vt_limits.py
--child <scene> <json arguments>``) and the tests read what it printed.
Both classes get every case: ``console_ui.vt.PyVt`` and, when the
accelerator is active, the native ``console_ui.vt.Vt``.
"""
import json
import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)

from console_ui import vt  # noqa: E402

WIDE = chr(0x6F22)
VS15 = chr(0xFE0E)
VS16 = chr(0xFE0F)
ACUTE = chr(0x301)
ZWJ = chr(0x200D)
TONE = chr(0x1F3FD)
HEART = chr(0x2764)


def classes():
    out = [("PyVt", vt.PyVt)]
    if vt.Vt is not vt.PyVt:
        out.append(("Vt", vt.Vt))
    return out


def state(v):
    """What a client or a later feed can see of the screen."""
    return {"cursor": [v.cx, v.cy, bool(v._wrap)], "size": [v.cols, v.rows], "top": v.top,
            "rows": [[list(r[0]), list(r[1])] for r in v._rows], "text": v.text(),
            "wraps": sorted(v._wr.items())}


def problems(v):
    """What must hold whatever was fed: the cursor is on the screen and a
    row is at least as wide as the pane."""
    bad = []
    if not (0 <= v.cx < v.cols and 0 <= v.cy < v.rows):
        bad.append("cursor (%d, %d) outside %dx%d" % (v.cx, v.cy, v.cols, v.rows))
    for y, r in enumerate(v._rows):
        if len(r[0]) < v.cols or len(r[1]) != len(r[0]):
            bad.append("row %d has %d cells and %d styles" % (y, len(r[0]), len(r[1])))
    return bad


def emit(**kw):
    print(json.dumps(kw))
    sys.stdout.flush()


def cut_glyph(cls, cols, new_cols, rows=4):
    """A pane made narrower with a wide glyph across its new last column
    and the cursor back behind that glyph, a wrap pending: the row is full
    of wide glyphs from the new last column on, the cursor is saved at the
    end of it, and restored after the resize."""
    v = cls(cols, rows)
    n = cols - (new_cols - 1)
    v.feed("\x1b[1;%dH" % new_cols + WIDE * (n // 2) + "x" * (n % 2) + "\x1b7")
    v.resize(new_cols, rows)
    v.feed("\x1b8")
    return v


# ---- scenes: what a child process runs -------------------------------------------
def scene_repro(follow):
    """The pane of the review: 10x4, five wide glyphs, the cursor saved
    behind them, 7 columns, the cursor back, VS15; then ``follow``."""
    for name, cls in classes():
        v = cls(10, 4)
        v.feed("\x1b[H" + WIDE * 5 + "\x1b7")
        v.resize(7, 4)
        v.feed("\x1b8" + VS15)
        emit(cls=name, at="selector", state=state(v), problems=problems(v))
        try:
            v.feed(follow)
        except Exception as exc:  # noqa: BLE001  (feed never raises)
            emit(cls=name, at="follow", error="%s: %s" % (type(exc).__name__, exc))
            continue
        emit(cls=name, at="follow", state=state(v), problems=problems(v))


SELECTORS = (VS15, VS16, ACUTE, ZWJ + "b", TONE, ZWJ + WIDE, VS15 + VS16)
FOLLOW = ("\n\n\n\n\nx", "\x1b[1K", "\x1b[K", "xy", WIDE, "\x1b[2@", "\x1b[P", "\x1b[X", "\t", "\x1b[3b",
          "\x1b[D" + VS15, "\r\n" + WIDE + VS15)
SETUP = ("", "\x1b[?7l", "\x1b[4h", "\x1b[?1049h")


def scene_sweep():
    """Every width from 2 to 9 made narrower by every amount, a selector on
    the glyph the new width cuts, and something written after it."""
    cases = 0
    bad = []
    for cols in range(2, 10):
        for new_cols in range(1, cols):
            for setup in SETUP:
                for sel in SELECTORS:
                    for follow in FOLLOW:
                        cases += 1
                        seen = []
                        for name, cls in classes():
                            try:
                                v = cut_glyph(cls, cols, new_cols)
                                v.feed(setup)
                                v.feed(sel)
                                found = problems(v)
                                v.feed(follow)
                                found += problems(v)
                                seen.append(state(v))
                            except Exception as exc:  # noqa: BLE001
                                found = ["%s: %s" % (type(exc).__name__, exc)]
                            if found and len(bad) < 5:
                                bad.append([name, cols, new_cols, setup, sel, follow, found])
                        if len(seen) == 2 and seen[0] != seen[1] and len(bad) < 5:
                            bad.append(["the classes differ", cols, new_cols, setup, sel, follow,
                                        [k for k in seen[0] if seen[0][k] != seen[1][k]]])
    emit(cases=cases, bad=bad)


SCENES = {"repro": scene_repro, "sweep": scene_sweep}


def child(scene, *args):
    """The lines a scene printed, in a process of its own. A process that
    did not end well is a failure with what it wrote last."""
    env = dict(os.environ, PYTHONIOENCODING="utf-8",
               PYTHONPATH=os.pathsep.join([REPO] + [p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p]))
    got = subprocess.run([sys.executable, os.path.abspath(__file__), "--child", scene, json.dumps(args)],
                         cwd=REPO, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         universal_newlines=True, encoding="utf-8", errors="replace", timeout=110)
    lines = [json.loads(t) for t in got.stdout.splitlines() if t.startswith("{")]
    if got.returncode != 0:
        said = [(d.get("cls"), d.get("at"), d.get("error") or d.get("problems")) for d in lines]
        raise AssertionError("the process of scene %r ended with status %r\nprinted before: %r\n%s"
                             % (scene, got.returncode, said, got.stderr[-600:]))
    return lines


class TestJoinAfterShrink(unittest.TestCase):
    """M1: a glyph cut by a narrower pane and the cell kept beyond the width."""

    def repro(self, follow):
        lines = child("repro", follow)
        got = {}
        for d in lines:
            self.assertNotIn("error", d, d)
            self.assertEqual(d["problems"], [], (d["cls"], d["at"]))
            got.setdefault(d["at"], []).append(d["state"])
        self.assertEqual(len(got["selector"]), len(classes()))
        self.assertEqual(len(got["follow"]), len(classes()))
        for at in got:
            for other in got[at][1:]:
                self.assertEqual(other, got[at][0], at)         # the classes agree
        return got["selector"][0], got["follow"][0]

    def test_a_selector_on_the_cut_glyph_leaves_the_cursor_on_the_screen(self):
        sel, then = self.repro("\n\n\n\n\nx")
        # the cursor stays behind the last column, a wrap pending: column 6 of 7
        self.assertEqual(sel["cursor"], [6, 0, True])
        self.assertEqual(sel["size"], [7, 4])
        # the glyph is narrow now and the half the row kept is not part of it
        self.assertEqual(sel["rows"][0][0], [WIDE, "", WIDE, "", WIDE, "", WIDE + VS15, " ", WIDE, ""])
        self.assertEqual(sel["text"][0], WIDE * 3 + WIDE + VS15)
        # five line feeds and a character: it wraps to a new line
        self.assertEqual(then["cursor"], [1, 3, False])
        self.assertEqual([t.rstrip() for t in then["text"]], ["", "", "", "x"])
        self.assertEqual(then["top"], 3)

    def test_erasing_to_the_cursor_after_it(self):
        sel, then = self.repro("\x1b[1K")
        self.assertEqual(then["cursor"][:2], [6, 0])
        self.assertEqual(then["text"][0], " " * 7)
        self.assertEqual(then["rows"][0][0], [" "] * 8 + [WIDE, ""])    # the kept cells stay
        self.assertEqual(len(then["rows"][0][1]), 10)

    def test_every_width_selector_and_write(self):
        (got,) = child("sweep")
        self.assertEqual(got["bad"], [])
        self.assertEqual(got["cases"], 36 * len(SETUP) * len(SELECTORS) * len(FOLLOW))

    def test_a_glyph_that_stays_wide_keeps_its_cut_half(self):
        # a mark on the cut glyph: still wide, still cut, drawn blank, and
        # whole again when the pane is as wide as it was
        for name, cls in classes():
            v = cut_glyph(cls, 10, 7)
            v.feed(ACUTE)
            self.assertEqual(problems(v), [], name)
            self.assertEqual(v._rows[0][0][6:], [WIDE + ACUTE, "", WIDE, ""], name)
            self.assertEqual(v.cursor()[:2], (6, 0), name)
            self.assertEqual(v.row(0)[0][6], " ", name)
            v.resize(10, 4)
            self.assertEqual(v.row(0)[0][6:], [WIDE + ACUTE, "", WIDE, ""], name)

    def test_a_selector_inside_the_width_is_what_it_was(self):
        # the second cell is on the screen: it is given back and the
        # cursor goes there, as before
        for name, cls in classes():
            v = cls(10, 2)
            v.feed(WIDE + VS15)
            self.assertEqual((v._rows[0][0][:3], v.cursor()[:2]), ([WIDE + VS15, " ", " "], (1, 0)), name)
            v = cls(4, 2)
            v.feed("ab" + WIDE + VS15)                  # the glyph ends at the margin
            self.assertEqual((v._rows[0][0], v.cursor()[:2], bool(v._wrap)),
                             (["a", "b", WIDE + VS15, " "], (3, 0), False), name)
            v = cls(4, 2)
            v.feed("abc" + HEART + VS16)                # wide by its selector: it does not fit
            self.assertEqual(problems(v), [], name)


def link_url(i, size):
    return ("http://host/%05d/" % i).ljust(size, "x")


def links_fed(cls, count, size, cols=80, **kw):
    """A pane fed ``count`` targets of ``size`` characters, one character
    of text in each."""
    v = cls(cols, 24, **kw)
    for i in range(count):
        v.feed("\x1b]8;;%s\x07%s" % (link_url(i, size), "abcdefghij"[i % 10]))
    v.feed("\x1b]8;;\x07")
    return v


def cell_links(v, count):
    """The link id of the first ``count`` cells ever written."""
    first, rows = v.lines(v.history_first, v.top - v.history_first + v.rows)
    out = []
    for r in rows:
        out.extend(v.styles[sid][4] for sid in r[1][:v.cols])
    return out[:count]


class TestLinkBudget(unittest.TestCase):
    """M6: the link table holds at most ``MAX_LINK_BYTES`` of URL text,
    counted as four bytes a code point."""

    def test_the_limit(self):
        self.assertEqual(vt.MAX_LINK_BYTES, 4 << 20)

    def test_targets_over_the_budget_are_no_links(self):
        budget = 4 << 20
        fit = budget // (4 * 4000)                      # 262 targets of 4000 characters
        views = []
        for name, cls in classes():
            v = links_fed(cls, 2000, 4000)
            links = list(v.links)
            self.assertEqual(len(links), 1 + fit, name)
            self.assertLessEqual(4 * sum(map(len, links)), budget, name)
            self.assertEqual(v._link_bytes, 4 * sum(map(len, links)), name)
            ids = cell_links(v, 2000)
            # the first ones resolve, each to its own target; the later cells have no link
            self.assertEqual([links[k] for k in ids[:fit]], [link_url(i, 4000) for i in range(fit)], name)
            self.assertEqual(set(ids[fit:]), set([0]), name)
            # a target the table has is still found, and a small one that fits is taken
            v.feed("\r\n\x1b]8;;%s\x07k\x1b]8;;http://small/\x07s\x1b]8;;%s\x07n\x1b]8;;\x07"
                   % (link_url(5, 4000), link_url(5000, 4000)))
            row = v._rows[v.cy]
            got = [v.links[v.styles[sid][4]] for sid in row[1][:3]]
            self.assertEqual(got, [link_url(5, 4000), "http://small/", ""], name)
            views.append((list(v.links), list(v.styles), [(list(r[0]), list(r[1])) for r in v._rows],
                          v.history_text(), v._link_bytes))
        for other in views[1:]:
            self.assertEqual(other, views[0])

    def test_the_budget_to_the_byte(self):
        for name, cls in classes():
            v = cls(20, 4)
            for i in range(131):
                self.assertEqual(v._link_id("%04d" % i + "y" * 7996), i + 1, name)      # 131 * 32000 bytes
            left = (4 << 20) - 131 * 32000                                              # 2304
            self.assertEqual(v._link_bytes, (4 << 20) - left, name)
            self.assertEqual(v._link_id("z" * (left // 4 + 1)), 0, name)
            self.assertEqual(v._link_id("z" * (left // 4)), 132, name)
            self.assertEqual(v._link_bytes, 4 << 20, name)
            self.assertEqual(v._link_id("q"), 0, name)
            self.assertEqual(v._link_id("z" * (left // 4)), 132, name)                  # known: found
            self.assertEqual(v._link_id(""), 0, name)
            self.assertEqual(len(v.links), 133, name)

    def test_a_compaction_counts_again(self):
        # targets nothing shows any more leave the table, and their bytes with them
        for name, cls in classes():
            v = cls(40, 4, history_limit=0, warm_rows=0)
            for i in range(5000):
                v.feed("\x1b]8;;http://host/%05d\x07x\x1b]8;;\x07\r\n" % i)
            links = list(v.links)
            self.assertLess(len(links), 1000, name)     # (looked over when it passes 4096)
            self.assertGreater(v.epoch, 0, name)
            self.assertEqual(v._link_bytes, 4 * sum(map(len, links)), name)
            self.assertGreater(v._link_id("http://new/"), 0, name)

    def test_a_snapshot_over_the_budget_is_refused(self):
        src = vt.PyVt(20, 4)
        src.feed("\x1b]8;;http://kept/\x07k\x1b]8;;\x07")
        good = src.snapshot()
        for i in range(140):                            # 140 * 32000 bytes: over
            src.links.append("%04d" % i + "y" * 7996)
        bad = src.snapshot()
        for name, cls in classes():
            v = cls(10, 3)
            v.feed("keep")
            with self.assertRaises(ValueError, msg=name):
                v.restore(bad)
            self.assertEqual(v.text()[0].rstrip(), "keep", name)
            v.restore(good)
            self.assertEqual(list(v.links), ["", "http://kept/"], name)
            self.assertEqual(v._link_bytes, 4 * len("http://kept/"), name)
            # and the restored pane counts on from there
            for i in range(140):
                v._link_id("%04d" % i + "y" * 7996)
            self.assertLessEqual(v._link_bytes, 4 << 20, name)
            self.assertEqual(len(v.links), 2 + 131, name)

    def test_a_snapshot_keeps_the_count(self):
        for name, cls in classes():
            v = links_fed(cls, 300, 4000)
            w = cls.from_snapshot(v.snapshot())
            self.assertEqual(w._link_bytes, v._link_bytes, name)
            self.assertEqual(w._link_id(link_url(9000, 4000)), 0, name)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--child"]:
        SCENES[sys.argv[2]](*json.loads(sys.argv[3]))
        sys.exit(0)
    unittest.main()
