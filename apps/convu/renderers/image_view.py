"""Pictures through the ConsoleUI Image widget. The hex view stays reachable."""

import threading
import time

from console_ui import core_backend
from console_ui.bytesource import PENDING
from console_ui.imagefmt import (
    MAX_PIXELS,
    Drawing,
    ImageError,
    decode_svg,
    is_svg,
    load_frames,
    svg_missing,
)
from console_ui.keyboard import MOD_CTRL
from console_ui.widgets_image import Image

from ..core import settings
from ..core.document import SAMPLE, safe, trouble
from ..core.picture import decode_seconds
from ..core.renderer_base import BaseRenderer
from . import hex_view

#: The largest picture Image accepts is this long without compression.
MAX_BYTES = 4 * MAX_PIXELS + 65536
CHUNK = 1024 * 1024
#: Refuse a picture that would take longer. The estimate of core.picture finds
#: most of them unread, and a file that fools it is stopped at the deadline.
MAX_SECONDS = 2.0
#: How often an SVG is given that time again while the process that draws it has
#: not come up. The library gives up a start after 20 seconds.
START_TRIES = 10
#: Pictures up to this size are decoded in place, without a loading page. One
#: that is not done by twice the time starts again beside the loop.
INLINE_SECONDS = 0.1
INLINE_BYTES = 256 * 1024
#: A picture longer than SCALE_FROM is kept with its longest side at MAX_SIDE.
#: A screen of cells shows fewer pixels, and scaling a photograph on every
#: resize would stall it. Scaling in Python costs more, so it keeps less.
SCALE_FROM = 1024
MAX_SIDE = {"py": 256, "rust": 512}
#: The same where the terminal draws the pixels. A full screen has about 2000.
SHARP_SIDE = {"py": 768, "rust": 2048}
#: A zoom over 100 % shows more pixels of a part. While it lasts copies 2, 4 and
#: so on up to this many times as long are kept beside the picture, as far as
#: the file has the pixels. Each step then scales one that is not much too large.
CLOSER = 4

#: The keys of a picture without a host that binds the commands: zoom_picture()
#: with a step, or pan_picture() with parts of the window.
ZOOM_KEYS = {"+": 1, "=": 1, "-": -1, "0": 0}
PAN_KEYS = {
    "UP": (0, -0.1),
    "DOWN": (0, 0.1),
    "LEFT": (-0.1, 0),
    "RIGHT": (0.1, 0),
    "PGUP": (0, -1),
    "PGDN": (0, 1),
    "HOME": (-1, 0),
    "END": (1, 0),
}

#: The names of settings.PICTURE_MODES, in the order in which the key steps.
MODES = {
    "half": "half blocks",
    "quad": "quadrants",
    "braille": "braille",
    "sixel": "sixel",
    "kitty": "kitty",
}
#: The modes in which the terminal draws. They are there where it answered that
#: it can (App.graphics_found).
PIXELS = ("sixel", "kitty")

# Held while a picture is read and decoded.
_decoding = threading.Lock()


class _Cancelled(Exception):
    pass


def recognized(doc):
    return doc.image is not None and doc.buffer is None


def has_source(doc):
    """Is the picture a text that can be read, an SVG?"""
    return doc.image is not None and doc.image.format == "SVG" and not doc.binary


def _engines(app):
    found = getattr(app, "graphics_found", None)
    return found.engines if found is not None else ()


def offered(app):
    """The names of MODES that can be used in this terminal."""
    engines = _engines(app)
    return tuple(mode for mode in MODES if mode not in PIXELS or mode in engines)


def fitting(app, wanted, moving=False):
    """The mode a picture is drawn in: wanted where the terminal has it, else
    the best one there is. With None, when nothing was chosen, that is what the
    terminal draws, and half blocks without it or for a moving picture, which
    would stand still.
    """
    if wanted in offered(app):
        return wanted
    best = next((mode for mode in _engines(app) if mode in PIXELS), None)
    if wanted is None:
        return best if best and not moving else "half"
    return best or "quad"


