"""
pictures.py: the Image widget, from alpha PNGs to a live GIF.

Three tabs:

* **Gallery.** Six pictures, each in its own framed ``Image``: two PNGs
  with an alpha channel (an orb with a soft halo, three translucent
  circles), an animated sprite with real transparency, a baseline JPEG, the
  animated GIF and a photo. Transparent pixels show the ``bg`` role, so a
  theme change (or the *Behind* switch) changes what shows through. The
  toolbar picks the cell ``mode`` (half blocks, quadrants, braille) and the
  ``protocol`` (cells, kitty, sixel, auto; what auto picks here is shown),
  pauses the GIF (``animate``) and sets its speed.
* **Fit.** One picture under each ``fit`` (contain, cover, stretch, none)
  and the ``align`` that places or crops it.
* **Open.** Any picture file through ``app.file_dialog``, decoded in
  ``app.run_worker`` while a spinner turns; a file the library refuses shows
  its reason in place of the picture (``Image.error``).
* **Logos.** The four product logos of ``console_ui.logo`` at 16 pixels,
  each a ``Logo`` widget with its name under it.

Assets: ``demo/assets/pngtest01.png``, ``demo/assets/giftest01.gif`` and,
under ``demo/assets/pictures/``, the two alpha PNGs (made by ``make_orb`` /
``make_glass`` here and written once by ``write_assets``) and ``sunset.jpg``
(made by ``tools/make-demo-assets.ps1``: the library has no JPEG encoder).
A missing PNG is made again in memory. The GIF takes up to a second to
decode, so the live demo decodes it in a worker and shows its first frame
meanwhile; decoded files are kept for the whole process (``demo.kit.assets``)
and so are the gallery's copies of them (``ASSETS``). The GIF's caption
counts the frames of the file that is there.

The sprite is a list of ``Bitmap`` frames built in memory and given to the
widget through ``Image.frames``: the widget plays any ``(bitmap, delay)``
list it holds, not only a GIF's.
"""
import math
import os
import threading
import time
from pathlib import Path

from console_ui import i18n, logo, termgfx
from console_ui.imagefmt import Bitmap, ImageError, encode_png, load_frames
from console_ui.widgets import Button, Label, Toggle
from console_ui.widgets_data import KeyValue
from console_ui.widgets_ext import Spinner
from console_ui.widgets_image import Image
from console_ui.widgets_layout import Flex, Grid, Segmented, Tabs

from demo.kit import assets
from demo.kit.page import DemoPage
from demo.kit.widgets import Line, Para
from demo.registry import PageInfo

__all__ = ["PicturesPage", "make_orb", "make_glass", "make_sprite", "write_assets",
           "asset", "ASSETS", "ASSET_DIR", "PICTURE_DIR", "PAGE"]

ASSET_DIR = Path(assets.ASSET_DIR)
PICTURE_DIR = ASSET_DIR / "pictures"

MODES = ("half", "quad", "braille")
PROTOCOLS = ("cells", "kitty", "sixel", "auto")
FITS = ("contain", "cover", "stretch", "none")
ALIGNS = ("center", "start", "end")
#: Roles the alpha pictures can be drawn over (the *Behind* switch).
BEHIND = ("winBg", "winBg2", "accent", "desktopBg")
#: GIF playback speeds.
SPEEDS = (0.5, 1.0, 2.0)
#: Longest side the gallery keeps of a large picture (scaling is Python).
#: A picture up to twice that is kept as it is: the widget scales every
#: frame for its own size anyway, and shrinking a whole animation first
#: costs more than it saves.
GALLERY_PX = 320


# --------------------------------------------------------------------------- #
# pictures made here
# --------------------------------------------------------------------------- #
def _clamp(v, lo=0, hi=255):
    return lo if v < lo else hi if v > hi else v


