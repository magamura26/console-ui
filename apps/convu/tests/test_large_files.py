from console_ui.testing import Harness
from console_ui.bytesource import LocalSource
from apps.convu.app import ViewerApp


def test_sparse_file(tmp_path, monkeypatch):
    path = tmp_path / "large.txt"
    with path.open("wb") as stream:
        stream.write(b"hello world\n" * 10000)
        stream.seek(350 * 1024 * 1024)
        stream.write(b"end")
    reads = []
    original = LocalSource.read

    def counted(self, off, n):
        reads.append(n)
        return original(self, off, n)

    monkeypatch.setattr(LocalSource, "read", counted)
    app = ViewerApp([path])
    assert "hello world" in Harness(app).frame().text()
    assert sum(reads) < 1024 * 1024
    app.shutdown()
    path.unlink()


def test_limits_and_reload(tmp_path):
    a, b = tmp_path / "giant.txt", tmp_path / "other"
    a.write_bytes(b"a" * 2500000)
    b.write_bytes(b"b")
    app = ViewerApp([a, b], True)
    assert app.ws.pair and app.diff is None
    h = Harness(app)
    h.frame()
    app.unpair()
    doc = app.ws.active
    for data in [b"new", b"new line\nmore", b""]:
        a.write_bytes(data)
        doc.view.refresh()
        assert doc.view.size == len(data)
    app.reload(doc)
    assert doc.closed
    app.shutdown()


def test_late_binary_bytes_remain_read_only(tmp_path):
    p = tmp_path / "misleading.txt"
    p.write_bytes(b"a" * 80000 + b"\xff")
    app = ViewerApp([p], edit=True)
    doc = app.ws.active
    assert doc.binary and not doc.can_edit and doc.buffer is None
    assert doc.pending is None
    app.shutdown()
