"""File > Properties of ConVU alone: the facts of the file, a checksum on request."""

import hashlib
import os
import threading
import time

import pytest
from console_ui.testing import Harness

from apps.convu import properties
from apps.convu.app import ViewerApp


def opened(monkeypatch, path, use):
    """``use(box)`` runs in place of the loop of the box."""
    boxes = []

    def run(box):
        boxes.append(box)
        use(box)
        return properties.CLOSE

    monkeypatch.setattr(properties.PropertiesBox, "run", run)
    app = ViewerApp([str(path)])
    try:
        Harness(app, (100, 30)).key()
        assert app.run_action("convu.info")
    finally:
        app.ws.close(discard=True)
    return boxes[0]


def until(app, ready):
    end = time.monotonic() + 20
    while not ready():
        assert time.monotonic() < end
        app._run_posted()
        time.sleep(0.005)


def test_the_rows_of_a_file(tmp_path, monkeypatch):
    path = tmp_path / "one.txt"
    path.write_bytes(b"x" * 1536)
    os.link(path, tmp_path / "two.txt")
    box = opened(monkeypatch, path, lambda box: None)
    assert box.title == "Properties"
    assert box.value("name") == "one.txt"
    assert box.value("place") == str(path)
    assert box.value("size") == "1.50 KiB (1,536 B)"
    assert box.value("links") == "2"
    assert box.value("modified") and box.value("accessed")
    assert box.value("attributes" if os.name == "nt" else "rights")
    assert [name for name, _label in box.buttons()] == ["sha256", "other", "close"]
    # no checksum was made unasked
    assert not {row[0] for row in box.rows} & {"sha256", "md5", "crc32"}


def test_a_checksum_is_made_on_request(tmp_path, monkeypatch):
    path = tmp_path / "one.txt"
    path.write_bytes(b"some bytes")
    want = hashlib.sha256(b"some bytes").hexdigest()

    def use(box):
        box.press("sha256")
        until(box.app, lambda: box.value("sha256") == want)

    assert opened(monkeypatch, path, use).value("sha256") == want


def test_a_checksum_can_be_cancelled(tmp_path, monkeypatch):
    path = tmp_path / "one.txt"
    path.write_bytes(b"some bytes")
    going, go_on, ended = threading.Event(), threading.Event(), []
    real = properties._sum

    def held(worker, *args):
        going.set()
        go_on.wait(20)
        ended.append(real(worker, *args))
        return ended[-1]

    monkeypatch.setattr(properties, "_sum", held)

    def use(box):
        box.press("sha256")
        assert going.wait(20)
        assert ("cancel", "Cancel") in box.buttons()
        box.press("cancel")
        go_on.set()
        until(box.app, lambda: ended)
        box.app._run_posted()

    box = opened(monkeypatch, path, use)
    assert ended == [None] and box.value("sha256") is None


def test_a_link_shows_its_target_and_has_no_checksum(tmp_path, monkeypatch):
    (tmp_path / "one.txt").write_bytes(b"x")
    link = tmp_path / "link.txt"
    try:
        os.symlink("one.txt", link)
    except OSError:
        pytest.skip("no right to make a link")
    box = opened(monkeypatch, link, lambda box: None)
    assert box.value("target") == "one.txt"
    assert [name for name, _label in box.buttons()] == ["close"]


@pytest.mark.parametrize("size", [(40, 10), (100, 30)])
def test_the_box_cuts_no_value_and_closes(tmp_path, size):
    path = tmp_path / ("long-" * 20 + "end.txt")
    path.write_bytes(b"x")
    app = ViewerApp([str(path)])
    try:
        harness = Harness(app, size)
        harness.key()
        frames, keys = [], ["DOWN"] * 30 + ["ESCAPE"]
        box = properties.PropertiesBox(app, "Properties", [("name", "Name", path.name)],
                                       lambda: [("close", "Close")], lambda _name: None)
        said = "".join(piece for _row, _label, piece in
                       (box._layout(app.screen), box._lines)[1])
        assert said == path.name
        for key in keys:
            box.draw(app.screen)
            frames.append(box._handle(key))
        assert frames[-1] == "close" and set(frames[:-1]) == {app._CONTINUE}
        assert box.top == box._last
    finally:
        app.ws.close(discard=True)
