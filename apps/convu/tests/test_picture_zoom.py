"""Zoom and pan of a picture: the keys, the mouse, and the pixels of the file."""

import pytest
from console_ui import config, termgfx
from console_ui.imagefmt import Bitmap, encode_png
from console_ui.keyboard import MOD_CTRL
from console_ui.testing import Harness

from apps.convu.app import ViewerApp
from apps.convu.renderers import image_view
from apps.convu.tests import pictures
from apps.convu.tests.test_picture_mode import mounted, wait


@pytest.fixture(autouse=True)
def terminal():
    config.save({"picture_mode": "half"}, app="convu")
    termgfx.tell(termgfx.Found(("kitty", "sixel", "cells"), 256, (4, 8)))
    yield
    termgfx.tell(None)


def places(w, h):
    """Red says the column, green the row."""
    return Bitmap(
        w,
        h,
        b"".join(
            bytes((x * 255 // (w - 1), y * 255 // (h - 1), 0, 255))
            for y in range(h)
            for x in range(w)
        ),
    )


def striped(w, h):
    """Columns one pixel wide, black and white: a smaller copy is grey."""
    return Bitmap(w, h, (b"\0\0\0\xff" b"\xff\xff\xff\xff" * (w // 2)) * h)


@pytest.fixture
def viewer(tmp_path):
    path = tmp_path / "a.png"
    path.write_bytes(encode_png(places(120, 80)))
    app = ViewerApp([path])
    yield app
    app.shutdown()


def test_the_keys(viewer):
    harness = Harness(viewer, (100, 30))
    picture = viewer.ws.active.picture
    assert " %" not in harness.key().text().splitlines()[-2]
    for key, percent in [("+", 125), ("=", 150), ("-", 125), ("-", 100), ("-", 75), ("0", 100)]:
        frame = harness.key(key)
        assert picture.zoom == percent
        assert (f"half blocks  {percent} %" in frame.text()) == (percent != 100)
    harness.key(*"+++++++++")
    assert picture.zoom == 400
    look = picture.look
    harness.key("RIGHT", "DOWN")
    assert picture.look[0] > look[0] and picture.look[1] > look[1]
    harness.key("LEFT", "UP")
    assert picture.look == pytest.approx(look)
    harness.key(*["HOME", "PGUP"] * 5)
    room = picture._room()
    corner = picture._middle(room, picture._full(*room))
    assert corner == pytest.approx([r / 2 / f for r, f in zip(room, picture._full(*room))])
    harness.key("PGDN", "END")
    assert picture.look[0] > corner[0] and picture.look[1] > corner[1]
    harness.key(*"-----------")
    assert picture.zoom == 10


def test_the_commands_are_there_where_they_do_something(viewer):
    harness = Harness(viewer, (100, 30))
    commands = {cmd.id: cmd for cmd in viewer.workspace.commands()}
    pans = [name for name in commands if name.startswith("pan_")]
    assert len(pans) == 8 and not any(commands[name].enabled() for name in pans)
    assert viewer.workspace.invoke("zoom_in")
    assert all(commands[name].enabled() for name in pans)
    labels = [item.get("label", "") for item in dict(viewer.menus())["&View"]]
    assert any("Zoom &in" in label for label in labels)
    assert not any("Picture: up" in label for label in labels)
    harness.key("F4")
    assert not any(commands[name].enabled() for name in [*pans, "zoom_in", "zoom_out", "zoom_fit"])


def test_the_keys_can_be_bound_anew(viewer):
    harness = Harness(viewer, (100, 30))
    viewer.keymap.bind("convu.zoom_in", "z")
    harness.key("z")
    assert viewer.ws.active.picture.zoom == 125


def test_a_host_without_bound_commands():
    app, pane, doc = mounted(encode_png(places(120, 80)))
    harness = Harness(app)
    harness.key("+", "+")
    assert doc.picture.zoom == 150
    look = doc.picture.look
    harness.key("DOWN")
    assert doc.picture.look != look
    pane.dispose()


def test_a_pane_with_a_mode_of_its_own_has_no_zoom():
    """The quick view of ConNAV."""
    from console_ui.app import App
    from console_ui.bytesource import BytesSource

    from apps.convu.embed import DocumentHost, DocumentPane, DocumentSession

    app = App()
    doc = DocumentSession.from_source(BytesSource(pictures.png()), "a", owns_source=True)
    pane = app.add(DocumentPane(doc, DocumentHost(app), pictures="quad"))
    pane.w, pane.h = 40, 12
    pane.layout()
    harness = Harness(app)
    harness.key("+", "-", "-", "DOWN")
    assert doc.picture.zoom == 100 and not pane.zoom_picture(1) and not pane.pan_picture(1, 0)
    app.mouse_mods, app.mouse_at = MOD_CTRL, (10, 5)
    assert not pane.on_wheel(-1, app)
    pane.dispose()


def test_the_mouse():
    app, pane, doc = mounted(encode_png(places(120, 80)))
    Harness(app).key()
    picture = doc.picture
    app.mouse_at, app.mouse_mods = (30, 3), 0
    assert not pane.on_wheel(-1, app) and picture.zoom == 100
    app.mouse_mods = MOD_CTRL
    for _ in range(4):
        assert pane.on_wheel(-1, app)
    assert picture.zoom == 300 and picture.look[0] > 0.5 > picture.look[1]
    assert pane.on_wheel(1, app) and picture.zoom == 200
    look = picture.look
    picture.on_drag(app, 5, 5)  # no button went down here
    assert picture.look == look
    picture.on_click(app, 20, 5)
    picture.on_drag(app, 22, 5)
    assert picture.look[0] < look[0] and picture.look[1] == look[1]
    picture.on_drag(app, 20, 5)
    assert picture.look == pytest.approx(look)
    picture.on_release(app, 20, 5)
    picture.on_drag(app, 1, 1)
    assert picture.look == pytest.approx(look)
    pane.dispose()


@pytest.mark.parametrize("mode", ["half", "sixel", "kitty"])
def test_over_a_hundred_percent_come_the_pixels_of_the_file(mode, monkeypatch):
    config.save({"picture_mode": mode}, app="convu")
    monkeypatch.setattr(image_view, "MAX_SIDE", {"py": 64, "rust": 64})
    monkeypatch.setattr(image_view, "SHARP_SIDE", {"py": 128, "rust": 128})
    monkeypatch.setattr(image_view, "CLOSER", 32)
    app, pane, doc = mounted(encode_png(striped(1200, 40)))
    harness = Harness(app)
    if pane.images.request:
        wait(harness, pane)
    picture = doc.picture
    kept = picture.bitmap
    assert kept.w == (64 if mode == "half" else 128)
    assert min(kept.data[0::4]) > 90 and max(kept.data[0::4]) < 160  # grey
    harness.key(*"+++++")
    assert picture.zoom == 400
    wait(harness, pane)
    assert "  400 %  " in picture.status_text()
    sizes = [128, 256, 512, 1024, 1200] if mode == "half" else [256, 512, 1024, 1200]
    assert [frames[0].w for frames in picture.detail] == sizes
    # Every step takes the smallest copy that is large enough.
    assert picture.bitmap is kept and picture.picture_at(1, 1) is kept
    assert picture.picture_at(200, 1).w == 256 and picture.picture_at(5000, 1).w == 1200
    whole = picture.picture_at(1200, 40)
    assert whole.data == striped(1200, 40).data
    # It is dropped when the picture fits again, and with another mode.
    harness.key("0")
    assert picture.detail is None and pane.images.request is None
    pane.dispose()


def test_a_picture_that_cannot_be_decoded_again_is_enlarged(monkeypatch):
    app, pane, doc = mounted(encode_png(places(1200, 40)))
    harness = Harness(app)
    if pane.images.request:
        wait(harness, pane)
    monkeypatch.setattr(image_view, "MAX_PIXELS", 1000)
    doc.picture.bitmap = doc.picture.bitmap.scaled(64, 2)
    harness.key(*"+++++")
    wait(harness, pane)
    assert doc.picture.detail is None
    assert "400 % of a smaller copy" in doc.picture.status_text()
    harness.key("RIGHT")
    assert pane.images.request is None  # not tried again at every step
    pane.dispose()


def test_a_small_picture_is_not_decoded_again():
    app, pane, doc = mounted(encode_png(places(120, 80)))
    harness = Harness(app)
    harness.key(*"+++++")
    assert doc.picture.zoom == 400 and pane.images.request is None
    assert doc.picture.finer() is None
    pane.dispose()


def test_another_mode_and_the_hex_view_keep_the_zoom(viewer):
    harness = Harness(viewer, (100, 30))
    picture = viewer.ws.active.picture
    harness.key("+", "+", "p")
    assert (picture.choice, picture.zoom) == ("quad", 150)
    harness.key("F4", "F4")
    assert viewer.ws.active.picture.zoom == 150


def test_an_animation_plays_at_the_zoom():
    app, pane, doc = mounted(pictures.gif(3))
    harness = Harness(app)
    harness.key("+")
    assert doc.picture.zoom == 125 and doc.picture.animating
    now = [0.0]
    doc.picture.clock = lambda: now[0]
    doc.picture._t0 = 0.0
    seen = set()
    for _ in range(6):
        harness.key()
        seen.add(doc.picture.frame_index)
        now[0] += 0.1
    assert seen == {0, 1, 2}
    pane.dispose()
