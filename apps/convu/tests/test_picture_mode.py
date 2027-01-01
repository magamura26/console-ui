"""The ways to draw a picture: the key, the setting, and what is sent."""

import json
import os

import pytest
from console_ui import config, termgfx
from console_ui.app import App
from console_ui.bytesource import BytesSource
from console_ui.testing import Harness

from apps.convu.__main__ import main
from apps.convu.app import ViewerApp
from apps.convu.core import settings
from apps.convu.embed import DocumentHost, DocumentPane, DocumentSession, picture_mode
from apps.convu.renderers import image_view
from apps.convu.tests import pictures

SIXEL, KITTY = "\x1bP0;1;0q", "\x1b_G"
MODES = settings.PICTURE_MODES
BLOCKS = MODES[:3]


@pytest.fixture(autouse=True)
def terminal(monkeypatch):
    """A function that says what the terminal can draw, best first. Every test
    starts with a terminal that has both, and with a mode that was chosen."""
    for name in ("CONUI_GRAPHICS", "KITTY_WINDOW_ID", "TERM", "TERM_PROGRAM"):
        monkeypatch.delenv(name, raising=False)

    def has(*engines):
        termgfx.tell(termgfx.Found((*engines, "cells"), 256 if "sixel" in engines else None, None))

    has("kitty", "sixel")
    config.save({"picture_mode": "half"}, app="convu")
    yield has
    termgfx.tell(None)


def mounted(data, name="picture", notify=None):
    app = App()
    doc = DocumentSession.from_source(BytesSource(data), name, owns_source=True)
    pane = app.add(DocumentPane(doc, DocumentHost(app, notify=notify)))
    pane.w, pane.h = 40, 12
    pane.layout()
    return app, pane, doc


def wait(harness, pane):
    if pane.images.request:
        assert pane.images.request.finished.wait(10)
    frame = harness.key()
    assert pane.images.request is None
    return frame


def saved():
    return config.load(app="convu").get("picture_mode")


@pytest.fixture
def viewer(tmp_path):
    path = tmp_path / "a.png"
    path.write_bytes(pictures.png())
    app = ViewerApp([path])
    yield app
    app.shutdown()


def test_the_names_are_those_of_the_setting():
    assert tuple(image_view.MODES) == MODES and BLOCKS + image_view.PIXELS == MODES


def test_the_key_steps_and_wraps(viewer):
    harness = Harness(viewer, (120, 30))
    picture = viewer.ws.active.picture
    assert "PNG  6 x 4  half blocks" in harness.key().text() and saved() == "half"
    for mode in (*MODES[1:], MODES[0]):
        frame = harness.key("p")
        assert picture.choice == mode == saved()
        assert f"PNG  6 x 4  {image_view.MODES[mode]}  75 bytes" in frame.text()
        assert (SIXEL in frame.ansi) == (mode == "sixel")
        assert (KITTY + "a=t" in frame.ansi) == (mode == "kitty")
    # The bytes have no picture mode, and the key does nothing there.
    harness.key("F4", "p")
    assert picture.choice == saved() == "half"
    assert not viewer.workspace.invoke("picture_mode")


def test_the_menu_names_the_mode_and_hides_the_pixels(viewer):
    harness = Harness(viewer, (120, 30))
    harness.key("p", "p", "p")
    assert viewer.ws.active.picture.choice == "sixel"
    items = dict(viewer.menus())["&View"]
    assert "Picture m&ode: sixel  p" in [item["label"] for item in items]
    # A harness ends a modal loop when its keys are used up.
    frames = harness.run([["ALT_v"], []], max_ticks=2)
    menu = [frame for frame in frames if "Picture mode: sixel" in frame.text()]
    assert menu and all(SIXEL not in frame.ansi for frame in menu)
    # The terminal drew it before. Now the same place holds cells.
    red = "#c81e28"
    assert SIXEL in harness.initial.ansi and red not in harness.initial.bg
    assert all(red in frame.bg for frame in menu)