def make_orb(size=96):
    """A shaded sphere with a highlight, ringed by a soft translucent halo;
    everything else transparent."""
    px = bytearray()
    mid = (size - 1) / 2.0
    core = size * 0.34
    halo = size * 0.49
    for y in range(size):
        for x in range(size):
            dx, dy = x - mid, y - mid
            d = math.hypot(dx, dy)
            if d <= core + 1:
                # light from the upper left
                nz = math.sqrt(max(0.0, 1 - (d / core) ** 2)) if d < core else 0.0
                lx = (-dx / core * 0.5 - dy / core * 0.5 + nz * 0.7)
                shade = max(0.15, min(1.0, 0.25 + lx))
                hl = max(0.0, 1 - math.hypot(dx + core * 0.38, dy + core * 0.38) / (core * 0.35))
                r = _clamp(int(70 * shade + 230 * hl))
                g = _clamp(int(150 * shade + 200 * hl))
                b = _clamp(int(255 * shade + 120 * hl))
                a = int(255 * _clamp(core + 1 - d, 0, 1))
                if a < 255:                 # anti-aliased rim over the halo
                    a = max(a, 120)
                px += bytes((r, g, b, a))
            elif d <= halo:
                f = (d - core) / (halo - core)
                a = int(150 * (1 - f) ** 1.6)
                px += bytes((255, 120 + int(90 * f), 60, a))
            else:
                px += b"\0\0\0\0"
    return Bitmap(size, size, px)


def make_glass(w=120, h=84):
    """Three translucent discs (red, green, blue) that overlap: where they
    meet the colours add up, and the theme shows through all of them."""
    rad = h * 0.30
    centres = ((w * 0.38, h * 0.36, (255, 70, 90)), (w * 0.62, h * 0.36, (70, 230, 120)),
               (w * 0.50, h * 0.64, (80, 130, 255)))
    px = bytearray()
    for y in range(h):
        for x in range(w):
            r = g = b = 0
            a = 0.0
            for cx, cy, (cr, cg, cb) in centres:
                d = math.hypot(x - cx, y - cy)
                cov = _clamp(rad - d + 0.5, 0, 1)
                if cov:
                    r, g, b = r + cr * cov, g + cg * cov, b + cb * cov
                    a = a + (1 - a) * 0.62 * cov
            if a <= 0:
                px += b"\0\0\0\0"
            else:
                px += bytes((_clamp(int(r)), _clamp(int(g)), _clamp(int(b)), int(a * 255)))
    return Bitmap(w, h, px)


def make_sprite(size=48, frames=12):
    """A turning five-pointed star with a pulsing glow, as ``[(Bitmap,
    delay)]``: an animation with real transparency, made in memory."""
    out = []
    mid = (size - 1) / 2.0
    for k in range(frames):
        turn = 2 * math.pi * k / frames / 5
        glow = 0.5 + 0.5 * math.sin(2 * math.pi * k / frames)
        px = bytearray()
        for y in range(size):
            for x in range(size):
                dx, dy = x - mid, y - mid
                d = math.hypot(dx, dy)
                ang = math.atan2(dy, dx) - turn
                # star radius at this angle: between inner and outer points
                f = abs(((ang * 5 / (2 * math.pi)) % 1.0) - 0.5) * 2
                edge = size * (0.20 + 0.25 * f)
                if d <= edge:
                    t = d / max(1.0, edge)
                    px += bytes((255, _clamp(int(230 - 90 * t)), _clamp(int(80 - 60 * t)),
                                 int(255 * _clamp(edge - d + 0.5, 0, 1))))
                else:
                    a = max(0.0, 1 - (d - edge) / (size * 0.12)) * (0.25 + 0.45 * glow)
                    px += bytes((255, 200, 90, int(255 * a)))
        out.append((Bitmap(size, size, px), 0.08))
    return out


#: name -> (file under PICTURE_DIR, maker)
_MADE = {"orb": ("orb.png", make_orb), "glass": ("glass.png", make_glass)}


