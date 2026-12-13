"""Pure text effect functions. Progress ``p`` is in [0.0, 1.0]."""
import time

from . import _lazy

GLYPHS = "abcdefghijklmnopqrstuvwxyz#$%&*+=?0123456789"


def _resolved(text, p):
    p = min(1.0, max(0.0, p))
    return round(p * len(text))


def wipe(text: str, p: float) -> str:
    """Reveal ``text`` left to right; unrevealed cells are spaces."""
    n = _resolved(text, p)
    return text[:n] + " " * (len(text) - n)


def scramble(text: str, p: float, rng: "random.Random") -> str:
    """Resolve ``text`` left to right; unresolved non-space cells are random glyphs."""
    n = _resolved(text, p)
    tail = "".join(c if c == " " else rng.choice(GLYPHS) for c in text[n:])
    return text[:n] + tail


def _clamp(v, lo, hi):
    return max(lo, min(hi, v))


def converge(text: str, p: float, rng: "random.Random", cols: int, rows: int,
             y: int) -> list:
    """Moving glyphs flying from random cells toward ``(i, y)``.

    Returns ``(x, y, ch)`` for non-space cells only, and nothing once
    ``p >= 0.85`` (the caller draws the resolved text).
    """
    p = min(1.0, max(0.0, p))
    starts = [(rng.randrange(cols), rng.randrange(rows), rng.choice(GLYPHS))
              for c in text if c != " "]
    if p >= 0.85:
        return []
    e = 1.0 - (1.0 - p) ** 3
    out = []
    k = 0
    for i, c in enumerate(text):
        if c == " ":
            continue
        sx, sy, ch = starts[k]
        k += 1
        x = _clamp(round(sx + (i - sx) * e), 0, cols - 1)
        yy = _clamp(round(sy + (y - sy) * e), 0, rows - 1)
        out.append((x, yy, ch))
    return out


def sand(text: str, p: float, rng: "random.Random", cols: int, rows: int,
         y: int) -> list:
    """Glyphs falling one row per tick onto row ``y``.

    Each particle starts 2-8 rows above ``y`` (clamped to 0) and is emitted
    only while still above ``y``; ``p`` maps to the number of ticks fallen.
    Returns ``[]`` at ``p >= 1.0``.
    """
    p = min(1.0, max(0.0, p))
    out = []
    for i, c in enumerate(text):
        if c == " ":
            continue
        start = max(0, y - rng.randint(2, 8))
        ch = rng.choice(GLYPHS)
        row = start + int(p * (y - start))
        if p < 1.0 and row < y and 0 <= i < cols and 0 <= row < rows:
            out.append((i, row, ch))
    return out


_EFFECTS = ("wipe", "scramble", "converge", "sand")


class Reveal:
    """Tracks running reveal effects by key against an injected clock."""

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._rows = {}  # key -> (effect, start, duration, seed)

    def start(self, key, effect: str, duration: float, seed=None) -> None:
        """Begin ``effect`` for ``key``; ``seed`` defaults to a random int."""
        if effect not in _EFFECTS:
            raise ValueError(f"unknown effect: {effect!r}")
        if seed is None:
            import random
            seed = random.randrange(2 ** 31)
        self._rows[key] = (effect, self._clock(), duration, seed)

    def progress(self, key):
        """Return p in [0, 1), or ``None`` if absent or done (entry dropped)."""
        row = self._rows.get(key)
        if row is None:
            return None
        _effect, start, duration, _seed = row
        p = (self._clock() - start) / duration if duration > 0 else 1.0
        if p >= 1.0:
            del self._rows[key]
            return None
        return max(0.0, p)

    def seed(self, key):
        """Seed recorded at ``start`` for ``key``, or ``None`` if absent."""
        row = self._rows.get(key)
        return None if row is None else row[3]

    def active(self) -> bool:
        return bool(self._rows)

    def finish_all(self) -> None:
        self._rows.clear()

    def clear(self) -> None:
        self._rows.clear()


# ``random`` loads on first use (see ``_lazy``).
_lazy.install(globals(), {"random": ("random", None)})