def test_the_choice_holds_for_the_next_picture_and_the_next_start(viewer, tmp_path):
    config.save({"theme": "dracula"})
    config.save({"keys": {}}, app="other")
    config.save({"more": 1}, app="convu")
    assert viewer.workspace.invoke("picture_mode")
    with open(os.environ["CONUI_CONFIG"], encoding="utf-8") as file:
        assert json.load(file) == {
            "theme": "dracula",
            "apps": {"other": {"keys": {}}, "convu": {"more": 1, "picture_mode": "quad"}},
        }
    path = tmp_path / "b.png"
    path.write_bytes(pictures.png())
    assert viewer.workspace.open_path(path).picture.choice == "quad"
    again = ViewerApp([path])
    assert again.ws.active.picture.mode == "quad"
    again.shutdown()


def test_a_pane_with_a_mode_of_its_own():
    """It asks for no saved mode and saves none, and a GIF stands still."""
    config.save({"picture_mode": "sixel"}, app="convu")
    app = App()
    doc = DocumentSession.from_source(BytesSource(pictures.gif(3)), "a", owns_source=True)
    pane = app.add(DocumentPane(doc, DocumentHost(app), pictures="quad"))
    pane.w, pane.h = 60, 12
    pane.layout()
    frame = wait(Harness(app), pane)
    assert doc.picture.choice == doc.picture.mode == "quad" and not doc.picture.animating
    assert "quadrants" in frame.text() and "first of 3 frames" in frame.text()
    assert not pane.next_picture_mode() and not pane.invoke("picture_mode")
    assert doc.picture.choice == "quad" and saved() == "sixel" and SIXEL not in frame.ansi
    pane.dispose()
    with pytest.raises(ValueError):
        DocumentPane(doc, DocumentHost(app), pictures="pixels")


@pytest.mark.parametrize("value", ["pixels", 7, ["sixel"], None])
def test_a_setting_that_is_no_mode_reads_as_half_blocks(value):
    config.save({"picture_mode": value}, app="convu")
    assert settings.picture_mode() == "half"


def test_a_damaged_configuration_file_is_not_replaced(terminal):
    terminal()
    with open(os.environ["CONUI_CONFIG"], "w", encoding="utf-8") as file:
        file.write('{"theme": "dracula",')
    events = []
    _, pane, doc = mounted(pictures.png(), notify=events.append)
    try:
        assert pane.invoke("picture_mode")
        (error,) = [e.value for e in events if e.kind == "error"]
        assert error.startswith("Picture mode not saved.")
        with open(os.environ["CONUI_CONFIG"], encoding="utf-8") as file:
            assert file.read() == '{"theme": "dracula",'
        # It holds as long as the program runs.
        assert doc.picture.choice == settings.picture_mode() == "quad"
    finally:
        settings._unsaved.clear()
        pane.dispose()


@pytest.fixture
def small(monkeypatch):
    monkeypatch.setattr(image_view, "SCALE_FROM", 5)
    monkeypatch.setattr(image_view, "MAX_SIDE", {"py": 2, "rust": 2})
    monkeypatch.setattr(image_view, "SHARP_SIDE", {"py": 4, "rust": 4})


def test_pixels_keep_more_of_a_large_picture(small, monkeypatch):
    app, pane, doc = mounted(pictures.png(8, 8))
    harness = Harness(app)
    wait(harness, pane)
    assert doc.picture.bitmap.w == 2
    harness.key("p", "p")
    assert doc.picture.choice == "braille" and doc.picture.bitmap.w == 2
    # Beside the loop, with the loading page meanwhile.
    monkeypatch.setattr(image_view, "INLINE_SECONDS", 0)
    with image_view._decoding:
        frame = harness.key("p")
        assert "Loading picture" in frame.text() and SIXEL not in frame.ansi
        harness.key("p")
    frame = wait(harness, pane)
    assert doc.picture.choice == "kitty" and doc.picture.bitmap.w == 4
    assert "PNG  8 x 8  kitty" in frame.text() and KITTY in frame.ansi
    # What is there is enough for every mode from now on.
    for _ in MODES:
        harness.key("p")
        assert pane.images.request is None and doc.picture.bitmap.w == 4
    pane.dispose()
    # The next picture is decoded once, for the mode that is set.
    _, pane, doc = mounted(pictures.png(8, 8))
    wait(Harness(pane.host.app), pane)
    assert doc.picture.choice == "kitty" and doc.picture.bitmap.w == 4
    pane.dispose()


