import pytest
from console_ui.app import App
from console_ui.bytesource import ByteSource, BytesSource
from console_ui.testing import Harness

from apps.convu.core.document import DocumentModel
from apps.convu.renderers.hex_view import HexRenderer, MAX_BYTES, rows, spans, toggle


@pytest.mark.parametrize("size", [0, 1, 15, 16, 17, 256])
def test_rows(size):
    raw = bytes(range(size))
    lines = rows(raw)
    assert len(lines) == (size + 15) // 16
    for i, line in enumerate(lines):
        chunk = raw[i * 16 : i * 16 + 16]
        assert int(line[:8], 16) == i * 16
        assert bytes.fromhex(line[10:57]) == chunk
        assert line[59] == line[-1] == "|"
        assert (
            line[60:-1].rstrip()
            == "".join(chr(b) if 32 <= b <= 126 else "." for b in chunk).rstrip()
        )
        assert not spans(raw, raw, i)


def test_changed_and_missing():
    data = b"x" * 16 + b"A\0"
    line = rows(data)[1]
    changed = spans(data, b"x" * 16 + b"B", 1)
    assert [line[a:b] for a, b, _ in changed] == ["41", "00", "A", "."]
    with pytest.raises(ValueError):
        rows(bytes(MAX_BYTES + 1))


def test_round_trip():
    doc = DocumentModel("demo.txt", BytesSource(b"x" * 21 + b"\n" + b"abc\n" * 500))
    try:
        doc.view.set_wrap(False)
        doc.view.goto_offset(22)
        doc.view.hscroll = 3
        assert toggle(doc).hex
        view = toggle(doc)
        assert not view.hex and not view.wrap
        assert view.top == 22 and view.hscroll == 3
    finally:
        doc.close()


def test_sparse_narrow():
    class Sparse(ByteSource):
        _size = 2**33

        def read(self, off, n):
            assert 0 <= n <= 65536
            return bytes(min(n, self.size - off))

    doc = DocumentModel("huge.bin", Sparse())
    try:
        app = App(cols=24, rows=12)
        view = app.add(HexRenderer().widget(doc))
        view.w = 22
        view.goto_offset(2**32 + 64)
        frame = Harness(app).frame()
        assert view.top >= 2**32
        assert f"{view.top:X}" in frame.text().upper()
    finally:
        doc.close()