def write_assets(directory=None):
    """Write the made PNGs to ``directory`` (``PICTURE_DIR``). Returns the paths."""
    directory = Path(directory or PICTURE_DIR)
    directory.mkdir(parents=True, exist_ok=True)
    paths = []
    for _name, (fname, maker) in sorted(_MADE.items()):
        path = directory / fname
        path.write_bytes(encode_png(maker()))
        paths.append(path)
    return paths


# --------------------------------------------------------------------------- #
# loading, once per process
# --------------------------------------------------------------------------- #
#: name -> [(Bitmap, delay)], filled by ``asset``.
ASSETS = {}
_lock = threading.Lock()


def _shrunk(frames, longest=GALLERY_PX):
    """``frames`` with every bitmap more than twice ``longest`` on its
    longer side thinned to between one and two times that (the widget
    scales again for its size; this keeps that cheap). Thinned, not
    averaged: ``Bitmap.scaled`` takes a quarter of a second for one photo,
    and no cell of a terminal shows the difference."""
    out = []
    for bmp, delay in frames:
        if max(bmp.w, bmp.h) > 2 * longest:
            bmp = assets.thin(bmp, longest)
        out.append((bmp, delay))
    return out


def _source(name):
    """What ``name`` decodes from: a path, or a maker for a missing PNG."""
    if name in _MADE:
        fname, maker = _MADE[name]
        path = PICTURE_DIR / fname
        return (str(path), None) if path.is_file() else (None, maker)
    return {"jpeg": (str(PICTURE_DIR / "sunset.jpg"), None),
            "gif": (assets.GIF_PATH, None),
            "photo": (assets.PHOTO_PATH, None)}.get(name, (None, None))


def asset(name):
    """The frames of a gallery picture, decoded on first use and kept.
    ``"sprite"`` is made in memory. A file that cannot be read gives
    ``[]`` and the reason in ``ASSETS[name + ".error"]``."""
    with _lock:
        got = ASSETS.get(name)
    if got is not None:
        return got
    err = ""
    if name == "sprite":
        frames = make_sprite()
    else:
        path, maker = _source(name)
        if maker is not None:
            frames = [(maker(), 0.0)]
        else:
            frames, err = assets.frames(path)
            frames = _shrunk(frames)
    with _lock:
        ASSETS[name] = frames
        ASSETS[name + ".error"] = err
    return frames


def warm(app):
    """Decode the gallery ahead of the page's first build (a worker of a
    live app calls this after the first frame; see ``demo.home.WARM_UP``)."""
    for name in PicturesPage.GALLERY:
        asset(name)


def decode_file(worker, path):
    """Worker body for *Open*: ``(frames, error, seconds, size)``."""
    start = time.perf_counter()
    try:
        frames = load_frames(path)
        err = ""
    except ImageError as e:
        frames, err = [], str(e)
    try:
        size = os.path.getsize(path)
    except OSError:
        size = 0
    return frames, err, time.perf_counter() - start, size


def show(image, frames, error="", delay_scale=1.0):
    """Put ``frames`` into ``image``: the first through ``set_source``, all of
    them through ``frames`` (that is what makes several frames play)."""
    if not frames:
        image.set_source(None)
        image.error = error
        return
    image.set_source(frames[0][0])
    if len(frames) > 1:
        image.frames = [(bmp, delay * delay_scale) for bmp, delay in frames]