def test_a_mode_chosen_while_the_picture_loads(small, monkeypatch):
    monkeypatch.setattr(image_view, "INLINE_SECONDS", 0)
    settings.set_picture_mode("braille")
    with image_view._decoding:
        app, pane, doc = mounted(pictures.png(8, 8))
        harness = Harness(app)
        harness.key("p")
    first = pane.images.request
    assert first.finished.wait(10) and not first.sharp
    harness.key()
    wait(harness, pane)
    assert doc.picture.choice == "sixel" and doc.picture.bitmap.w == 4
    pane.dispose()


def test_a_picture_that_cannot_be_decoded_again_stays(small, monkeypatch):
    events = []
    app, pane, doc = mounted(pictures.png(8, 8), notify=events.append)
    harness = Harness(app)
    settings.set_picture_mode("braille")
    assert pane.set_picture_mode("braille")

    def broken(*args, **kwargs):
        raise image_view.ImageError("gone")

    monkeypatch.setattr(image_view, "load_frames", broken)
    frame = harness.key("p")
    assert doc.state.mode == "image" and doc.widget is doc.picture is pane.body[0]
    assert doc.picture.bitmap.w == 2 and SIXEL in frame.ansi
    assert [e.value for e in events if e.kind == "error"] == ["Picture not decoded again. gone"]
    pane.dispose()


def test_without_time_for_more_the_picture_for_cells_is_shown(small, monkeypatch):
    """The larger copy is a bonus: it never costs the picture."""
    real = image_view.load_frames

    def frames(data, deadline):
        (bitmap, delay), = real(data, deadline=deadline)

        class Slow:
            w, h = bitmap.w, bitmap.h

            def scaled(self, w, h, *, deadline=None):
                if w > 2:
                    raise image_view.ImageError("picture takes too long to decode")
                return bitmap.scaled(w, h, deadline=deadline)

        return [(Slow(), delay)]

    monkeypatch.setattr(image_view, "load_frames", frames)
    monkeypatch.setattr(image_view, "INLINE_SECONDS", 0)
    settings.set_picture_mode("sixel")
    app, pane, doc = mounted(pictures.png(8, 8))
    wait(Harness(app), pane)
    assert doc.state.mode == "image" and doc.picture.bitmap.w == 2
    pane.dispose()


def test_an_animation_stands_still_in_pixels():
    app, pane, doc = mounted(pictures.gif(3))
    harness = Harness(app, (80, 24))
    pane.w = 80
    pane.layout()
    harness.key()
    picture = doc.picture
    picture.clock = lambda: 0.15
    picture._t0 = 0.0
    harness.key()
    assert picture.animating and picture.frame_index == 1
    frame = harness.key("p", "p", "p")
    assert picture.choice == "sixel" and not picture.animating and picture.frame_index == 0
    assert picture.bitmap is picture.frames[0][0] and "first of 3 frames" in frame.text()
    harness.key("p", "p")
    assert picture.choice == "half" and picture.animating
    pane.dispose()


