import pytest
from apps.convu.app import ViewerApp
from console_ui.testing import Harness


@pytest.mark.parametrize(
    "a,b",
    [(b"", b""), (b"", b"hello"), (b"\x00a", b"\0ab"), (b"\xff", b"text"), (b"a\nb", b"a\nc")],
)
def test_pair(tmp_path, a, b):
    paths = tmp_path / "a.txt", tmp_path / "b.txt"
    for p, data in zip(paths, (a, b)):
        p.write_bytes(data)
    app = ViewerApp(paths, True)
    h = Harness(app)
    assert app.diff.change_count() == int(a != b)
    h.frame()
    app.diff.switch()
    assert app.diff.mode == "unified"
    h.frame()
    app.pair(app.ws.docs[1])
    h.frame()
    app.unpair()
    assert app.ws.active is app.ws.docs[0]
    app.shutdown()


def test_hunks(tmp_path):
    a, b = tmp_path / "a.md", tmp_path / "b.md"
    a.write_text("# A\na\nb\n" + "same\n" * 20 + "z")
    b.write_text("# B\na\nc\n" + "same\n" * 20 + "d")
    app = ViewerApp([a, b])
    assert app.ws.active.state.mode == "markdown"
    app.pair(app.ws.docs[1], True)
    d = app.diff
    d.jump(1)
    assert d.current == 0
    d.jump(1)
    assert d.current == 2
    d.fit((0, 0, 40, 12))
    assert d.current == 2 and d.mode == "unified"
    d.jump(-1)
    assert d.current == 0
    app.shutdown()