# --------------------------------------------------------------------------- #
class PicturesPage(DemoPage):
    """Gallery, fits and a file opener; see the module text."""

    title = "@demo.pictures.title"
    help = "@demo.pictures.help"
    min_size = (64, 20)
    tick_interval = 0.05

    app = None
    tabs = gallery = fit_views = opened = spinner = facts = status = gif = None
    play = speed = None

    #: Gallery picture names, in grid order.
    GALLERY = ("orb", "glass", "sprite", "jpeg", "gif", "photo")

    def content(self, app):
        self.app = app
        t = i18n.t
        self.tabs = Tabs(0, 0, 60, 18, pages=[(t("demo.pictures.tab.gallery"), [self._gallery(t)]),
                                              (t("demo.pictures.tab.fit"), [self._fit(t)]),
                                              (t("demo.pictures.tab.open"), [self._open(t)]),
                                              (t("demo.pictures.tab.logos"), [self._logos(t)])],
                         sel=self.state.get("tab", 0),
                         on_change=lambda i, a: self.state.__setitem__("tab", i))
        root = Flex(orientation="v", fill=True, children=[self.tabs])
        root.x, root.y, root.w, root.h = app.page_rect()
        root.layout()
        self.load(app, wait=False)
        return [root]

    # ---- tabs ---------------------------------------------------------------
    def _picture(self, name, t, **kw):
        img = Image(0, 0, 20, 8, frame="box", title=t("demo.pictures.pic." + name),
                    mode=MODES[self.state.get("mode", 0)],
                    protocol=PROTOCOLS[self.state.get("protocol", 0)], **kw)
        img.clock = self.app.clock
        img.name_ = name
        return img

    def _gallery(self, t):
        self.gallery = [self._picture(n, t) for n in self.GALLERY]
        behind = BEHIND[self.state.get("behind", 0)]
        for img in self.gallery[:3]:
            img.bg = behind
        self.gif = self.gallery[4]
        self.gif.animate = self.state.get("play", True)
        mode = Segmented(0, 0, [t("demo.pictures.mode." + m) for m in MODES],
                         sel=self.state.get("mode", 0), on_change=self._mode)
        proto = Segmented(0, 0, [t("demo.pictures.proto." + p) for p in PROTOCOLS],
                          sel=self.state.get("protocol", 0), on_change=self._protocol)
        behind_seg = Segmented(0, 0, [t("demo.pictures.behind." + b) for b in BEHIND],
                               sel=self.state.get("behind", 0), on_change=self._behind)
        self.play = Toggle(0, 0, on=self.gif.animate)
        self.play.tooltip = t("demo.pictures.tip.play")
        self.speed = Segmented(0, 0, ["%gx" % s for s in SPEEDS],
                               sel=self.state.get("speed", 1), on_change=self._speed)
        self.status = Line(role="textMuted", align="right", whole=True)
        self.status.set_text(t("demo.pictures.auto", proto=self.app.graphics_protocol()))
        row1 = Flex(orientation="h", gap=1, children=[
            Label(0, 0, t("demo.pictures.cells"), role="label"), mode,
            Label(0, 0, t("demo.pictures.protocol"), role="label"), proto, self.status],
            sizes=["auto", "auto", "auto", "auto", "1fr"])
        row2 = Flex(orientation="h", gap=1, children=[
            Label(0, 0, t("demo.pictures.behind"), role="label"), behind_seg,
            Label(0, 0, t("demo.pictures.gif"), role="label"), self.play, self.speed])
        pics = Grid(columns=3, rows=2, gap=(0, 1), children=list(self.gallery))
        return Grid(fill=True, columns=["1fr"], rows=[1, 1, "1fr"], children=[row1, row2, pics])

    def _fit(self, t):
        self.fit_views = []
        for fit in FITS:
            img = Image(0, 0, 20, 8, frame="box", fit=fit, align=ALIGNS[self.state.get("align", 0)],
                        title=t("demo.pictures.fit", fit=fit))
            img.clock = self.app.clock
            img.name_ = "photo"
            self.fit_views.append(img)
        align = Segmented(0, 0, [t("demo.pictures.align." + a) for a in ALIGNS],
                          sel=self.state.get("align", 0), on_change=self._align)
        bar = Flex(orientation="h", gap=1, children=[
            Label(0, 0, t("demo.pictures.align"), role="label"), align,
            Line(t("demo.pictures.fit.hint"), role="textMuted")],
            sizes=["auto", "auto", "1fr"])
        pics = Grid(columns=2, gap=(0, 1), children=list(self.fit_views),
                    variants=[(96, 0, {"columns": 4})])
        return Grid(fill=True, columns=["1fr"], rows=[1, "1fr"], children=[bar, pics])

    def _open(self, t):
        self.opened = Image(0, 0, 30, 10, frame="box", title=t("demo.pictures.open.none"))
        self.opened.clock = self.app.clock
        frames, err = self.state.get("opened", ([], ""))
        show(self.opened, frames, err)
        if self.state.get("opened_name"):
            self.opened.title = self.state["opened_name"]
        button = Button(0, 0, t("demo.pictures.open.button"), variant="primary",
                        on_activate=self.open_dialog)
        self.spinner = Spinner(0, 0, t("demo.pictures.open.busy"))
        self.facts = KeyValue(0, 0, 30, self.state.get("info") or
                             [(t("demo.pictures.kv.file"), t("demo.pictures.kv.nothing"))])
        hint = Para(t("demo.pictures.open.hint"))
        side = Flex(orientation="v", gap=1, children=[button, self.spinner, self.facts, hint],
                    sizes=[1, 1, 6, "1fr"])
        return Grid(fill=True, columns=["1fr"], rows=[9, "1fr"], gap=(1, 2),
                    children=[side, self.opened], cells=[[0, 0], [1, 0]],
                    variants=[(80, 0, {"columns": [32, "1fr"], "rows": ["1fr"],
                                       "cells": [[0, 0], [0, 1]]})])

    def _logos(self, t):
        marks = []
        for name in logo.names():
            marks.append(Flex(orientation="v", gap=1, sizes=[8, 1], children=[
                logo.Logo(0, 0, name, 16), Label(0, 0, name, role="label")]))
        row = Flex(orientation="h", gap=3, sizes=[16] * len(marks), children=marks)
        sizes = ", ".join(str(n) for n in logo.sizes(logo.names()[0]))
        hint = Line(t("demo.pictures.logos.hint", sizes=sizes), role="textMuted")
        return Grid(fill=True, columns=["1fr"], rows=[1, 10, "1fr"], gap=(1, 0),
                    children=[hint, row])

    # ---- loading ------------------------------------------------------------
    def load(self, app, wait=False):
        """Put the gallery pictures into their widgets: at once when they are
        decoded (or ``wait``), else in a worker, with the GIF's first frame
        standing in until it is through. A static app (first-frame
        snapshots, the registry test) keeps to that first frame unless
        asked; an app on a made-up clock (the tour recorder) decodes at
        once, so every recording shows the same frames."""
        missing = []
        now = wait or not getattr(app, "live", True) and not app.static
        for img in list(self.gallery) + list(self.fit_views):
            name = img.name_
            if name == "gif" and name not in ASSETS and not now:
                missing.append(img)
                first, err = assets.first_frame(assets.GIF_PATH)
                show(img, first, err or i18n.t("demo.pictures.loading"))
            else:
                self._fill(img, asset(name))
        self._caption()
        if not missing or app.static:
            return

        def done(_result, app2, imgs=missing):
            for img in imgs:
                self._fill(img, asset(img.name_))
            self._caption()

        app.run_worker(lambda worker: asset("gif"), on_done=done)

    def _fill(self, img, frames):
        speed = SPEEDS[self.state.get("speed", 1)] if img is self.gif else 1.0
        show(img, frames, ASSETS.get(img.name_ + ".error", ""), 1.0 / speed)

    def _caption(self):
        """The GIF's caption: the number of frames the file has, once it
        is decoded; no promise of frames for a file that cannot be read
        (the picture's place says why)."""
        gif = self.gif
        if gif is None:
            return
        n = len(ASSETS.get("gif") or ())
        if n > 1:
            gif.title = i18n.t("demo.pictures.pic.gif", n=n)
        elif ASSETS.get("gif.error") or assets.first_frame(assets.GIF_PATH)[1]:
            gif.title = i18n.t("demo.pictures.pic.gif.none")
        else:
            gif.title = i18n.t("demo.pictures.pic.gif.wait")

    # ---- controls -----------------------------------------------------------
    def _every(self):
        return list(self.gallery) + list(self.fit_views) + [self.opened]

    def _mode(self, idx, app):
        self.state["mode"] = idx
        for img in self._every():
            img.mode = MODES[idx]

    def _protocol(self, idx, app):
        self.state["protocol"] = idx
        for img in self._every():
            img.protocol = PROTOCOLS[idx]

    def _behind(self, idx, app):
        self.state["behind"] = idx
        for img in self.gallery[:3]:
            img.bg = BEHIND[idx]

    def _play(self, on):
        self.state["play"] = bool(on)
        self.gif.animate = bool(on)

    def _speed(self, idx, app):
        self.state["speed"] = idx
        if "gif" in ASSETS:
            self._fill(self.gif, ASSETS["gif"])
            self.gif.animate = self.state.get("play", True)

    def _align(self, idx, app):
        self.state["align"] = idx
        for img in self.fit_views:
            img.align = ALIGNS[idx]

    # ---- open a file ----------------------------------------------------------
    def open_dialog(self, app):
        """Ask for a file, then decode it in a worker."""
        start = self.state.get("open_dir") or str(ASSET_DIR)
        path = app.file_dialog(i18n.t("demo.pictures.open.title"), start=start, mode="open",
                               filters=[(i18n.t("demo.pictures.filter.pictures"),
                                         "*.png;*.jpg;*.jpeg;*.gif;*.bmp;*.ppm;*.pgm"),
                                        (i18n.t("demo.pictures.filter.any"), "*.*")])
        if path:
            self.open_path(app, path)
        return path

    def open_path(self, app, path, wait=False):
        """Decode ``path`` (in a worker unless ``wait``) and show it."""
        self.state["open_dir"] = os.path.dirname(os.path.abspath(path))
        self.spinner.active = True
        if wait:
            self._opened(decode_file(None, path), app, path)
            return
        app.run_worker(decode_file, path, on_done=lambda res, a: self._opened(res, a, path))

    def _opened(self, result, app, path):
        frames, err, secs, size = result
        t = i18n.t
        name = os.path.basename(path)
        self.state["opened"] = (frames, err)
        self.state["opened_name"] = name
        if self.spinner is not None:
            self.spinner.active = False
        info = [(t("demo.pictures.kv.file"), name),
                (t("demo.pictures.kv.bytes"), "{:,}".format(size))]
        if frames:
            bmp = frames[0][0]
            info += [(t("demo.pictures.kv.pixels"), "%d x %d" % (bmp.w, bmp.h)),
                     (t("demo.pictures.kv.frames"), str(len(frames))),
                     (t("demo.pictures.kv.alpha"), t("demo.pictures.kv." + ("no" if bmp.opaque()
                                                                           else "yes"))),
                     (t("demo.pictures.kv.decode"), "%d ms" % int(secs * 1000))]
        else:
            info += [(t("demo.pictures.kv.error"), err)]
        self.state["info"] = info
        if self.facts is not None:
            self.facts.pairs = info
            self.opened.title = name
            show(self.opened, frames, err)
            self.opened.mode = MODES[self.state.get("mode", 0)]

    def tick(self, app, now):
        if self.play is not None and self.play.on != self.state.get("play", True):
            self._play(self.play.on)          # Toggle has no callback: polled
        if self.spinner is not None and self.spinner.active:
            self.spinner.tick()


PAGE = PageInfo("pictures", order=90, title="@demo.pictures.title",
                blurb="@demo.pictures.blurb", factory=PicturesPage,
                tags=("image", "png", "jpeg", "gif", "alpha", "animation", "kitty", "sixel",
                      "braille", "fit", "file"))