@pytest.mark.parametrize("engines", [(), ("sixel",), ("kitty",), ("kitty", "sixel")])
def test_the_key_and_the_menu_know_what_the_terminal_has(viewer, terminal, engines):
    terminal(*engines)
    harness = Harness(viewer, (120, 30))
    picture = viewer.ws.active.picture
    seen, frames = [], []
    for _ in range(len(BLOCKS) + len(engines)):
        frames.append(harness.key("p"))
        seen.append(picture.choice)
    assert sorted(seen) == sorted(BLOCKS + engines) and seen[-1] == "half"
    if not engines:
        assert not any(SIXEL in frame.ansi or KITTY in frame.ansi for frame in frames)
    items = {str(item.get("label")): item for item in dict(viewer.menus())["&View"]}
    for name, label in (("sixel", "Picture in si&xel"), ("kitty", "Picture in &kitty")):
        assert bool(items[label].get("disabled")) == (name not in engines)
        assert viewer.workspace.invoke("picture_" + name) == (name in engines)
        assert (picture.choice == saved() == name) == (name in engines)


@pytest.mark.parametrize("engines, wanted, drawn", [
    ((), "kitty", "quad"), (("sixel",), "kitty", "sixel"), (("kitty", "sixel"), "braille", "braille"),
    ((), None, "half"), (("sixel",), None, "sixel"), (("kitty", "sixel"), None, "kitty"),
])
def test_a_mode_that_is_not_there_gives_the_best_one(tmp_path, terminal, engines, wanted, drawn):
    """And the setting stays as it was."""
    terminal(*engines)
    config.save({"picture_mode": wanted, "more": 1}, app="convu")
    path = tmp_path / "a.png"
    path.write_bytes(pictures.png())
    app = ViewerApp([path])
    frame = Harness(app, (120, 30)).key()
    assert app.ws.active.picture.choice == drawn == picture_mode(app)
    assert image_view.MODES[drawn] + "  75 bytes" in frame.text()
    assert config.load(app="convu") == {"picture_mode": wanted, "more": 1}
    app.shutdown()


def test_a_moving_picture_moves_when_nothing_was_chosen():
    config.save({}, app="convu")
    app, pane, doc = mounted(pictures.gif(3))
    wait(Harness(app), pane)
    assert doc.picture.choice == "half" and doc.picture.animating
    pane.dispose()


def test_what_the_terminal_said_reaches_a_picture_that_was_open_before(viewer, terminal):
    terminal()
    viewer.workspace.open_path(viewer.ws.active.path)
    picture = viewer.ws.active.picture
    picture.wanted = None
    harness = Harness(viewer, (120, 30))
    harness.key()
    assert SIXEL not in harness.initial.ansi and picture.choice == "half"
    terminal("sixel")
    harness.key()
    assert SIXEL in harness.initial.ansi and picture.choice == "sixel"


def test_the_engine_named_by_who_starts_it(tmp_path, monkeypatch, capsys):
    path = tmp_path / "a.png"
    path.write_bytes(pictures.png())
    config.save({}, app="convu")
    seen, real = [], ViewerApp.run

    def run(app):
        app.run = lambda: real(app)
        harness = Harness(app, (120, 30))
        harness.key()
        seen.append((app.graphics_found, harness.initial.ansi))

    monkeypatch.setattr(ViewerApp, "run", run)
    for said, engines, colours, sent in (
            ("sixel", ("sixel", "cells"), 256, SIXEL), ("sixel:16", ("sixel", "cells"), 16, SIXEL),
            ("kitty", ("kitty", "cells"), None, KITTY), ("blocks", ("cells",), None, None)):
        assert main(["--pixel-engine", said, str(path)]) == 0
        found, ansi = seen.pop()
        assert found == (engines, colours, None)
        assert (SIXEL in ansi, KITTY in ansi) == (sent == SIXEL, sent == KITTY)
    monkeypatch.setenv("CONUI_GRAPHICS", "cells")           # by hand wins
    assert main(["--pixel-engine", "sixel", str(path)]) == 0
    assert seen.pop()[0].engines == ("cells",)
    for wrong in ("pixels", "sixel:", "sixel:many", "sixel:-1", ""):
        with pytest.raises(SystemExit):
            main(["--pixel-engine", wrong, str(path)])
    assert "--pixel-engine takes" in capsys.readouterr().err and not seen
