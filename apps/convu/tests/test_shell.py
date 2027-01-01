import pytest
from console_ui.testing import Harness
from apps.convu.app import ViewerApp
from apps.convu.__main__ import main


def about_box(app, version):
    import console_ui

    core = app.core_text()
    assert core.startswith("Rust v" if console_ui.core_backend() == "rust" else "pure Python v")
    rows = [
        "The Console UI Viewer",
        f"ConVU:       v{version}",
        f"Console UI:  v{console_ui.__version__}",
    ]
    lines = app.about_lines()
    assert lines[:3] == rows and lines[-1] == "(c) 2026 by dprezzz of DEF IT"
    assert lines[3].startswith("Core:        ")
    assert " ".join(line[13:] for line in lines[3:-1]) == core
    return lines


def test_the_system_menu_is_first():
    app = ViewerApp()
    try:
        label, items = app.menus()[0]
        assert label == app.SYSTEM_MENU_LABEL
        assert [it["action_id"] for it in items if not it.get("sep")] == [
            "app.help", "app.theme", "app.language", "app.fps", "app.uncapped", "app.about", "app.quit"
        ]
        assert items[-1]["label"] == "&Quit  F10"
    finally:
        app.shutdown()


def test_system_about(monkeypatch):
    from apps.convu import __version__
    from console_ui import dialogs

    app = ViewerApp()
    assert app.title == f"ConVU {__version__} Viewer & Editor"
    shown = []
    monkeypatch.setattr(
        dialogs, "buttons_box", lambda app, title, body, *a, **kw: shown.append((body, kw["picture"]))
    )
    app.run_action("app.about")
    assert shown == [
        (
            about_box(app, __version__),
            "CONVU",
        )
    ]


def _picture_at(scr, app, name):
    """Where the picture of logo ``name`` is on ``scr``, drawn with quarter
    blocks in its largest room, or None."""
    from console_ui import logo
    from console_ui.screen import Screen
    from console_ui.themes import part
    from console_ui.widgets_image import Image
    cols, rows = 50, 23
    want = Screen(cols, rows)
    Image(0, 0, cols, rows, source=logo.picture(name, 256), mode="quad",
          bg=part(app.palette, "dialog", "bg")).draw(want, app.palette, app, False)

    def row(s, x, y):
        i = s._i(x, y)
        return s.ch[i:i + cols], s.fg[i:i + cols], s.bg[i:i + cols]

    for y in range(scr.rows - rows + 1):
        for x in range(scr.cols - cols + 1):
            if all(row(scr, x, y + r) == row(want, 0, r) for r in range(rows)):
                return x, y
    return None


def test_about_box_shows_the_convu_logo(monkeypatch):
    from console_ui import keyboard
    from console_ui.screen import Screen

    monkeypatch.setenv("CONUI_GRAPHICS", "cells")
    app = ViewerApp()
    try:
        app._apply_resize(120, 36)
        shots, keys = [], ["ENTER"]

        def repaint():
            scr = Screen(app.cols, app.rows)
            scr.clear()
            app.overlay(scr)
            shots.append(scr)

        monkeypatch.setattr(app, "repaint", repaint)
        monkeypatch.setattr(keyboard, "pump_input", lambda *a, **k: [keys.pop(0)])
        app.run_action("app.about")
        assert len(shots) == 1 and not keys
        assert _picture_at(shots[0], app, "CONVU") is not None
        assert _picture_at(shots[0], app, "ConsoleUI") is None
        text = "\n".join("".join(shots[0].ch[shots[0]._i(x, y)] for x in range(120)) for y in range(36))
        assert all(line in text for line in app.about_lines())
    finally:
        app.shutdown()


@pytest.mark.parametrize("extension", ["py", "toml", "json"])
@pytest.mark.parametrize("wrap", [True, False])
def test_highlighted_page_past_plain_and_empty_lines(tmp_path, extension, wrap):
    p = tmp_path / ("sample." + extension)
    lines = ["", "  ", ""] + [f'"row {i}"' for i in range(40)]
    p.write_text("\n".join(lines))
    app = ViewerApp([p])
    try:
        view = app.ws.active.view
        assert view.syntax
        view.set_wrap(wrap)
        harness = Harness(app, (60, 15))
        first = harness.key()
        assert first.row(11).startswith('│"row 6"')
        scrolled = harness.key(("MOUSE_WHEEL_DOWN", 8, 6, 0))
        for i in range(10):
            assert scrolled.row(i + 2).startswith(f'│"row {i}"')
    finally:
        app.shutdown()


