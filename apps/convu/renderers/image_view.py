"""Pictures through the ConsoleUI Image widget. The hex view stays reachable."""

import threading

from console_ui import core_backend
from console_ui.bytesource import PENDING
from console_ui.imagefmt import MAX_PIXELS, ImageError, load_frames
from console_ui.widgets_image import Image

from ..core.document import SAMPLE, safe, trouble
from ..core.picture import decode_seconds
from ..core.renderer_base import BaseRenderer
from . import hex_view

#: The largest picture Image accepts is this long without compression.
MAX_BYTES = 4 * MAX_PIXELS + 65536
CHUNK = 1024 * 1024
#: Nothing can stop a decode once it runs, so refuse one that takes longer.
#: The estimate is an upper bound, see core.picture.
MAX_SECONDS = 2.0
#: Pictures up to this size are decoded in place, without a loading page.
INLINE_SECONDS = 0.1
INLINE_BYTES = 256 * 1024
#: A picture longer than SCALE_FROM is kept with its longest side at MAX_SIDE.
#: A screen of cells shows fewer pixels, and scaling a photograph on every
#: resize would stall it. Scaling in Python costs more, so it keeps less.
SCALE_FROM = 1024
MAX_SIDE = {"py": 256, "rust": 512}

# Held while a picture is read and decoded.
_decoding = threading.Lock()


class _Cancelled(Exception):
    pass


def recognized(doc):
    return doc.image is not None and doc.buffer is None


class Picture(Image):
    """Image with focus, a status row and a page to show while it loads."""

    def __init__(self, doc):
        super().__init__(0, 0, 40, 10, title=doc.name)
        # A picture takes the focus stop of the viewer it stands in for.
        self.focusable = True
        self.doc = doc
        self.loading = True
        self.pixels = doc.image.width, doc.image.height

    def show_frames(self, frames, pixels):
        """Image decodes files itself but has no setter for decoded animations."""
        self.set_source(frames[0][0])
        self.frames = frames
        self.pixels = pixels
        self.loading = False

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
        text += f"  {doc.source.size:,} bytes"
        if len(self.frames) > 1:
            text += f"  {len(self.frames)} frames"
        return text

    def draw(self, scr, t, app, focused):
        self.edge = "borderFocus" if focused else "border"
        super().draw(scr, t, app, focused)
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
            return bool(owner.set_mode("hex"))
        return False


def _check(data, size):
    """Refuse a picture that would keep the decoder busy for too long."""
    compiled = core_backend() == "rust"
    seconds = decode_seconds(data, size, compiled)
    if seconds == float("inf"):
        raise ImageError("it is damaged or built to keep the decoder busy")
    if seconds > MAX_SECONDS:
        hint = "" if compiled else ". console-ui-core decodes faster"
        raise ImageError("it takes too long to decode" + hint)
    return seconds


def _read_now(source):
    """The whole of a small file, or None while bytes are missing."""
    size = source.size
    data = source.read(0, size)
    return data if data is not PENDING and len(data) == size else None


def _decode(data, cancelled=lambda: False):
    """Return (frames, (width, height)) with every frame cut to a useful size."""
    frames = load_frames(data)
    if cancelled():
        raise _Cancelled()
    first = frames[0][0]
    pixels = first.w, first.h
    longest = max(pixels)
    if longest > SCALE_FROM:
        limit = MAX_SIDE[core_backend()]
        w, h = (max(1, side * limit // longest) for side in pixels)
        frames = [(bitmap.scaled(w, h), delay) for bitmap, delay in frames]
    return frames, pixels


class _Request:
    """A picture that waits for the decoder. It holds no thread, and no bytes
    before its turn. done(result) and failed(exception) run on the loop."""

    def __init__(self, app, source, done, failed):
        self.app, self.source = app, source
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
        while True:
            with _decoding:
                with self.lock:
                    if not self.waiting:
                        self.thread = None
                        return
                    request = self.waiting.pop()
                self.run(request)
                del request

    def run(self, request):
        try:
            if not self.read(request):
                return
            data, request.data = bytes(request.data), None
            result = _decode(data, lambda: request.cancelled)
        except _Cancelled:
            return
        except Exception as exc:  # noqa: BLE001 - reported in place of the picture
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
    """Own the pending request. The session keeps the finished picture."""

    def __init__(self, on_error):
        self.on_error = on_error
        self.request = None

    def widget(self, doc):
        return doc.picture

    def attach(self, doc, host):
        """Mount a picture or a loading page. A failure falls back to hex."""
        doc.state.mode = "image"
        if doc.picture is not None:
            return doc.picture
        doc.picture_error = ""
        doc.picture = Picture(doc)
        source = doc.source
        try:
            if doc.picture.pixels[0] * doc.picture.pixels[1] > MAX_PIXELS:
                raise ImageError(f"it has more than {MAX_PIXELS:,} pixels")
            if source.size > MAX_BYTES:
                raise ImageError(f"the file is larger than {MAX_BYTES // CHUNK} MiB")
            # The session has read as much of a supplied source in place already.
            if source.size <= (SAMPLE if doc.virtual else INLINE_BYTES):
                data = _read_now(source)
                if data is not None and _check(data, len(data)) <= INLINE_SECONDS:
                    doc.picture.show_frames(*_decode(data))
                    return doc.picture

            def done(result):
                if self.request is request:
                    self.end(source)
                    doc.picture.show_frames(*result)

            def failed(exc):
                if self.request is request:
                    self.end(source)
                    self.fail(doc, exc)

            self.request = request = _Request(host.app, source, done, failed)
            source.subscribe(request.notice)
            DECODER.submit(request)
        except Exception as exc:  # noqa: BLE001 - reported in place of the picture
            if self.request is not None:
                self.end(source)
            self.fail(doc, exc)
        return doc.widget

    def end(self, source):
        source.unsubscribe(self.request.notice)
        DECODER.cancel(self.request)
        self.request = None

    def fail(self, doc, exc):
        doc.picture = None
        doc.picture_error = "Picture not shown. " + (safe(exc) or type(exc).__name__)
        if doc.state.mode == "image":
            if not doc.view.hex:
                hex_view.toggle(doc)
            doc.state.mode = "hex"
        doc.view.message = doc.picture_error
        self.on_error(doc, doc.picture_error)

    def release(self, doc):
        """Drop an unfinished request. A finished picture stays with the session."""
        if self.request is not None:
            self.end(doc.source)
        if doc.picture is not None and doc.picture.loading:
            doc.picture = None
