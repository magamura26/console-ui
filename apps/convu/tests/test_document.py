from apps.convu.core.document import DocumentModel
from console_ui.bytesource import BytesSource


def test_sample():
    for data, binary in [
        (b"", False),
        (b"\x00", True),
        (b"\xff", True),
        (b"a" * 65535 + "é".encode(), False),
    ]:
        doc = DocumentModel("test.txt", BytesSource(data))
        assert doc.binary == binary
        doc.close()
        doc.close()