def test_single_tab_frame_and_tile_roundtrip(tmp_path):
    a, b = tmp_path / "wide.txt", tmp_path / "notes.md"
    a.write_text("x" * 58)
    b.write_text("# Notes")
    app = ViewerApp([a, b])
    try:
        h = Harness(app, (60, 15))
        assert h.key().row(2)[1:59] == "x" * 58
        h.key("CTRL_PGDN")
        assert app.ws.active.widget.frame == "none"
        app.run_action("convu.tile")
        assert all(d.widget.frame == "box" for d in app.ws.docs)
        h.key("ESCAPE")
        assert all(d.widget.frame == "none" for d in app.ws.docs)
    finally:
        app.shutdown()


def test_usage(tmp_path):
    with pytest.raises(SystemExit) as exc:
        main(["--diff", "one"])
    assert exc.value.code == 2
    assert main([str(tmp_path / "missing")]) == 1


def test_directory_and_duplicate_names(tmp_path):
    path = tmp_path / "a.txt"
    path.write_text("first")
    folder = tmp_path / "sub"
    folder.mkdir()
    other = folder / "a.txt"
    other.write_text("second")
    app = ViewerApp([path, folder])
    visited = []

    def choose(title, start):
        visited.append(start)
        return other

    app.file_dialog = choose
    Harness(app).key()
    assert visited == [folder]
    assert len({app.ws.label(d) for d in app.ws.docs}) == 2
    app.shutdown()


@pytest.mark.parametrize("size", [(40, 12), (80, 24), (120, 36)])
def test_commands(tmp_path, size):
    a, b = tmp_path / "foo.json", tmp_path / "bar.md"
    a.write_text('{"value": 20}')
    b.write_text("# Hello")
    app = ViewerApp()
    h = Harness(app, size)
    app.file_dialog = lambda *a, **k: None
    h.key("CTRL_O")
    assert not app.ws.active
    for p in (a, b):
        app.file_dialog = lambda *a, **k: p
        f = h.key("CTRL_O")
        assert f.row(0).strip().startswith("≡") and f.row(0).count("≡") == 1
    assert app.ws.active.widget is app.ws.active.preview
    app.run_action("convu.source")
    assert app.ws.active.widget is app.ws.active.view
    h.key("CTRL_PGUP", "F4")
    assert app.ws.active.view.hex
    h.key("F4", "F2", "F5")
    assert not app.ws.active.view.wrap
    app.run_action("convu.tile")
    assert app.ws.pair
    h.key("TAB", "F4")
    assert app.ws.docs[1].view.hex
    h.key("ESCAPE")
    app.run_action("convu.diff")
    assert app.diff
    h.key("n", "m")
    assert app.diff.mode == "unified"
    h.key("ESCAPE", "F3", "CTRL_W")
    assert not app.ws.docs
    assert app.action_keys("app.menu")[0] == "F9"
    assert app.action_keys("app.quit")[0] == "F10"
    app.shutdown()


def test_tabs_mouse_and_theme(tmp_path):
    a, b = tmp_path / "first", tmp_path / "second"
    a.write_text("A")
    b.write_text("B")
    app = ViewerApp([a, b])
    h = Harness(app)
    h.key()
    app.set_theme("ayu-light")
    x = app.tabs.tab_spans()[1][0]
    h.key(("MOUSE_DOWN", x, app.tabs.y, 0))
    assert app.ws.active.name == "second"
    app.shutdown()


def test_real_search_keyboard(tmp_path):
    p = tmp_path / "find.txt"
    p.write_text("same name name")
    app = ViewerApp([p])
    h = Harness(app)
    h.key("F7", *"name", "ENTER")
    d = app.ws.active
    assert d.state.query == "name"
    assert d.view.match == (5, 9)
    h.key("SHIFT_F7")
    assert d.view.match == (10, 14)
    h.key("F7", *"same", "ENTER")
    assert d.state.query == "same"
    h.key("F9", "ESCAPE")
    assert app.ws.active is d
    app.shutdown()


def test_editor_keys_and_quit(tmp_path):
    p = tmp_path / "draft.py"
    app = ViewerApp([p], edit=True)
    h = Harness(app)
    doc = app.ws.active
    assert not p.exists()
    text = "fFmhne/g? N"
    frame = h.key(*text, "CTRL_C")
    assert "* draft.py" in frame.text() and doc.dirty
    assert doc.buffer.read(0, 100) == text.encode()
    h.key("F4")
    assert doc.view.hex and doc.view.source.read(0, 100) == text.encode()
    h.key("F4", "F6")
    assert doc.state.mode == "source"
    h.key("F6", "F2")
    assert p.read_bytes() == text.encode() and not doc.dirty
    h.key("x", "CTRL_Z")
    assert not doc.dirty
    h.key("CTRL_Y")
    assert doc.dirty
    app.choose = lambda *a: 2
    for key in ("F10", "CTRL_Q", "CTRL_W"):
        h.key(key)
        assert not doc.closed and doc.dirty
    app.choose = lambda *a: 1
    app.run_action("app.quit")
    assert doc.closed


