"""
render()'s colour-string caches: bounded, dropped one at a time, and not
refilled over and over by a picture that changes.

What a cache holds never changes the bytes, so every policy is compared with
a screen whose caches have no cap.
"""
import os
import random
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from console_ui import screen as S                          # noqa: E402
from console_ui.screen import BOLD, UNDERLINE, Screen        # noqa: E402

PAL = {"winBg": "#000000", "text": "#cccccc", "border": "#444444", "accent": "#3366ff"}
CACHES = ("_fgp_cache", "_bgp_cache", "_fg_cache", "_bg_cache", "_fgbg_cache", "_sgr_cache")


def colour(n):
    return "#%02x%02x%02x" % (n * 37 % 256, n * 91 % 256, n * 53 % 256)


def picture(scr, frame, colours=1 << 20):
    """Every cell its own pair, other pairs in every frame."""
    for i in range(scr.cols * scr.rows):
        fg = colour((i * 7 + frame * 13) % colours)
        bg = colour((i * 3 + frame * 29 + 1) % colours)
        scr.put(i % scr.cols, i // scr.cols, "▀", fg, bg)


def sizes(scr):
    return {n: len(getattr(scr, n)) for n in CACHES}


def setUpModule():
    # These tests look at the caches of the Python emitter; the compiled
    # one keeps its own per frame (CONUI_CORE=rust runs the suite with it).
    global _USE_CORE
    _USE_CORE = Screen.use_core
    Screen.use_core = False


def tearDownModule():
    Screen.use_core = _USE_CORE


class _Modes(unittest.TestCase):
    def setUp(self):
        self._mode = Screen.color_mode
        Screen.color_mode = "truecolor"

    def tearDown(self):
        Screen.color_mode = self._mode


class TestTheCapIsHard(_Modes):
    def test_no_cache_ever_holds_more_than_the_cap(self):
        for rest in (0, 3):
            scr = Screen(20, 6)
            scr.SGR_CACHE_MAX, scr.SGR_CACHE_REST = 64, rest
            scr.carry_sgr = False               # full sequences too
            for frame in range(12):
                picture(scr, frame)
                scr.render(PAL)
                for name, n in sizes(scr).items():
                    self.assertLessEqual(n, 64, "%s, frame %d, rest %d" % (name, frame, rest))

    def test_a_full_cache_is_dropped_alone(self):
        # 64 pairs of 8 + 8 colours with a cap of 32: the pair cache fills,
        # the per-colour caches do not and keep what they hold
        scr = Screen(16, 6)
        scr.SGR_CACHE_MAX = 32
        for frame in range(3):
            for x in range(16):
                scr.put(x, 0, "abc"[frame], colour(x % 8), "winBg")        # fg changes only
                scr.put(x, 1, "abc"[frame], "text", colour(8 + x % 8))     # bg changes only
            for i in range(64):
                scr.put(i % 16, 2 + i // 16, "▀", colour((i + frame) % 8),
                        colour(8 + (i // 8 + i) % 8))
            scr.render(PAL)
            if frame == 0:
                fg, bg, fgp = scr._fg_cache, scr._bg_cache, scr._fgp_cache
                self.assertEqual(len(scr._fgbg_cache), 32)
                self.assertTrue(fg and bg and fgp)
        self.assertIs(scr._fg_cache, fg)
        self.assertIs(scr._bg_cache, bg)
        self.assertIs(scr._fgp_cache, fgp)

    def test_the_default_cap_and_rest(self):
        self.assertEqual(Screen.SGR_CACHE_MAX, 16384)
        self.assertEqual(Screen.SGR_CACHE_REST, 256)


class TestThePairCacheRests(_Modes):
    def test_after_filling_up_it_rests_then_is_tried_again(self):
        scr = Screen(20, 6)                     # 120 pairs a frame
        scr.SGR_CACHE_MAX, scr.SGR_CACHE_REST = 64, 3
        held = []
        for frame in range(7):
            picture(scr, frame)
            scr.render(PAL)
            held.append(len(scr._fgbg_cache))
        # frame 0 fills it; frames 1 to 3 rest (dropped, nothing kept);
        # frame 4 tries again and fills it; frames 5 and 6 rest
        self.assertEqual(held, [64, 0, 0, 0, 64, 0, 0])

    def test_rest_zero_fills_it_again_at_once(self):
        scr = Screen(20, 6)
        scr.SGR_CACHE_MAX, scr.SGR_CACHE_REST = 64, 0
        for frame in range(5):
            picture(scr, frame)
            scr.render(PAL)
            self.assertEqual(len(scr._fgbg_cache), 64)

    def test_a_page_of_few_pairs_gets_its_hits_back(self):
        scr = Screen(20, 6)
        scr.SGR_CACHE_MAX, scr.SGR_CACHE_REST = 64, 2
        for frame in range(2):
            picture(scr, frame)
            scr.render(PAL)
        for frame in range(6):                  # the picture is gone: 4 pairs
            for i in range(120):
                scr.put(i % 20, i // 20, "ab"[frame % 2], colour(i % 2), colour(2 + i % 4 // 2))
            scr.render(PAL)
        self.assertEqual(scr._pair_rest, 0)
        self.assertTrue(0 < len(scr._fgbg_cache) <= 8)

    def test_full_sequences_rest_the_same_way(self):
        scr = Screen(20, 6)
        scr.SGR_CACHE_MAX, scr.SGR_CACHE_REST = 64, 3
        scr.lean = False                        # a full sequence at every colour change
        held = []
        for frame in range(6):
            picture(scr, frame)
            scr.render(PAL)
            held.append(len(scr._sgr_cache))
        self.assertEqual(held, [64, 0, 0, 0, 64, 0])
        self.assertEqual(len(scr._fgbg_cache), 0)

    def test_a_new_palette_ends_the_rest(self):
        scr = Screen(20, 6)
        scr.SGR_CACHE_MAX, scr.SGR_CACHE_REST = 64, 50
        for frame in range(2):
            picture(scr, frame)
            scr.render(PAL)
        self.assertGreater(scr._pair_rest, 0)
        scr.put(0, 0, "x", "text", "winBg")
        scr.render(dict(PAL, text="#ffffff"))
        self.assertEqual(scr._pair_rest, 0)


class TestKnownColoursAreNotConvertedAgain(_Modes):
    def test_new_pairs_of_known_colours_cost_no_conversion(self):
        """16 + 16 colours in ever new pairs, with a cap far under the
        number of pairs: after the first frame no colour is converted
        again (dropping every cache together converted two per pair)."""
        scr = Screen(20, 6)
        scr.SGR_CACHE_MAX = 64
        calls = []
        real = S.resolve_color

        def counting(palette, role):
            calls.append(role)
            return real(palette, role)

        with mock.patch.object(S, "resolve_color", counting):
            for frame in range(20):
                for i in range(120):
                    scr.put(i % 20, i // 20, "ab"[frame % 2],
                            colour((i + frame) % 16), colour(16 + (i * 3 + frame * 5) % 16))
                scr.render(PAL)
                if frame == 0:
                    first = len(calls)
        self.assertLessEqual(first, 32)
        self.assertEqual(len(calls), first)


class TestTheBytesAreTheSame(unittest.TestCase):
    def frame(self, scr, rng, n):
        for i in range(scr.cols * scr.rows):
            r = rng.random()
            if r < 0.5:
                scr.put(i % scr.cols, i // scr.cols, "▀",
                        colour(rng.randrange(n)), colour(rng.randrange(n)))
            elif r < 0.8:
                scr.put(i % scr.cols, i // scr.cols, rng.choice("ab "),
                        rng.choice(("text", "accent", "border")), rng.choice(("winBg", "border")),
                        rng.choice((0, 0, BOLD, UNDERLINE, BOLD | UNDERLINE)))

    def test_every_cap_and_rest_in_every_stream(self):
        saved = Screen.color_mode
        try:
            for mode in ("truecolor", "256", "16"):
                Screen.color_mode = mode
                for stream in ("lean", "no carry", "2.14", "verbose"):
                    screens = []
                    for cap, rest in ((1 << 30, 256), (8, 0), (8, 2), (64, 256), (64, 1)):
                        scr = Screen(24, 5)
                        scr.SGR_CACHE_MAX, scr.SGR_CACHE_REST = cap, rest
                        if stream == "no carry":
                            scr.carry_sgr = False
                        elif stream == "2.14":
                            scr.wire = "2.14"
                        elif stream == "verbose":
                            scr.lean = False
                        screens.append(scr)
                    rngs = [random.Random(5) for _ in screens]
                    for step in range(14):
                        outs = []
                        for scr, rng in zip(screens, rngs):
                            self.frame(scr, rng, 300 if step % 5 else 6)
                            outs.append(scr.render(PAL))
                        for out in outs[1:]:
                            self.assertEqual(out, outs[0], "%s, %s, frame %d" % (mode, stream, step))
        finally:
            Screen.color_mode = saved


if __name__ == "__main__":
    unittest.main()
