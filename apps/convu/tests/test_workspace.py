from apps.convu.app import ViewerApp
from console_ui.testing import Harness


def test_tabs(tmp_path):
    a = tmp_path / "a.txt"
    a.write_text("first line\nsecond line")
    b = tmp_path / "b.txt"
    b.write_text("other")
    app = ViewerApp([a, b, a, tmp_path / "missing"])
    assert app.errors and len(app.ws.docs) == 2
    v = app.ws.active.view
    v.line_numbers = v.show_whitespace = True
    v.selection = (0, 3)
    h = Harness(app)
    assert "1 first·line" in h.frame().text()
    app.select(1)
    assert "other" in h.frame().text()
    app.ws.close()
    assert app.ws.active.view is v
    app.shutdown()
    a.unlink()
