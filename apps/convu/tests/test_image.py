import struct
import threading
import time
import zlib
from unittest import mock

import pytest
from console_ui import core_backend
from console_ui.app import App
from console_ui.bytesource import BlockSource, BytesSource
from console_ui.testing import Harness

from apps.convu.app import ViewerApp
from apps.convu.core.document import DocumentModel
from apps.convu.core.picture import MAX_BLOCKS, decode_seconds, probe
from apps.convu.embed import DocumentHost, DocumentPane, DocumentSession, DocumentWorkspace
from apps.convu.properties import PropertiesBox
from apps.convu.renderers import image_view
from apps.convu.tests import pictures

FILES = {
    "PNG": (pictures.png(), 6, 4),
    "BMP": (pictures.bmp(), 2, 2),
    "PPM": (pictures.ppm(), 2, 2),
    "PGM": (pictures.pgm(), 2, 2),
    "GIF": (pictures.gif(), 1, 1),
    "JPEG": (pictures.jpeg(), 8, 8),
}


def mounted(data, name="picture", features=("viewer",), notify=None):
    app = App()
    doc = DocumentSession.from_source(BytesSource(data), name, owns_source=True)
    pane = app.add(DocumentPane(doc, DocumentHost(app, notify=notify), features))
    pane.w, pane.h = 40, 12
    pane.layout()
    return app, pane, doc


def wait(harness, pane):
    if pane.images.request:
        pane.images.request.finished.wait(10)
    frame = harness.key()
    assert pane.images.request is None
    return frame


@pytest.mark.parametrize("kind", FILES)
def test_formats(kind):
    data, width, height = FILES[kind]
    app, pane, doc = mounted(data)
    assert doc.image == (kind, width, height)
    frame = wait(Harness(app), pane)
    assert doc.state.mode == "image" and doc.widget is doc.picture is pane.body[0]
    assert doc.picture.bitmap.w == width and not doc.picture.error
    assert f"{kind}  {width} x {height}" in frame.text()
    assert pane.dispose() and doc.picture is None


def test_hex_and_back():
    app, pane, doc = mounted(pictures.png())
    harness = Harness(app)
    assert app.focused() is doc.picture
    assert pane.invoke("hex") and doc.state.mode == "hex"
    assert "89 50 4E 47" in harness.key().text()
    assert app.focused() is doc.view
    assert pane.invoke("hex") and doc.state.mode == "image"
    assert pane.invoke("source") and not doc.view.hex and doc.widget is doc.view
    assert pane.invoke("image") and doc.widget is doc.picture
    # Without any bound command the widget itself still reaches hex.
    harness.key("F4")
    assert doc.state.mode == "hex"
    pane.dispose()


def _broken():
    png = pictures.png()
    huge = png[:16] + (9000).to_bytes(4, "big") * 2 + png[24:]
    return {
        "truncated": png[:40],
        "checksum": png[:45] + b"\0\0" + png[47:],
        "huge": huge,
        "progressive": pictures.jpeg().replace(b"\xff\xc0", b"\xff\xc2"),
        "gif": b"GIF89a" + b"\0" * 30,
        "escape": b"\x89PNG\r\n\x1a\n" + b"\0\0\0\x05\x1b[2J" + b"\x07" * 30,
    }


@pytest.mark.parametrize("name", _broken())
def test_broken_picture_shows_hex_and_the_reason(name):
    events = []
    app, pane, doc = mounted(_broken()[name], notify=events.append)
    frame = wait(Harness(app, (100, 14)), pane)
    assert doc.state.mode == "hex" and doc.view.hex and pane.body[0] is doc.view
    assert doc.view.message.startswith("Picture not shown. ")
    assert "\x1b" not in frame.text() + doc.view.message
    pane.w = 100
    pane.layout()
    assert "Picture not shown" in Harness(app, (100, 14)).frame().text()
    assert [e.kind for e in events].count("error") == 1
    # The menu entry may try again and fails the same way.
    pane.invoke("image")
    wait(Harness(app), pane)
    assert doc.state.mode == "hex"
    pane.dispose()


