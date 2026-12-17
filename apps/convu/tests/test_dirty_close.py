from console_ui.app import App
from apps.convu.embed import DocumentWorkspace, DocumentHost


def test_cancel_second(tmp_path):
    app = App()
    w = DocumentWorkspace(DocumentHost(app), features={"editor", "viewer"})
    for text in ("one", "two"):
        w.new()
        w.active_pane.editor.insert_text(text)
    decisions = iter((1, 2, 0, 0, 1))
    app.choose = lambda *a: next(decisions)
    app.file_dialog = lambda *a, **k: None
    results = []
    w.request_close(results.append)
    assert results == [False] and w.ws.active is w.ws.docs[1]
    assert all(d.dirty and not d.closed for d in w.ws.docs)
    w.request_close(results.append)
    assert results == [False, False] and w.ws.active is w.ws.docs[0]
    target = tmp_path / "first"
    app.file_dialog = lambda *a, **k: target
    w.request_close(results.append)
    assert results == [False, False, True]
    assert not w.ws.docs and target.read_bytes() == b"one"
