"""An SVG opens as a picture, its text and its bytes are a key away, and without
the module that draws it the text opens and says why."""

import sys
import threading
import time
import types
from unittest import mock

import pytest
from console_ui import _svg, config, imagefmt, termgfx
from console_ui.bytesource import BytesSource
from console_ui.imagefmt import Drawing
from console_ui.testing import Harness

from apps.convu.app import ViewerApp
from apps.convu.core.picture import decode_seconds, probe
from apps.convu.embed import describe
from apps.convu.renderers import image_view
from apps.convu.tests.test_picture_mode import mounted, wait

SVG = (
    b'<?xml version="1.0"?>\n<svg xmlns="http://www.w3.org/2000/svg" width="80" height="40">\n'
    b'<rect width="40" height="40" fill="red"/><rect x="40" width="40" height="40" fill="blue"/>\n'
    b"</svg>\n"
)
MISSING = "Picture not shown. SVG needs the module console-ui-svg"


@pytest.fixture(autouse=True)
def terminal():
    config.save({"picture_mode": "half"}, app="convu")
    termgfx.tell(termgfx.Found(("kitty", "sixel", "cells"), 256, (4, 8)))
    yield
    termgfx.tell(None)


@pytest.fixture
def module(monkeypatch):
    found = pytest.importorskip(
        "console_ui_svg", reason="console_ui_svg is not built (tools/build-svg.ps1 or .sh)"
    )
    if getattr(found, "SVG_ABI", None) != imagefmt.SVG_ABI:
        pytest.skip("console_ui_svg has another interface number")
    # what is drawn with a frame does not depend on how busy the machine is
    monkeypatch.setattr(image_view.Picture, "draw_seconds", 30)
    return found


@pytest.fixture
def without(monkeypatch):
    monkeypatch.setitem(sys.modules, "console_ui_svg", None)