def test_large_picture_loads_beside_the_loop(monkeypatch):
    monkeypatch.setattr(image_view, "INLINE_SECONDS", 0)
    monkeypatch.setattr(image_view, "SCALE_FROM", 5)
    monkeypatch.setattr(image_view, "MAX_SIDE", {"py": 2, "rust": 2})
    with image_view._decoding:
        app, pane, doc = mounted(pictures.png())
        assert "Loading picture" in Harness(app).key().text()
        request = pane.images.request
        pane.detach()
    assert request.cancelled and doc.picture is None and not image_view.DECODER.waiting
    pane.attach()
    frame = wait(Harness(app), pane)
    assert doc.picture.bitmap.w == 2 and "PNG  6 x 4" in frame.text()
    pane.dispose()


def test_animation_plays():
    app, pane, doc = mounted(pictures.gif(3))
    wait(Harness(app), pane)
    assert len(doc.picture.frames) == 3 and doc.picture.animating
    pane.dispose()


def test_file_size_limit(monkeypatch):
    monkeypatch.setattr(image_view, "MAX_BYTES", 20)
    app, pane, doc = mounted(pictures.png())
    assert doc.state.mode == "hex" and "file is larger" in doc.view.message
    pane.dispose()


NOTES = (
    b"P5 2 3 4 is the plan for the week, see below\n",
    b"P5 2 2 0\nabcd",
    b"P5 2 2 70000\nabcdabcd",
    b"P6 1 1 255\nabcd",
)


def test_text_that_begins_like_a_picture_stays_text():
    for data in (b"P5 10 20 30 items", b"BMW and others, all of them", b"GIF87", b"P6\n" * 900, *NOTES):
        doc = DocumentModel("test.txt", BytesSource(data))
        assert doc.image is None and not doc.binary and doc.state.mode == "source"
        doc.close()
    # The size of a JPEG can lie beyond the sample.
    assert probe(b"\xff\xd8\xff\xe1\xff\xff" + b"\0" * 50, 10**6) == ("JPEG", 0, 0)


@pytest.mark.parametrize("size", [(40, 12), (80, 24)])
def test_application(tmp_path, size):
    a, b = tmp_path / "a.png", tmp_path / "b.txt"
    a.write_bytes(pictures.png())
    b.write_text("notes")
    app = ViewerApp([a, b])
    try:
        harness = Harness(app, size)
        frame = harness.key()
        assert "PNG  6 x 4" in frame.text()
        assert all(frame.row(y)[-1] == "│" for y in range(2, size[1] - 2))
        doc = app.ws.active
        assert doc.identity and not doc.can_edit
        harness.key("F4")
        assert doc.state.mode == "hex"
        harness.key("F4")
        assert doc.state.mode == "image"
        app.toggle_zen()
        assert "IMAGE" in harness.key().row(size[1] - 1)
        app.toggle_zen()
        shown = []
        with mock.patch.object(PropertiesBox, "run", lambda box: shown.append(box.value("picture"))):
            assert app.run_action("convu.info")
        assert shown == ["PNG, 6 x 4"]
        app.run_action("convu.outline")
        app.run_action("convu.mark")
        assert doc.state.mode == "hex" and doc.state.bookmarks == [0]
        app.run_action("convu.image")
        app.pair(app.ws.docs[1])
        harness.key()
        app.unpair()
        a.write_bytes(b"now text")
        app.reload(doc)
        assert app.ws.active.state.mode == "source" and not app.ws.active.view.hex
        a.write_bytes(pictures.png(3, 3))
        app.reload(app.ws.active)
        assert app.ws.active.state.mode == "hex"
        app.run_action("convu.image")
        a.write_bytes(pictures.png(5, 5))
        app.reload(app.ws.active)
        assert app.ws.active.state.mode == "image"
        assert "PNG  5 x 5" in harness.key().text()
    finally:
        app.shutdown()