def test_edit_tile_focus(tmp_path):
    paths = [tmp_path / "a.txt", tmp_path / "b.txt"]
    app = ViewerApp(paths, edit=True)
    app.run_action("convu.tile")
    h = Harness(app)
    h.key("a", ("MOUSE_DOWN", 60, 4, 0), ("MOUSE_UP", 60, 4, 0), "b", "CTRL_S")
    assert not paths[0].exists() and paths[1].read_bytes() == b"b"
    h.key("CTRL_TAB", "F2")
    assert paths[0].read_bytes() == b"a"
    app.shutdown()


def test_markdown_and_new(tmp_path):
    p = tmp_path / "draft.md"
    p.write_bytes(b"# Hello")
    app = ViewerApp([p])
    h = Harness(app, (60, 14))
    h.key("F6")
    assert app.run_action("convu.live")
    assert "Hello" in h.key("F8").text()
    h.key("F8", "CTRL_N")
    assert app.ws.active.untitled
    app.file_dialog = lambda *a, **k: None
    h.key("a", "CTRL_S")
    assert app.ws.active.dirty
    app.workspace.dispose(discard=True)


def test_edit_binary(tmp_path):
    p = tmp_path / "test.bin"
    p.write_bytes(b"a\0b")
    app = ViewerApp([p], edit=True)
    Harness(app).key("F6")
    assert not app.ws.active.can_edit and app.ws.active.buffer is None
    app.shutdown()


def test_editor_wheel_and_live_split(tmp_path):
    p = tmp_path / "long.md"
    p.write_bytes(b"# Title\n\n" + b"line\n\n" * 100)
    app = ViewerApp([p], edit=True)
    h = Harness(app, (100, 25))
    pane = app.workspace.active_pane
    h.key(("MOUSE_WHEEL_DOWN", 12, 4, 0))
    assert pane.editor.top > 0
    assert app.run_action("convu.live")
    h.key()
    top = pane.editor.top
    h.key(("MOUSE_WHEEL_DOWN", 80, 5, 0))
    assert pane.live.preview.top > 0 and pane.editor.top == top
    app.shutdown()


def test_save_before_quit(tmp_path):
    p = tmp_path / "new.txt"
    app = ViewerApp([p], edit=True)
    app.choose = lambda *a: 0
    Harness(app).key("a", "b", "CTRL_Q")
    assert app.workspace.disposed and p.read_bytes() == b"ab"


def test_folder_to_open(tmp_path):
    p = tmp_path / "existing.txt"
    p.write_text("test")
    app = ViewerApp()
    calls = []

    def picker(title, start, mode="open"):
        calls.append(mode)
        if mode == "dir":
            return str(tmp_path)
        assert start == str(tmp_path)
        return str(p)

    app.file_dialog = picker
    assert app.run_action("convu.folder")
    assert calls == ["dir", "open"]
    assert app.ws.active.name == p.name
    app.shutdown()


def test_live_switch_suspend_and_cancel(tmp_path):
    p = tmp_path / "source.md"
    p.write_text("# Test")
    app = ViewerApp([p], edit=True)
    w = app.workspace
    assert w.set_mode("live")
    pane = w.active_pane
    pane.editor.insert_text("a")
    assert pane.live.timer
    w.new()
    assert not pane.live.active and not pane.live.timer
    w.select(0)
    assert pane.live.active and pane.live.preview.text == "a# Test"
    pane.editor.insert_text("b")
    assert w.dispose(discard=True)
    assert not pane.session.listeners and not pane.live


def test_markdown_commands_require_markdown(tmp_path):
    p = tmp_path / "source.py"
    p.write_text("# Comment")
    app = ViewerApp([p])
    doc = app.ws.active
    for language in ("python", "markdown"):
        doc.view.set_syntax(language)
        assert not app.workspace.invoke("preview")
        assert not app.workspace.invoke("live")
        assert not app.workspace.set_mode("markdown")
        assert doc.preview is None and doc.buffer is None
    app.shutdown()


@pytest.mark.parametrize("ext,edit", [("txt", False), ("md", False), ("py", True)])
def test_zen_mode(tmp_path, ext, edit):
    p = tmp_path / ("long-document-name-that-needs-clipping." + ext)
    p.write_text("a" * 40 + "\n" + "more\n\n" * 40)
    app = ViewerApp([p], edit=edit)
    h = Harness(app, (40, 12))
    frame = h.key("F11")
    assert frame.row(0) == "a" * 40
    assert frame.row(11).endswith("." + ext)
    assert app.tabs is None
    assert h.key(("MOUSE_WHEEL_DOWN", 4, 3, 0)).row(0) != frame.row(0)
    assert "≡" in h.key("ESCAPE").row(0) and app.tabs
    app.shutdown()
