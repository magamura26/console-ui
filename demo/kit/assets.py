"""
assets.py: the demo's sample pictures, decoded once per process.

Decoding is Python and the sample animation takes from a third of a second
to over a second, so nothing here decodes the same file twice:

    from demo.kit import assets

    frames, error = assets.frames(assets.GIF_PATH)   # [(Bitmap, delay)], ''
    image = assets.gif_image(app)                    # an Image playing it
    assets.adopt_gif(image, app)                     # from tick: more frames?

``frames(path)`` keeps what it decoded per path, modification time and size,
so a file that was replaced is read again and one that was not costs a
``stat``. A file that is missing or that the library refuses gives
``([], reason)``; nothing raises.

The lab pages show the animation small, in several places at once.
``gif_frames(app)`` hands out frames thinned to about ``GIF_SIDE`` pixels a
side (slices only, well under a millisecond a frame). A live app decodes on
one of its workers and shows the first frame until that is through; a static
app keeps to the first frame (its clock stands still anyway); an app that is
neither (the tour recorder, on its made-up clock) decodes at once, so every
recording gets the same frames at the same time.
"""
import os
import threading

from console_ui.imagefmt import Bitmap, ImageError, load, load_frames
from console_ui.widgets_image import Image

__all__ = ["ASSET_DIR", "GIF_PATH", "PHOTO_PATH", "GIF_SIDE", "frames", "first_frame", "thin",
           "gif_frames", "gif_error", "adopt_gif", "gif_image", "GifImage", "forget"]

ASSET_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets")
#: The sample animation.
GIF_PATH = os.path.join(ASSET_DIR, "giftest01.gif")
#: The sample photo.
PHOTO_PATH = os.path.join(ASSET_DIR, "pngtest01.png")
#: The lab pages' frames are thinned to about this many pixels a side.
GIF_SIDE = 120

_lock = threading.Lock()
_decoded = {}       # path -> (stamp, frames, error)
_firsts = {}        # path -> (stamp, frames, error): the first frame alone
# The thinned animation of the lab pages: ``first`` (one frame, at once),
# ``frames`` (all of them, once decoded), ``worker`` (the decode under way),
# ``error`` (why there is no picture), ``stamp`` (the file they came from).
_gif = {"first": None, "frames": None, "worker": None, "error": "", "stamp": None}