def test_workspace_falls_back_after_a_failed_decode():
    app = App()
    space = app.add(DocumentWorkspace(DocumentHost(app), features=("viewer",)))
    layouts = []
    doc = space.open_path("bad.gif", BytesSource(b"GIF89a" + b"\1" * 70000))
    space.on_layout = layouts.append
    wait(Harness(app), space.active_pane)
    assert doc.state.mode == "hex" and layouts
    space.dispose()


def big(tag, side=400):
    """Half a megabyte that is told apart by its color."""
    return pictures.ppm(side, side, bytes([tag, 0, 0]))


class Logged(BytesSource):
    """Remember who read which part."""

    def __init__(self, data):
        super().__init__(data)
        self.log = []

    def read(self, off, n):
        self.log.append((threading.current_thread(), off, n))
        return super().read(off, n)


def _decoder_threads():
    return [t for t in threading.enumerate() if t.name == "convu-picture"]


@pytest.mark.parametrize("supplied", [False, True])
def test_a_fast_walk_leaves_one_decode_and_one_request(tmp_path, supplied):
    app, pane, _ = mounted(b"start")
    harness = Harness(app)
    sources = []
    with image_view._decoding:
        for i in range(60):
            path = tmp_path / f"{i}.ppm"
            if supplied:
                source = Logged(big(i))
                doc = DocumentSession.from_source(source, path.name, owns_source=True)
            else:
                path.write_bytes(big(i))
                doc = DocumentSession.open(path)
                source = doc.source
            sources.append(source)
            assert pane.show(doc)
            assert len(_decoder_threads()) <= 1 and len(image_view.DECODER.waiting) <= 1
        assert "Loading picture" in harness.key().text()
        # Nobody has read more than the session needed to recognize the file.
        assert all(source.bytes_read <= 2 * 65536 for source in sources)
        assert not pane.images.request.data
    wait(harness, pane)
    assert pane.session is doc and doc.picture.bitmap.pixel(0, 0) == (59, 0, 0, 255)
    assert all(source.bytes_read <= 2 * 65536 for source in sources[:-1])
    if supplied:
        main = threading.current_thread()
        assert max(n for thread, _, n in source.log if thread is main) <= 65536
    pane.dispose()
    for thread in _decoder_threads():
        thread.join(5)
    assert not _decoder_threads()


def test_two_panes_both_get_their_picture():
    with image_view._decoding:
        first, second = mounted(big(1)), mounted(big(2))
        assert len(_decoder_threads()) == 1
    for tag, (app, pane, doc) in enumerate((first, second), 1):
        wait(Harness(app), pane)
        assert doc.picture.bitmap.pixel(0, 0)[0] == tag
        pane.dispose()


def test_slow_pictures_are_refused(monkeypatch):
    canvas = b"GIF89a\xa0\x0f\xa0\x0f" + pictures.gif(3)[10:]
    assert decode_seconds(canvas, len(canvas), False) > decode_seconds(canvas, len(canvas), True)
    for backend in ("py", "rust"):
        monkeypatch.setattr(image_view, "core_backend", lambda: backend)
        started = time.monotonic()
        app, pane, doc = mounted(canvas)
        wait(Harness(app), pane)
        assert time.monotonic() - started < 2
        assert doc.state.mode == "hex" and "too long to decode" in doc.view.message
        assert ("console-ui-core" in doc.view.message) == (backend == "py")
        pane.dispose()