class Picture(Image):
    """Image with focus, a status row and a page to show while it loads."""

    def __init__(self, doc, choice="half", still=False, wanted=None):
        super().__init__(0, 0, 40, 10, title=doc.name)
        #: Does an animation stand on its first frame in every mode?
        self.still = still
        # A picture takes the focus stop of the viewer it stands in for.
        self.focusable = True
        self.doc = doc
        self.loading = True
        self.pixels = doc.image.width, doc.image.height
        #: Was the picture decoded for a mode in which the terminal draws?
        self.sharp = False
        #: The mode that was asked for, or None. fitting() makes choice of it.
        self.wanted = wanted
        #: Larger copies, the smallest first, each a list of all frames, while the
        #: zoom needs them, and why there are none although it does.
        self.detail = None
        self.refused = ""
        self._grab = None
        self.choose(choice)

    def choose(self, choice):
        """Draw in one of MODES."""
        self.choice = choice
        self.show_detail(None)
        drawn = choice in PIXELS
        # Image draws with cells under a menu or dialog, then in half blocks.
        self.mode = "half" if drawn else choice
        self.protocol = choice if drawn else "cells"
        # Every frame would be a new picture to encode and to send, several
        # times a second, so an animation stands still on its first frame.
        self.animate = not drawn and not self.still
        if drawn and self.bitmap is not None:
            self.frame_index = 0
            self.bitmap = self.frames[0][0]

    def show_frames(self, frames, pixels):
        """Image decodes files itself but has no setter for decoded animations."""
        self.set_source(frames[0][0])
        self.frames = frames
        self.pixels = pixels
        self.loading = False

    def too_small(self):
        """Is more of the picture needed than was kept for cells?"""
        return (
            self.choice in PIXELS
            and not self.loading
            and not self.sharp
            and max(self.pixels) > SCALE_FROM
            and not isinstance(self.bitmap, Drawing)
        )

    def show_detail(self, copies, refused=""):
        """Draw a zoomed picture from these larger copies, or without them."""
        self.detail, self.refused = copies, refused
        self._detail += 1

    def picture_at(self, w, h):
        """See Image: from here every engine takes the pixels it shows."""
        best = self.bitmap
        for frames in self.detail or ():
            if best.w >= w and best.h >= h:
                break
            best = frames[min(self.frame_index, len(frames) - 1)]
        if self.bitmap.slow:
            return best  # finer() asks for another one beside the loop
        return best.at(w, h, deadline=time.monotonic() + self.draw_seconds)

    def finer(self):
        """The size in pixels of the whole picture at this zoom when the file
        has more pixels for it than were kept, else None. A vector picture has
        them at every zoom, and is asked for when it is too slow to be drawn
        with the frame."""
        room = self._room()
        drawn = isinstance(self.bitmap, Drawing)
        if self.loading or self.refused or room is None:
            return None
        if not self.bitmap.slow if drawn else self.zoom <= 100 or self.detail:
            return None
        if self.protocol == "cells":
            cell = [pixels // cells for pixels, cells in zip(self.pixel_size(), room)]
        else:
            cell = self._cell_pixels()
        size = tuple(int(full * side) for full, side in zip(self._full(*room), cell))
        kept = self.bitmap.w, self.bitmap.h
        if drawn:
            best = self.detail[-1][0] if self.detail else self.bitmap
            scale = max(s / k for s, k in zip(size, kept))
            most = (MAX_PIXELS / (kept[0] * kept[1])) ** 0.5
            size = tuple(max(1, int(k * min(scale, most))) for k in kept)
            return size if max(size) > max(best.w, best.h) + 1 else None
        if all(s <= k or p <= k for s, k, p in zip(size, kept, self.pixels)):
            return None
        return size

    def zoom_to(self, percent, at=None):
        changed = super().zoom_to(percent, at)
        if changed and self.zoom <= 100:
            self.show_detail(None)
        return changed

    def load_again(self):
        """Show the loading page. The frames stay, in case that fails."""
        self.bitmap = None
        self.loading = True

    def frame_inset(self):
        dx, dy, w, h = super().frame_inset()
        if self.frame == "none" and getattr(self.doc.owner, "workspace", None):
            # A workspace lets its viewers paint their scrollbar over the tab
            # border. A picture has none, so leave that column alone.
            w -= 1
        return dx, dy, w, h - 1 if h > 1 else h

    def draw_frame(self, scr, title=None, fg=None, *args, **kwargs):
        super().draw_frame(scr, title, fg or self.edge, *args, **kwargs)

    edge = "border"

    def status_text(self):
        doc = self.doc
        width, height = self.pixels
        text = doc.image.format
        if width and height:
            text += f"  {width:,} x {height:,}"
        text += f"  {MODES[self.choice]}"
        if self.zoom != 100:
            text += f"  {self.zoom} %"
            if self.refused:
                text += " of a smaller copy"
        if self.bitmap is not None and self.bitmap.note:
            text += "  " + self.bitmap.note
        size = f"  {doc.source.size:,} bytes"
        frames = f"{len(self.frames)} frames" if len(self.frames) > 1 else ""
        if frames and (self.still or self.choice in PIXELS):
            frames = "first of " + frames
        return text + size + ("  " + frames if frames else "")

    def draw(self, scr, t, app, focused):
        owner = self.doc.owner
        if owner is not None and not self.loading:
            owner.images.follow(self.doc, owner.host)
        self.edge = "borderFocus" if focused else "border"
        super().draw(scr, t, app, focused)
        if owner is not None and self.finer():
            owner.images.sharpen(self.doc, owner.host)
        dx, dy, w, h = self.frame_inset()
        if w < 1 or h < 1:
            return
        x, y = self.x + dx, self.y + dy
        if self.loading:
            scr.text(x, y, "Loading picture…", "textDim", self.bg, clip=w)
        if h < super().frame_inset()[3]:
            scr.fill(x, y + h, w, 1, " ", "textDim", self.bg)
            scr.text(x, y + h, self.status_text(), "textDim", self.bg, clip=w, ellipsis=True)

    def on_key(self, key, app):
        # Hosts that bind the commands get here first through their actions.
        owner = self.doc.owner
        if key in ("h", "F4") and owner is not None:
            return bool(owner.set_mode("source" if has_source(self.doc) else "hex"))
        if key == "p" and owner is not None:
            return owner.next_picture_mode()
        if key in ZOOM_KEYS and owner is not None:
            return owner.zoom_picture(ZOOM_KEYS[key])
        if key in PAN_KEYS and owner is not None:
            return owner.pan_picture(*PAN_KEYS[key])
        return False

    def on_wheel(self, d, app):
        """Ctrl and the wheel zoom about the pointer."""
        owner = self.doc.owner
        if owner is None or not getattr(app, "mouse_mods", 0) & MOD_CTRL:
            return False
        dx, dy, w, h = self.frame_inset()
        x, y = getattr(app, "mouse_at", None) or (-1, -1)
        x, y = x - self.x - dx, y - self.y - dy
        inside = 0 <= x < w and 0 <= y < h
        return owner.zoom_picture(-1 if d > 0 else 1, (x, y) if inside else None)

    def on_click(self, app, lx, ly, btn=0):
        self._grab = (lx, ly) if not btn else None

    def on_drag(self, app, lx, ly):
        """The picture goes with the pointer."""
        owner = self.doc.owner
        if self._grab is not None and owner is not None and owner.can_zoom():
            x, y = self._grab
            self._grab = lx, ly
            if self.pan(x - lx, y - ly):
                app.invalidate()

    def on_release(self, app, lx, ly):
        self._grab = None


def _too_long():
    hint = "" if core_backend() == "rust" else ". console-ui-core decodes faster"
    return ImageError("it takes too long to decode" + hint)


def _check(data, size):
    """Refuse a picture that would keep the decoder busy for too long."""
    seconds = decode_seconds(data, size, core_backend() == "rust")
    if seconds == float("inf"):
        raise ImageError("it is damaged or built to keep the decoder busy")
    if seconds > MAX_SECONDS:
        raise _too_long()
    return seconds


def _read_now(source):
    """The whole of a small file, or None while bytes are missing."""
    size = source.size
    data = source.read(0, size)
    return data if data is not PENDING and len(data) == size else None


def _decode(data, cancelled=lambda: False, seconds=None, sharp=False, detail=None):
    """Return (frames, (width, height)) with every frame cut to a useful size.

    With sharp the first frame keeps more, for a terminal that draws pixels.
    With detail, the size of the whole picture at a zoom, the first of the two is
    a list of larger copies, as Picture.detail has them, with sharp of the first
    frame only. The size does not matter to a format of pixels. One that is drawn
    (a vector picture) is to be drawn at that size, as the only copy.
    Raises ImageError when that is not done after seconds, MAX_SECONDS if None.
    Without seconds a first frame that takes too long is kept as for cells.
    """
    deadline = time.monotonic() + (MAX_SECONDS if seconds is None else seconds)
    try:
        return _decode_until(data, cancelled, deadline, sharp, seconds is None, detail)
    except ImageError:
        if time.monotonic() < deadline or is_svg(data):
            raise
        raise _too_long() from None


def _decode_until(data, cancelled, deadline, sharp, last, detail=None):
    if is_svg(data):
        box = detail or (MAX_SIDE[core_backend()],) * 2
        seconds = deadline - time.monotonic()
        for left in reversed(range(START_TRIES)):
            try:
                drawing = decode_svg(data, deadline=deadline, size=box)
                break
            except ImageError as error:
                # The start of the helper process does not count as the file's.
                if not error.starting or not left:
                    raise
            if cancelled():
                raise _Cancelled()
            deadline = time.monotonic() + seconds
        pixels = tuple(max(1, round(side)) for side in drawing.own)
        return [[drawing]] if detail else [(drawing, 0.0)], pixels
    frames = load_frames(data, deadline=deadline)
    if cancelled():
        raise _Cancelled()
    first = frames[0][0]
    pixels = first.w, first.h
    longest = max(pixels)

    def cut(bitmap, limit):
        if max(bitmap.w, bitmap.h) <= limit:
            return bitmap
        if cancelled():
            raise _Cancelled()
        w, h = (max(1, side * limit // longest) for side in pixels)
        return bitmap.scaled(w, h, deadline=deadline)

    if detail:
        side = (SHARP_SIDE if sharp else MAX_SIDE)[core_backend()]
        bitmaps = [bitmap for bitmap, _delay in frames[: 1 if sharp else None]]
        share = min(1.0, CLOSER * side / longest)
        if len(bitmaps) * int(first.w * share) * int(first.h * share) > MAX_PIXELS:
            raise ImageError("its frames are too large to keep")
        copies, times = [], CLOSER
        while times > 1:
            if longest > times // 2 * side:  # else the next one has it all
                bitmaps = [cut(bitmap, times * side) for bitmap in bitmaps]
                copies.insert(0, bitmaps)
            times //= 2
        return copies, pixels
    if longest > SCALE_FROM:
        limit = MAX_SIDE[core_backend()]
        frames = [(cut(bitmap, limit), delay) for bitmap, delay in frames]
        if sharp:
            if cancelled():
                raise _Cancelled()
            try:
                frames[0] = cut(first, SHARP_SIDE[core_backend()]), frames[0][1]
            except ImageError:
                if not last:
                    raise
    return frames, pixels


class _Request:
    """A picture that waits for the decoder. It holds no thread, and no bytes
    before its turn. done(result) and failed(exception) run on the loop."""

    def __init__(self, app, source, done, failed, sharp=False, detail=None):
        self.app, self.source, self.sharp, self.detail = app, source, sharp, detail
        self.done, self.failed = done, failed
        self.size = source.size
        self.data = bytearray()
        self.cancelled = self.parked = self.noticed = False
        self.finished = threading.Event()

    def notice(self, source, what):
        DECODER.wake(self)


class _Decoder:
    """One decode at a time in the whole process, the newest request first.

    A pane has one request at most and cancels it when it changes its document,
    so a fast walk through a folder of photographs leaves one running decode
    and one waiting request. Requests of other panes wait for their turn.
    """

    def __init__(self):
        self.lock = threading.Lock()
        self.waiting = []
        self.thread = None

    def submit(self, request):
        with self.lock:
            self.queue(request)

    def queue(self, request):
        self.waiting.append(request)
        if self.thread is None:
            thread = threading.Thread(target=self.loop, name="convu-picture", daemon=True)
            try:
                thread.start()
            except RuntimeError:
                self.waiting.remove(request)
                raise
            self.thread = thread

    def wake(self, request):
        """The source has news. Go on with a request that waits for bytes."""
        with self.lock:
            request.noticed = True
            if request.parked and not request.cancelled:
                request.parked = False
                self.queue(request)

    def cancel(self, request):
        with self.lock:
            request.cancelled = True
            if request in self.waiting:
                self.waiting.remove(request)

    def loop(self):
        try:
            while True:
                with _decoding:
                    with self.lock:
                        if not self.waiting:
                            self.thread = None
                            return
                        request = self.waiting.pop()
                    self.run(request)
                    del request
        finally:
            # However it ended: the next request starts another one.
            with self.lock:
                if self.thread is threading.current_thread():
                    self.thread = None

    def run(self, request):
        try:
            if not self.read(request):
                return
            data, request.data = bytes(request.data), None
            result = _decode(
                data, lambda: request.cancelled, sharp=request.sharp, detail=request.detail
            )
        except _Cancelled:
            return
        except BaseException as exc:  # noqa: BLE001 - reported in place of the picture
            # A panic in compiled code is no Exception. Nothing else gets here
            # that is none: a thread is not interrupted from the keyboard.
            answer = request.failed, exc
        else:
            answer = request.done, result
        request.data = None
        try:
            if not request.cancelled:
                request.app.post(*answer)
        except Exception:  # noqa: BLE001 - the program ended, others may still wait
            pass
        request.finished.set()

    def read(self, request):
        """Read on. False when bytes are missing, then wake() queues it again."""
        source, data, size = request.source, request.data, request.size
        step = max(1, min(CHUNK, source.max_read))
        while len(data) < size:
            with self.lock:
                request.noticed = False
            if request.cancelled:
                raise _Cancelled()
            if source.size != size:
                raise ImageError("the file changed while it was read")
            chunk = source.read(len(data), min(step, size - len(data)))
            if chunk is PENDING:
                reason = trouble(source)
                if reason:
                    raise ImageError(reason)
                with self.lock:
                    if not request.noticed:
                        request.parked = True
                        return False
                continue
            if not chunk:
                raise ImageError(trouble(source) or "the file changed while it was read")
            first = not data
            data += chunk
            if first and len(data) < size:
                _check(bytes(data), size)
        _check(bytes(data), size)
        return True


DECODER = _Decoder()


class ImageRenderer(BaseRenderer):
    """Own the pending request. The session keeps the finished picture.

    mode is one of MODES in the place of the saved one, for pictures that
    stand still.
    """

    def __init__(self, on_error, mode=None):
        self.on_error = on_error
        self.mode = mode
        self.request = None

    def widget(self, doc):
        return doc.picture

    def attach(self, doc, host):
        """Mount a picture or a loading page. A failure falls back to hex, or
        to the text of an SVG."""
        doc.state.mode = "image"
        if doc.picture is not None:
            return doc.picture
        doc.picture_error = ""
        wanted = self.mode or settings.saved_picture_mode()
        mode = fitting(host.app, wanted, doc.image.format == "GIF")
        doc.picture = Picture(doc, mode, still=self.mode is not None, wanted=wanted)
        self.load(doc, host)
        return doc.widget

    def follow(self, doc, host):
        """Draw in the mode that fits now. A picture opened before the program
        runs is made ready before the terminal said what it can draw."""
        mode = fitting(host.app, doc.picture.wanted, doc.image.format == "GIF")
        if mode != doc.picture.choice:
            self.choose(doc, host, mode)

    def choose(self, doc, host, mode):
        """Draw the picture in another mode, decoded again when too little of
        it was kept."""
        doc.picture.choose(mode)
        if doc.picture.too_small():
            doc.picture.load_again()
            self.load(doc, host)

    def load(self, doc, host):
        """Decode in place or beside the loop."""
        source = doc.source
        sharp = doc.picture.choice in PIXELS
        if self.request is not None:
            self.end(source)  # it was for the zoom of the mode before

        def show(result):
            doc.picture.sharp = sharp
            doc.picture.show_frames(*result)

        try:
            if doc.picture.pixels[0] * doc.picture.pixels[1] > MAX_PIXELS:
                raise ImageError(f"it has more than {MAX_PIXELS:,} pixels")
            if source.size > MAX_BYTES:
                raise ImageError(f"the file is larger than {MAX_BYTES // CHUNK} MiB")
            # The session has read as much of a supplied source in place already.
            if source.size <= (SAMPLE if doc.virtual else INLINE_BYTES):
                data = _read_now(source)
                if data is not None and is_svg(data):
                    # Never in place: the process that draws it may have to
                    # start first, and to read the fonts of the system.
                    reason = svg_missing()
                    if reason:
                        raise ImageError(reason)
                elif data is not None and _check(data, len(data)) <= INLINE_SECONDS:
                    deadline = time.monotonic() + 2 * INLINE_SECONDS
                    try:
                        result = _decode(data, seconds=2 * INLINE_SECONDS, sharp=sharp)
                    except ImageError:
                        if time.monotonic() < deadline:
                            raise
                    else:
                        show(result)
                        return

            def done(result):
                if self.request is request:
                    self.end(source)
                    show(result)
                    # The mode may have changed while it was decoded.
                    self.choose(doc, host, doc.picture.choice)

            def failed(exc):
                if self.request is request:
                    self.end(source)
                    self.fail(doc, exc)

            self.request = request = _Request(host.app, source, done, failed, sharp)
            source.subscribe(request.notice)
            DECODER.submit(request)
        except Exception as exc:  # noqa: BLE001 - reported in place of the picture
            if self.request is not None:
                self.end(source)
            self.fail(doc, exc)

    def sharpen(self, doc, host):
        """Decode once more for a zoom, beside the loop. The picture is drawn
        from what was kept until that is done, or when it cannot be done."""
        if self.request is not None:
            return
        source, picture = doc.source, doc.picture
        request = None

        def refuse(exc):
            picture.show_detail(None, safe(exc) or type(exc).__name__)

        def done(result):
            if self.request is request:
                self.end(source)
                if picture.zoom > 100 or picture.bitmap.slow:
                    picture.show_detail(result[0])
                else:  # it can be drawn with the frame again
                    picture.show_detail(None)
                host.app.invalidate()

        def failed(exc):
            if self.request is request:
                self.end(source)
                refuse(exc)
                host.app.invalidate()

        try:
            self.request = request = _Request(
                host.app, source, done, failed, picture.choice in PIXELS, picture.finer()
            )
            source.subscribe(request.notice)
            DECODER.submit(request)
        except Exception as exc:  # noqa: BLE001 - the picture is there without it
            if self.request is not None:
                self.end(source)
            refuse(exc)

    def end(self, source):
        source.unsubscribe(self.request.notice)
        DECODER.cancel(self.request)
        self.request = None

    def fail(self, doc, exc):
        reason = safe(exc) or type(exc).__name__
        if doc.picture.frames:
            # It was decoded once. Go on with what was kept then.
            doc.picture.sharp = True
            doc.picture.show_frames(doc.picture.frames, doc.picture.pixels)
            self.on_error(doc, "Picture not decoded again. " + reason)
            return
        doc.picture = None
        doc.picture_error = "Picture not shown. " + reason
        text = has_source(doc)
        if doc.state.mode == "image":
            if doc.view.hex == text:
                hex_view.toggle(doc)
            doc.state.mode = "source" if text else "hex"
        doc.view.message = doc.picture_error
        # The text of an SVG is worth reading, so its last row says it alone.
        self.on_error(doc, "" if text else doc.picture_error)

    def release(self, doc):
        """Drop an unfinished request. A finished picture stays with the session."""
        if self.request is not None:
            self.end(doc.source)
        if doc.picture is not None and doc.picture.loading:
            doc.picture = None
