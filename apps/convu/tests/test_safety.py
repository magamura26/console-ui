import random

from console_ui.testing import Harness
from apps.convu.app import ViewerApp


def test_untrusted_files(tmp_path):
    rng = random.Random(1837)
    a, b = tmp_path / "example.md", tmp_path / "second"
    for n in range(24):
        a.write_bytes(b"\x1b]52;c;bad\x07" + rng.randbytes(n * 10))
        b.write_bytes(b"\0" + rng.randbytes(n))
        app = ViewerApp([a, b])
        h = Harness(app)
        assert "\x1b" not in h.frame().text()
        app.pair(app.ws.docs[1], True)
        assert "\x1b" not in h.frame().text()
        app.shutdown()
        a.unlink()
        b.unlink()


def test_overflow(tmp_path):
    paths = [tmp_path / ("long-file-name-%d.txt" % n) for n in range(16)]
    for p in paths:
        p.write_text("test")
    app = ViewerApp(paths)
    h = Harness(app, (40, 12))
    h.key()
    app.select(15)
    assert "15.txt" in h.frame().row(1)
    app.shutdown()