def test_decode_estimates():
    def png(w, h, depth=8, color=6):
        data = pictures.png()
        return data[:16] + struct.pack(">IIBB", w, h, depth, color) + data[26:]

    def seconds(data, compiled, size=0):
        return decode_seconds(data, size or len(data), compiled)

    assert seconds(png(4000, 4000), True) < image_view.MAX_SECONDS < seconds(png(4000, 4000), False)
    assert seconds(png(800, 800, 8, 2), False) < image_view.MAX_SECONDS
    assert seconds(png(800, 800, 16), False) > seconds(png(800, 800), False)
    assert seconds(png(1, 10**6), False) > seconds(png(1000, 1000), False)
    # A frame counts with its own size, even on a canvas of one pixel.
    gif = pictures.gif(2).replace(b"\x2c\0\0\0\0\1\0\1\0", b"\x2c\0\0\0\0\xa0\x0f\xa0\x0f")
    assert seconds(gif, True) > image_view.MAX_SECONDS
    # The dimensions of a JPEG may come late, and its bytes count.
    photo = bytearray(pictures.jpeg())
    at = photo.index(b"\xff\xc0") + 5
    photo[at : at + 4] = struct.pack(">HH", 3000, 4000)
    assert seconds(bytes(photo), True, 5 << 20) < image_view.MAX_SECONDS
    assert seconds(bytes(photo), False, 5 << 20) > image_view.MAX_SECONDS
    assert seconds(b"\xff\xd8\xff" + b"\xff" * (MAX_BLOCKS + 1), True) == float("inf")
    empty = b"\0\0\0\0teXt\0\0\0\0"
    assert seconds(pictures.png()[:33] + empty * (MAX_BLOCKS + 1), True) == float("inf")
    tiny = pictures.gif()[:19] + b"\x21\xfe" + b"\1x" * (MAX_BLOCKS + 1)
    assert seconds(tiny, True) == float("inf")


class Remote:
    """A BlockSource whose blocks come when the test says so."""

    def __init__(self, data, block=65536):
        self.data, self.asked = data, []
        self.source = BlockSource(self.ask, len(data), block)

    def ask(self, off, n):
        self.asked.append((off, n))

    def deliver(self, count=None):
        now, self.asked = self.asked[:count], self.asked[count:] if count else []
        for off, n in now:
            self.source.deliver(off, self.data[off : off + n])
        return len(now)


def _remote_pane(remote, name="photo.ppm"):
    app = App()
    doc = DocumentSession.from_source(remote.source, name, owns_source=True)
    pane = app.add(DocumentPane(doc, DocumentHost(app)))
    pane.w, pane.h = 40, 12
    pane.layout()
    return Harness(app), pane, doc


def _until(condition, step=lambda: None):
    end = time.monotonic() + 10
    while not condition():
        assert time.monotonic() < end
        step()
        time.sleep(0.005)


def test_picture_from_a_remote_source():
    remote = Remote(big(7))
    harness, pane, doc = _remote_pane(remote)
    assert doc.unsniffed and doc.state.mode == "source"
    harness.key()
    assert remote.deliver() and harness.key() and not doc.unsniffed
    assert doc.image and doc.state.mode == "image"
    # The rest is missing. The request waits without a thread or the slot.
    _until(lambda: pane.images.request.parked)
    _until(lambda: not _decoder_threads())
    assert "Loading picture" in harness.key().text()
    request = pane.images.request
    _until(request.finished.is_set, remote.deliver)
    harness.key()
    assert doc.picture.bitmap.pixel(0, 0) == (7, 0, 0, 255) and pane.images.request is None
    assert pane.dispose() and not remote.source._subs


def test_remote_binary_and_failed_picture():
    remote = Remote(b"\0\1\2" * 10)
    harness, pane, doc = _remote_pane(remote, "data.txt")
    remote.deliver()
    harness.key()
    assert doc.binary and doc.state.mode == "hex"
    pane.dispose()
    remote = Remote(big(7))
    harness, pane, doc = _remote_pane(remote)
    remote.deliver()
    harness.key()
    _until(lambda: pane.images.request.parked)
    request = pane.images.request
    remote.source.fail(remote.asked[0][0], "connection\x1b lost")
    assert request.finished.wait(10)
    harness.key()
    assert doc.state.mode == "hex" and "connection" in doc.picture_error and "\x1b" not in doc.picture_error
    # Everything may be tried again after the host has repaired the source.
    remote.source.retry()
    pane.invoke("image")
    request = pane.images.request
    _until(request.finished.is_set, remote.deliver)
    harness.key()
    assert doc.state.mode == "image"
    pane.dispose()