def _stamp(path):
    """What tells one version of the file at ``path`` from another."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


def _read(path, loader, kept):
    path = os.fspath(path)
    stamp = _stamp(path)
    with _lock:
        got = kept.get(path)
    if got is not None and got[0] == stamp:
        return got[1], got[2]
    try:
        found, error = loader(path), ""
    except (ImageError, OSError, TypeError, ValueError) as e:
        found, error = [], str(e) or type(e).__name__
    with _lock:
        kept[path] = (stamp, found, error)
    return found, error


def frames(path):
    """``(frames, error)`` of the picture file at ``path``: every frame as
    ``[(Bitmap, delay)]`` and ``''``, or ``[]`` and the reason. Decoded on
    first use and kept until the file changes."""
    return _read(path, load_frames, _decoded)


def first_frame(path):
    """``(frames, error)`` with the first frame alone, which costs a
    fraction of the whole animation. Served from ``frames`` when that has
    run."""
    path = os.fspath(path)
    with _lock:
        got = _decoded.get(path)
    if got is not None and got[0] == _stamp(path):
        return got[1][:1], got[2]
    return _read(path, lambda p: [(load(p), 0.0)], _firsts)


def forget():
    """Drop everything decoded (tests)."""
    with _lock:
        _decoded.clear()
        _firsts.clear()
    _gif.update(first=None, frames=None, worker=None, error="", stamp=None)


def thin(bmp, side=GIF_SIDE):
    """``bmp`` at roughly ``side`` pixels: every ``n``-th pixel of every
    ``n``-th row. Slices only, so a frame costs well under a millisecond
    (``Bitmap.scaled`` averages, in Python, and takes 80 ms for the same)."""
    step = min(bmp.w, bmp.h) // max(1, int(side))
    if step < 2:
        return bmp
    w, h = bmp.w // step, bmp.h // step
    data, line = bmp.data, bmp.w * 4
    out = bytearray(w * h * 4)
    jump = step * 4
    for y in range(h):
        base = (y * step + step // 2) * line + (step // 2) * 4
        end = base - (step // 2) * 4 + w * jump
        at = y * w * 4
        for c in range(4):
            out[at + c:at + w * 4:4] = data[base + c:end:jump]
    return Bitmap(w, h, bytes(out))


# --------------------------------------------------------------------------- #
# the sample animation, small
# --------------------------------------------------------------------------- #
def _decode_all(worker=None):
    found, error = frames(GIF_PATH)
    if found:
        _gif["frames"] = [(thin(bmp), delay) for bmp, delay in found]
    else:
        _gif["error"] = error


def gif_frames(app=None):
    """``[(Bitmap, delay)]`` of the sample animation, thinned.

    Decoding all of it is done once per process: on a worker of the first
    live ``app`` that asks, at once for an app on a made-up clock (not
    static, not live). Until it is through, and always for a static app,
    the answer is the first frame alone. An unreadable file gives an empty
    list and ``gif_error()`` the reason."""
    stamp = _stamp(GIF_PATH)
    if _gif["stamp"] != stamp and _gif["worker"] is None:
        _gif.update(first=None, frames=None, error="", stamp=stamp)
    if _gif["frames"] is not None:
        return _gif["frames"]
    if _gif["first"] is None:
        found, error = first_frame(GIF_PATH)
        _gif["first"] = [(thin(bmp), delay) for bmp, delay in found]
        _gif["error"] = error
    if app is None or getattr(app, "static", False) or not _gif["first"]:
        return _gif["first"]
    if not getattr(app, "live", True):
        _decode_all()                   # a recording: the same on every run
        return _gif["frames"] if _gif["frames"] is not None else _gif["first"]
    if _gif["worker"] is None:
        _gif["worker"] = app.run_worker(_decode_all, on_error=lambda e, a: None)
    return _gif["first"]


def gif_error():
    """Why ``gif_frames`` has no picture ('' when it has one)."""
    return _gif["error"]


def adopt_gif(image, app=None):
    """Give ``image`` the frames decoded so far. Call it from a page's
    ``tick``: the picture starts to move when the worker is through. True
    when the frames changed. Without a picture the image shows the reason
    (``Image.error``)."""
    found = gif_frames(app)
    if not found:
        if image.bitmap is not None or image.error != gif_error():
            image.set_source(None)
            image.error = gif_error()
        return False
    if len(found) == len(image.frames):
        return False
    image.frames = list(found)
    image.bitmap = found[min(image.frame_index, len(found) - 1)][0]
    return True


#: The image's own default for a GIF frame without a usable delay
#: (``console_ui.widgets_image``: a delay under 0.02 s plays as 0.1 s).
_GIF_SHORT, _GIF_DEFAULT = 0.02, 0.1


class GifImage(Image):
    """An ``Image`` that keeps the cells of every frame of an animation it
    has drawn, so the second time round a frame is copied, not computed.

    The frame showing is picked from ``clock`` as ``Image`` picks it. A
    frame not seen yet at this size, fit, mode and background is drawn by
    ``Image.draw`` and its cells read back from the screen; one seen before
    is written back with ``Screen.cells``. The cells are the same either
    way. Only a plain animation in cells, without a frame, takes this path;
    anything else is ``Image.draw`` as it is.

    ``keep_frames`` False turns the copying off (``Image.draw`` on every
    frame, as before). ``keep_cells`` is the most cells kept in all."""

    keep_frames = True
    keep_cells = 400000
    #: The demo's pages tick at a rate of their own and paint the frame the
    #: clock gives them then: the picture does not ask the app for
    #: animation ticks (``Image.smooth``).
    smooth = False

    def __init__(self, *args, **kwargs):
        self._gif_t0 = None
        self._kept = (None, {})
        super().__init__(*args, **kwargs)

    def set_source(self, source):
        object.__setattr__(self, "_gif_t0", None)
        object.__setattr__(self, "_kept", (None, {}))
        return super().set_source(source)

    def _pick(self):
        """Show the frame the clock says is showing (``Image``'s rule)."""
        frames = self.frames
        now = self.clock()
        if self._gif_t0 is None:
            object.__setattr__(self, "_gif_t0", now)
        delays = [d if d >= _GIF_SHORT else _GIF_DEFAULT for _b, d in frames]
        at = (now - self._gif_t0) % sum(delays)
        index = len(delays) - 1
        for i, d in enumerate(delays):
            if at < d:
                index = i
                break
            at -= d
        if index != self.frame_index:
            self.frame_index = index
            self.bitmap = frames[index][0]

    def draw(self, scr, t, app, focused):
        if not (self.keep_frames and self.animate and len(self.frames) > 1
                and self.protocol == "cells" and self.frame == "none"
                and self.bitmap is not None and self.bitmap.w and self.bitmap.h
                and not getattr(scr, "plain", False) and hasattr(scr, "cells")):
            super().draw(scr, t, app, focused)
            return
        dx, dy, cw, ch = self.frame_inset()
        if cw < 1 or ch < 1:
            return
        self._pick()
        bg = self.bg
        back = t.get(bg, bg) if isinstance(t, dict) else bg
        key = (cw, ch, self.fit, self.align, self.mode, self.cell_aspect, self.threshold,
               bg, back)
        if self._kept[0] != key:
            object.__setattr__(self, "_kept", (key, {}))
        kept = self._kept[1]
        x0, y0 = self.x + dx, self.y + dy
        got = kept.get(self.frame_index)
        if got is not None and got[0] is self.bitmap:
            cells = scr.cells
            for r, (cs, fs, bs, ats) in enumerate(got[1]):
                cells(x0, y0 + r, cs, fs, bs, ats)
            return
        # Image.draw for the frame picked above (its own pick held off).
        object.__setattr__(self, "animate", False)
        try:
            super().draw(scr, t, app, focused)
        finally:
            object.__setattr__(self, "animate", True)
        cx0, cy0, cx1, cy1 = scr.clip_rect
        if not (cx0 <= x0 and cy0 <= y0 and x0 + cw <= cx1 and y0 + ch <= cy1):
            return                          # partly clipped: nothing to read back
        if (len(kept) + 1) * cw * ch > self.keep_cells:
            kept.clear()
        cols, chl, fgl, bgl, atl = scr.cols, scr.ch, scr.fg, scr.bg, scr.at
        rows = []
        for yy in range(y0, y0 + ch):
            a = yy * cols + x0
            e = a + cw
            rows.append((chl[a:e], fgl[a:e], bgl[a:e], atl[a:e]))
        kept[self.frame_index] = (self.bitmap, rows)


def gif_image(app, fit="cover", bg="winBg"):
    """An ``Image`` (a ``GifImage``) playing the sample animation on
    ``app.clock``."""
    image = GifImage(0, 0, 20, 10, fit=fit, bg=bg)
    image.clock = app.clock
    adopt_gif(image, app)
    return image