def fake(monkeypatch, draw):
    """Answers in the place of the helper process. draw(size) says what it
    answers, None a picture."""
    module = types.SimpleNamespace(asked=[])

    def answer(data, size, part, seconds, abi):
        module.asked.append((size, part, seconds))
        said = draw(size, part)
        if said:
            return said
        w, h = size
        if part is None:  # a box: the picture has 80 x 40
            w, h = (w, w // 2) if w <= 2 * h else (2 * h, h)
        return w, h, bytes(4 * w * h), 80.0, 40.0, True, False

    monkeypatch.setattr(_svg, "draw", answer)
    monkeypatch.setattr(_svg, "missing", lambda: "")
    return module


def test_it_is_recognized():
    assert probe(SVG, len(SVG)) == ("SVG", 0, 0)
    assert probe(b"<p>" + SVG, len(SVG) + 3) is None
    assert decode_seconds(SVG, len(SVG), False) < image_view.INLINE_SECONDS
    assert describe(BytesSource(SVG)) == "image"
    assert describe(BytesSource(SVG), "a.svg", edit=True) == "text"
    # not the UTF-8 the module reads, so it is no text here either
    assert describe(BytesSource(SVG + b"\xff"), edit=True) == "image"


def test_picture_source_hex(tmp_path, module):
    path = tmp_path / "a.svg"
    path.write_bytes(SVG)
    app = ViewerApp([path])
    harness = Harness(app, (80, 24))
    doc = app.ws.active
    assert doc.state.mode == "image"
    assert doc.picture.loading  # never in place, the helper may have to start
    assert "SVG  80 x 40  half blocks" in wait(harness, doc.owner).text()
    assert isinstance(doc.picture.bitmap, Drawing)
    colors = {bg for row in doc.picture._cells[1] for _glyph, _fg, bg in row}
    assert {"#ff0000", "#0000ff"} <= colors and len(colors) == 3  # sharp: no mixed ones
    for key, mode, shown in [
        ("F4", "source", '<rect width="40"'),
        ("F4", "hex", "3c 3f 78 6d"),
        ("F4", "image", "SVG  80 x 40"),
        ("h", "source", '<rect width="40"'),
        ("h", "hex", "3c 3f 78 6d"),
        ("h", "image", "SVG  80 x 40"),
    ]:
        frame = harness.key(key)
        assert doc.state.mode == mode
        assert shown.lower() in frame.text().lower()
    app.shutdown()


@pytest.mark.parametrize("mode", ["quad", "braille", "sixel", "kitty"])
def test_every_mode_and_zoom_draws_it_anew(module, mode):
    config.save({"picture_mode": mode}, app="convu")
    app, pane, doc = mounted(SVG, "a.svg")
    harness = Harness(app, (100, 30))
    wait(harness, pane)
    harness.key()
    picture = doc.picture
    if mode in image_view.PIXELS:
        app.screen.graphics_enabled = True
    for _ in range(3):
        pane.zoom_picture(1)
        harness.key()
        assert picture.detail is None and not picture.bitmap.slow
        assert pane.images.request is None
    assert picture.zoom == 200
    full = picture._full(*picture._room())
    cell = {"quad": (2, 2), "braille": (2, 4)}.get(mode)
    if cell:
        size = tuple(max(1, int(round(f * c))) for f, c in zip(full, cell))
        drawn = picture.picture_at(*size)
        assert (drawn.w, drawn.h) == size


def test_a_zoom_after_the_helper_ended(module, monkeypatch):
    """The frame does not wait for its start and scales what is there. Once the
    helper runs the picture is drawn at its size again."""
    app, pane, doc = mounted(SVG, "a.svg")
    harness = Harness(app, (100, 30))
    wait(harness, pane)
    _svg.close()
    monkeypatch.setattr(image_view.Picture, "draw_seconds", 0.2)
    pane.zoom_picture(1)
    picture = doc.picture
    with mock.patch.object(_svg, "ready", lambda: False):
        harness.key()
        assert picture.bitmap.slow
        assert picture.picture_at(31, 15) is picture.bitmap
    end = time.monotonic() + 30
    while not _svg.ready() and time.monotonic() < end:
        time.sleep(0.01)
    monkeypatch.setattr(image_view.Picture, "draw_seconds", 30)
    harness.key()
    drawn = picture.picture_at(31, 15)
    assert (drawn.w, drawn.h, picture.bitmap.slow) == (31, 15, False)


@pytest.mark.parametrize("kept", [512, 30])
@pytest.mark.parametrize("mode", ["half", "sixel", "kitty"])
def test_a_resize_after_the_helper_ended(module, monkeypatch, mode, kept):
    """At 100 % too: the copy that was scaled does not stay on the screen. Of a
    small one the decoder makes another beside the loop, which goes then."""
    monkeypatch.setattr(image_view, "MAX_SIDE", {"py": kept, "rust": kept})
    config.save({"picture_mode": mode}, app="convu")
    app, pane, doc = mounted(SVG, "a.svg")
    harness = Harness(app, (100, 30))
    wait(harness, pane)
    app.screen.graphics_enabled = mode != "half"
    harness.key()
    picture = doc.picture
    _svg.close()
    go = threading.Event()
    real = _svg._Helper._start
    monkeypatch.setattr(_svg._Helper, "_start", lambda helper: (go.wait(60), real(helper)))
    monkeypatch.setattr(image_view.Picture, "draw_seconds", 0.2)
    pane.w, pane.h = 60, 20
    pane.layout()
    harness.key()
    assert picture.bitmap.slow and picture.zoom == 100
    assert (pane.images.request is not None) == (kept == 30)
    asked = []
    drawn = imagefmt._draw_svg
    monkeypatch.setattr(imagefmt, "_draw_svg", lambda *a: asked.append(a[2]) or drawn(*a))
    monkeypatch.setattr(image_view.Picture, "draw_seconds", 30)
    go.set()
    wait(harness, pane)
    end = time.monotonic() + 30
    while not _svg.ready() and time.monotonic() < end:
        time.sleep(0.01)
    harness.key()
    harness.key()
    assert not picture.bitmap.slow and picture.detail is None and not picture.refused
    assert any(part is not None for part in asked)  # drawn with a frame, at its size
    count = len(asked)
    harness.key()
    assert len(asked) == count


def test_a_start_that_takes_long_is_no_fault_of_the_file(monkeypatch):
    left = [_svg.STARTING] * 3
    module = fake(monkeypatch, lambda size, part: left.pop() if left else None)
    app, pane, doc = mounted(SVG, "a.svg")
    wait(Harness(app, (100, 30)), pane)
    assert isinstance(doc.picture.bitmap, Drawing) and not left
    assert sum(part is None for _size, part, _seconds in module.asked) == 4
    # and it is not waited for without an end
    left[:] = [_svg.STARTING] * 99
    app, pane, doc = mounted(SVG, "b.svg")
    pane.w = 100
    pane.layout()
    text = wait(Harness(app, (100, 30)), pane).text()
    assert "Picture not shown. the helper process for SVG is still starting" in text
    assert len(left) == 99 - image_view.START_TRIES


def test_without_the_module_the_text_opens(tmp_path, without):
    path = tmp_path / "a.svg"
    path.write_bytes(SVG)
    app = ViewerApp([path])
    harness = Harness(app, (100, 24))
    doc = app.ws.active
    frame = harness.key()
    assert doc.state.mode == "source" and not doc.view.hex
    assert '<rect width="40"' in frame.text()
    # the last row says it, and no message covers the text
    rows = [row for row in frame.text().splitlines() if "SVG needs" in row]
    assert len(rows) == 1 and MISSING in rows[0]
    assert "3c 3f" in harness.key("F4").text().lower()
    assert '<rect width="40"' in harness.key("F4").text()
    app.shutdown()


def test_without_the_module_it_can_be_edited(tmp_path, without):
    path = tmp_path / "a.svg"
    path.write_bytes(SVG)
    app = ViewerApp([path])
    harness = Harness(app, (100, 24))
    harness.key("F6")
    assert app.ws.active.state.mode == "editor"
    harness.key("x")
    assert app.ws.active.dirty
    app.shutdown()


def test_what_is_not_drawn_is_said(monkeypatch):
    fake(monkeypatch, lambda size, part: None)
    app, pane, doc = mounted(SVG, "a.svg")
    harness = Harness(app, (100, 30))
    pane.w = 100
    pane.layout()
    assert "text of this picture is not drawn" in wait(harness, pane).text()


def test_a_slow_one_is_drawn_beside_the_loop(monkeypatch):
    """The first drawing for a frame is too late: a larger copy comes from the
    decoder, once for a zoom, and nothing is tried in the loop again."""
    module = fake(monkeypatch, lambda size, part: "SVG takes too long to draw" if part else None)
    monkeypatch.setattr(image_view, "MAX_SIDE", {"py": 30, "rust": 30})
    app, pane, doc = mounted(SVG, "a.svg")
    harness = Harness(app, (100, 30))
    picture = doc.picture
    first = pane.images.request
    assert first.finished.wait(30)
    harness.key()
    assert picture.bitmap.slow and pane.images.request is not first
    wait(harness, pane)
    assert sum(part is not None for _size, part, _seconds in module.asked) == 1
    first = picture.detail[-1][0]
    assert first.w > picture.bitmap.w
    count = len(module.asked)
    harness.key()
    harness.key()
    assert len(module.asked) == count
    pane.zoom_picture(1)
    pane.zoom_picture(1)
    harness.key()
    wait(harness, pane)
    assert picture.detail[-1][0].w > first.w
    assert sum(part is not None for _size, part, _seconds in module.asked) == 1


def test_a_refusal_shows_the_text_and_the_reason(monkeypatch):
    fake(monkeypatch, lambda size, part: "SVG is past a bound: more than 200 elements deep")
    events = []
    app, pane, doc = mounted(SVG, "a.svg", events.append)
    pane.w = 100
    pane.layout()
    frame = wait(Harness(app, (110, 30)), pane)
    assert doc.state.mode == "source"
    assert "Picture not shown. SVG is past a bound: more than 200 elements deep" in frame.text()
    assert [event.kind for event in events if event.kind == "error"] == []


def test_a_size_past_the_pixels_does_not_ask_for_ever(monkeypatch):
    module = fake(monkeypatch, lambda size, part: "SVG takes too long to draw" if part else None)
    app, pane, doc = mounted(SVG, "a.svg")
    harness = Harness(app, (100, 30))
    monkeypatch.setattr(image_view, "MAX_PIXELS", 200 * 100)
    monkeypatch.setattr(image_view, "MAX_SIDE", {"py": 30, "rust": 30})
    doc.picture.cell_px = 100, 200
    for _ in range(6):
        if pane.images.request:
            assert pane.images.request.finished.wait(30)
        harness.key()
    count = len(module.asked)
    harness.key()
    assert pane.images.request is None and len(module.asked) == count


class Panic(BaseException):
    """As a panic of compiled code comes out: no Exception."""


def test_a_module_that_breaks_leaves_the_thread_for_the_next_picture(monkeypatch):
    raised = [ValueError("x")]

    def draw(size, part):
        if raised:
            raise raised.pop()

    fake(monkeypatch, draw)
    app, pane, doc = mounted(SVG, "a.svg")
    pane.w = 100
    pane.layout()
    assert "SVG cannot be drawn" in wait(Harness(app, (100, 30)), pane).text()
    # and where a panic of compiled code gets as far as the thread
    decode = image_view._decode
    monkeypatch.setattr(image_view, "_decode", mock.Mock(side_effect=Panic("y")))
    app, pane, doc = mounted(SVG, "b.svg")
    pane.w = 100
    pane.layout()
    assert "Picture not shown" in wait(Harness(app, (100, 30)), pane).text()
    monkeypatch.setattr(image_view, "_decode", decode)
    app, pane, doc = mounted(SVG, "c.svg")
    wait(Harness(app, (100, 30)), pane)
    assert isinstance(doc.picture.bitmap, Drawing)


def test_a_worker_that_dies_is_followed_by_another(monkeypatch):
    decoder = image_view._Decoder()
    ran = []

    def run(request):
        ran.append(request)
        if request == "bad":
            raise Panic("x")

    monkeypatch.setattr(decoder, "run", run)
    monkeypatch.setattr("threading.excepthook", lambda args: None)
    for request in ("bad", "good"):
        decoder.submit(request)
        thread = decoder.thread
        if thread is not None:
            thread.join(30)
        assert decoder.thread is None
    assert ran == ["bad", "good"]