class Unopened(Remote):
    """The same, and the size comes with the first bytes, as from a source that
    opens its file on a thread of its own."""

    def __init__(self, data):
        super().__init__(data)
        self.source.set_size(0)
        self.source.opened = False

    def open(self):
        self.source.set_size(len(self.data))
        self.source.opened = True
        self.source._notify("data")


@pytest.mark.parametrize(
    "data, mode",
    [(pictures.png(), "image"), (b"\0\1\2" * 10, "hex"), (b"plain text\n", "source"),
     (b"", "source")],
    ids=["picture", "binary", "text", "empty"],
)
def test_a_source_that_is_not_open_yet(data, mode):
    remote = Unopened(data)
    harness, pane, doc = _remote_pane(remote, "a")
    harness.key()
    assert doc.unsniffed and doc.state.mode == "source"
    remote.open()
    harness.key()
    remote.deliver()
    harness.key()
    assert not doc.unsniffed and doc.state.mode == mode
    assert doc.binary == (mode != "source")
    assert pane.dispose() and not remote.source._subs


class Breaking(BytesSource):
    """Raise what no source should raise, after the first good reads."""

    good = 1

    def read(self, off, n):
        self.good -= 1
        if self.good < 0:
            raise RuntimeError("wire\x1b cut")
        return super().read(off, n)


@pytest.mark.parametrize(
    "data",
    [pictures.png(), big(3), b"plain text\n" * 9],
    ids=["small", "large", "text"],
)
def test_a_source_that_raises_shows_the_reason(data):
    app, pane, old = mounted(b"start")
    harness = Harness(app)
    new = DocumentSession.from_source(Breaking(data), "a", owns_source=True)
    assert pane.show(new) and old.closed
    if pane.images.request:
        assert pane.images.request.finished.wait(10)
    harness.key()
    assert "wire\ufffd cut" in new.view.message and pane.body[0] is new.view
    assert new.state.mode == ("hex" if new.image else "source")
    new.view.search("zzz")
    harness.key()
    harness.key()
    assert not new.view.busy
    pane.dispose()


def _chunk(kind, body):
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))


def _png_file(*chunks):
    return b"\x89PNG\r\n\x1a\n" + b"".join(chunks) + _chunk(b"IEND", b"")


def _header(w, h, depth=8, color=6):
    return _chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, depth, color, 0, 0, 0))


def _two_headers():
    pixels = _chunk(b"IDAT", zlib.compress(b"\0" * (3000 * (3000 * 4 + 1))))
    return _png_file(_header(1, 1), _header(3000, 3000), pixels)


def _color_key():
    """All pixels match the transparent color, which costs a step each."""
    pixels = _chunk(b"IDAT", zlib.compress(b"\0" * (4000 * (4000 * 3 + 1))))
    return _png_file(_header(4000, 4000, 8, 2), _chunk(b"tRNS", b"\0" * 6), pixels)


def _idle_codes(size):
    """One pixel, then nothing but codes that clear the table."""
    clear = sum(4 << 3 * i for i in range(8)).to_bytes(3, "little")
    codes = b"".join(b"\xff" + clear * 85 for _ in range(size // 256)) + b"\0"
    screen = b"GIF89a" + struct.pack("<HHBBB", 1, 1, 0x80, 0, 0) + b"\0" * 6
    return screen + b"\x2c" + struct.pack("<HHHHB", 0, 0, 1, 1, 0) + b"\2" + codes + b"\x3b"


def _empty_extensions():
    return pictures.gif()[:-1] + b"\x21\xfe\0" * (MAX_BLOCKS + 1) + b"\x3b"


def _jpeg_tables():
    photo = pictures.jpeg()
    tables = (b"\3" + b"\0" * 16) * 3854
    segment = b"\xff\xc4" + struct.pack(">H", 2 + len(tables)) + tables
    return photo[:2] + segment * 400 + photo[2:]


def _jpeg_stuffing():
    photo = pictures.jpeg()
    return photo[:-2] + b"\xff\0" * (12 << 20) + photo[-2:]


@pytest.mark.parametrize(
    "make", [_two_headers, _color_key, _empty_extensions, _jpeg_tables, _jpeg_stuffing]
)
def test_work_that_the_first_header_hides_is_refused(make, monkeypatch):
    data = make()
    started = time.monotonic()
    assert probe(data, len(data))
    for compiled in (False, True):
        assert decode_seconds(data, len(data), compiled) > image_view.MAX_SECONDS
    # The decoder never sees it.
    monkeypatch.setattr(image_view, "load_frames", lambda data: pytest.fail("decoded"))
    app, pane, doc = mounted(data)
    wait(Harness(app), pane)
    assert doc.state.mode == "hex" and "Picture not shown." in doc.view.message
    pane.dispose()
    assert time.monotonic() - started < 5


def test_idle_gif_codes_count():
    data = _idle_codes(4 << 20)
    assert decode_seconds(data, len(data), False) > image_view.MAX_SECONDS
    # Compiled code passes over them, so that is not worth a refusal.
    assert decode_seconds(data, len(data), True) < 0.2
    # The codes of an ordinary picture are the price of its pixels.
    ordinary = pictures.gif(3)
    assert decode_seconds(ordinary, len(ordinary), False) < 0.001


def test_headers_of_a_png():
    pixels = _chunk(b"IDAT", zlib.compress(b"\0" * 5))
    text = _chunk(b"tEXt", b"a")
    for chunks in (
        (_header(1, 1), _header(1, 1), pixels),
        (_header(1, 1), pixels, _header(9, 9)),
        (text, _header(1, 1), pixels),
        (pixels,),
    ):
        data = _png_file(*chunks)
        # A PNG that begins with another chunk is still a PNG, with no size.
        assert decode_seconds(data, len(data), True) == float("inf")
        _, pane, doc = mounted(data)
        assert doc.state.mode == "hex" and "damaged" in doc.view.message
        pane.dispose()
    # Bytes after the end are not read, and one header is as good as ever.
    data = _png_file(_header(1, 1), text, pixels) + _header(9, 9)
    assert decode_seconds(data, len(data), False) < 0.001
    _, pane, doc = mounted(data)
    assert doc.state.mode == "image" and doc.picture.bitmap.w == 1
    pane.dispose()


def test_only_the_first_jpeg_of_a_file_counts():
    """A camera appends a second picture or a video. The decoder stops before it."""
    photo = pictures.jpeg()
    second = bytearray(photo)
    at = second.index(b"\xff\xc0") + 5
    second[at : at + 4] = struct.pack(">HH", 4000, 4000)
    data = photo + bytes(second)
    assert probe(data, len(data)) == probe(photo, len(photo))
    assert decode_seconds(data, len(data), False) < 0.01
    # In front of the end a second frame header is an error of the decoder.
    segment = bytes(second[at - 5 : at - 1 + 15])
    end = photo.index(b"\xff\xda")
    _, pane, doc = mounted(photo[:end] + segment + photo[end:])
    assert doc.state.mode == "hex" and "Picture not shown." in doc.view.message
    pane.dispose()


def test_a_file_that_is_no_picture_any_more():
    good = pictures.ppm()
    assert decode_seconds(good[:-1], len(good) - 1, True) == float("inf")
    # Its beginning alone decides nothing.
    assert decode_seconds(b"P", len(good), True) == 0


def _marker_zero(count=20 << 18):
    """Segments behind a marker that must not stand there, never counted before."""
    photo = pictures.jpeg()
    return photo[:2] + b"\xff\0\0\2" * count + photo[2:]


def _idle_file():
    return _idle_codes(8 << 20)


def _many_extensions():
    return pictures.gif()[:-1] + b"\x21\xfe\0" * (4 << 20) + b"\x3b"


def _lone_markers():
    photo = pictures.jpeg()
    return photo[:2] + b"\xff\1" * (4 << 20) + photo[2:]


def test_every_jpeg_segment_counts():
    zero = _marker_zero(1)
    assert decode_seconds(zero, len(zero), True) == float("inf")
    data = _marker_zero()
    app, pane, doc = mounted(data)
    started = time.monotonic()
    wait(Harness(app), pane)
    assert doc.state.mode == "hex" and "Picture not shown." in doc.view.message
    assert time.monotonic() - started < 2
    pane.dispose()
    # Any other marker counts too, up to the limit and not beyond it.
    photo = pictures.jpeg()
    for count, refused in ((1000, False), (MAX_BLOCKS + 1, True)):
        data = photo[:2] + b"\xff\xfe\0\2" * count + photo[2:]
        assert (decode_seconds(data, len(data), True) == float("inf")) == refused


def test_a_picture_without_a_size_is_refused():
    photo = pictures.jpeg()
    scan = photo.index(b"\xff\xda")
    frame = photo.index(b"\xff\xc0")
    for data in (photo[:2] + photo[scan:], photo[:frame] + b"\xff\xd9", photo[:3] + b"\xe0"):
        info = probe(data, len(data))
        assert info and not info.width
        assert decode_seconds(data, len(data), True) == float("inf")
        # The beginning of a longer file may still be followed by a size.
        assert decode_seconds(data, len(data) + 9, True) < 1
        _, pane, doc = mounted(data)
        assert doc.state.mode == "hex" and "Picture not shown." in doc.view.message
        pane.dispose()


@pytest.mark.parametrize(
    "make",
    [_color_key, _idle_file, _many_extensions, _jpeg_tables, _jpeg_stuffing, _lone_markers],
)
def test_the_deadline_alone_stops_a_slow_picture(make, monkeypatch):
    """As if the estimate had been fooled once more."""
    data = make()
    monkeypatch.setattr(image_view, "decode_seconds", lambda *args: 1.0)
    monkeypatch.setattr(image_view, "MAX_SECONDS", 0.2)
    app, pane, doc = mounted(data)
    started = time.monotonic()
    wait(Harness(app), pane)
    assert time.monotonic() - started < 2
    assert doc.state.mode == "hex" and "Picture not shown." in doc.view.message
    if make is not _idle_file or core_backend() == "py":
        assert "too long to decode" in doc.view.message
    pane.dispose()


def test_the_deadline_covers_scaling(monkeypatch):
    seen = []

    class Slow:
        w = h = 2000

        def scaled(self, w, h, *, deadline=None):
            seen.append(deadline)
            raise image_view.ImageError("picture takes too long to decode")

    monkeypatch.setattr(image_view, "load_frames", lambda data, deadline: [(Slow(), 0)])
    monkeypatch.setattr(image_view, "MAX_SECONDS", 0)
    monkeypatch.setattr(image_view, "decode_seconds", lambda *args: 0)
    app, pane, doc = mounted(big(1))
    wait(Harness(app), pane)
    assert seen and seen[0] <= time.monotonic()
    assert "too long to decode" in doc.view.message
    pane.dispose()


def test_a_slow_small_picture_leaves_the_loop(monkeypatch):
    """What does not finish in place at once starts again beside the loop."""
    threads = []
    real = image_view.load_frames

    def slow(data, deadline):
        threads.append(threading.current_thread())
        if len(threads) == 1:
            time.sleep(max(0, deadline - time.monotonic()) + 0.02)
            raise image_view.ImageError("picture takes too long to decode")
        return real(data, deadline=deadline)

    monkeypatch.setattr(image_view, "load_frames", slow)
    app, pane, doc = mounted(pictures.png())
    wait(Harness(app), pane)
    assert doc.state.mode == "image" and doc.picture.bitmap.w == 6
    assert threads[0] is threading.current_thread() is not threads[1]
    pane.dispose()
