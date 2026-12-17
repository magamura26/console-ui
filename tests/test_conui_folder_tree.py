import os
import threading
from pathlib import Path

import pytest

from console_ui.app import App
from console_ui.dialogs import _FileDialog
from console_ui.folder_tree import FolderTree


def dialog(path, mode):
    d = _FileDialog(App(), "Test", path, mode, None)
    d.place(d.app.screen)
    if d.tree:
        finish(d.tree)
        d.project()
    return d


def finish(tree):
    tree.worker.join(2)
    assert not tree.worker.is_alive()
    assert tree.poll()


def click(d, index, button=0, x=8):
    event = ("MOUSE_DOWN", d.lb.x + x, d.lb.y + index - d.lb.top, button)
    result = d.handle(event)
    d.handle(("MOUSE_UP", *event[1:]))
    return result


@pytest.mark.parametrize("mode", ["open", "save"])
def test_double_click(tmp_path, mode):
    child = tmp_path / "árvíz"
    child.mkdir()
    f = child / "test.txt"
    f.touch()
    d = dialog(tmp_path, mode)
    d.focus = 1
    d.pi.value = "draft.md"
    d.remember()
    click(d, 1)
    click(d, 1)
    assert Path(d.m.cwd) == child
    if mode == "save":
        assert Path(d.pi.value) == child / "draft.md"
    click(d, 1)
    assert click(d, 1) == str(f)
    click(d, 0)
    click(d, 0)
    assert Path(d.m.cwd) == tmp_path


def test_click_history(tmp_path):
    for i in range(32):
        (tmp_path / f"{i:02}.txt").touch()
    d = dialog(tmp_path, "open")
    stay = d.app._CONTINUE
    for i in (1, 2, 1):
        assert click(d, i) is stay
    click(d, 1, 2)
    assert click(d, 1) is stay
    d.rescan()
    assert click(d, 1) is stay
    d.handle(("MOUSE_DRAG", d.lb.x + 2, d.lb.y + 1, 0))
    assert click(d, 1) is stay
    click(d, 1, x=d.lb.w - 1)
    assert click(d, 1) is stay
    d.lb.top = 10
    assert click(d, 11) is stay
    assert click(d, 11) == str(tmp_path / "10.txt")
    assert click(d, 11) is stay


def test_folder_navigation(tmp_path):
    child = tmp_path / "child"
    child.mkdir()
    d = dialog(tmp_path, "dir")
    assert d.handle("ENTER") == str(tmp_path)
    click(d, 1)
    assert d.press("select") == str(child)
    click(d, 1)
    assert click(d, 1) is d.app._CONTINUE
    finish(d.tree)
    d.project()
    assert d.handle("ENTER") == str(child)
    d.press("up")
    assert d.handle("ENTER") == str(tmp_path)
    d.handle("LEFT")
    assert len(d.nodes) == 1
    d.handle("RIGHT")
    assert len(d.nodes) == 2


def test_scans_only_requested_levels(tmp_path):
    start = tmp_path / "start"
    child = start / "test"
    (child / "nested").mkdir(parents=True)
    calls = []

    def scan(path):
        calls.append(Path(path))
        return os.scandir(path)

    t = FolderTree(start, scan)
    root = t.root
    t.enter(root)
    finish(t)
    t.enter(next(iter(root.children.values())))
    finish(t)
    t.up()
    t.up()
    finish(t)
    assert root.parent is t.root and root in t.root.children.values()
    assert calls == [start, child, tmp_path]


def test_cancel_blocked_scan(tmp_path):
    started, release = threading.Event(), threading.Event()

    def scan(path):
        started.set()
        release.wait(5)
        return os.scandir(path)

    d = dialog(tmp_path, "dir")
    d.tree = FolderTree(tmp_path, scan)
    d.tree.enter(d.tree.root)
    d.project(d.tree.root)
    try:
        assert started.wait(2)
        assert d.handle("ENTER") == str(tmp_path)
        assert d.handle("ESCAPE") is d.app._CONTINUE
        assert d.handle("ESCAPE") is None
    finally:
        release.set()
        d.tree.worker.join(2)
    assert not d.tree.poll()


def test_retry_page_and_links(tmp_path):
    for name in "abc":
        (tmp_path / name).mkdir()
    try:
        (tmp_path / "cycle").symlink_to(tmp_path, target_is_directory=True)
    except OSError:
        pass

    def denied(path):
        raise PermissionError("test")

    t = FolderTree(tmp_path, denied, page_size=2)
    t.enter(t.root)
    finish(t)
    assert t.root.state == "error"
    t.scanner = os.scandir
    t.expand(t.root)
    assert t.results.get(timeout=2)[0] == "partial"
    t.stop()
    t.worker.join(2)
    t.expand(t.root)
    batch = t.results.get(timeout=2)
    t.results.put(batch)
    t.poll()
    assert len(t.root.children) == 2
    t.expand(t.root)
    finish(t)
    assert len(t.root.children) == 3


def test_typed_leaf_and_blank_click(tmp_path):
    d = dialog(tmp_path, "save")
    assert click(d, 5) is d.app._CONTINUE
    assert click(d, 5) is d.app._CONTINUE
    d.handle("TAB")
    d.handle(("PASTE", "notes.md"))
    assert d.handle("ENTER") == str(tmp_path / "notes.md")
    assert not (tmp_path / "notes.md").exists()


def test_root_and_cancel(tmp_path):
    root = Path(tmp_path.anchor)
    tree = FolderTree(root)
    assert tree.up() is tree.root and tree.active is None
    d = dialog(tmp_path, "dir")
    assert d.press("cancel") is None


def test_disclosure_never_accepts(tmp_path):
    (tmp_path / "a").mkdir()
    d = dialog(tmp_path, "dir")
    assert click(d, 1, x=3) is d.app._CONTINUE
    assert d.tree.current is d.tree.root
    node = d.nodes[1][0]
    assert node.expanded
    worker = d.tree.worker
    click(d, 1, x=3)
    worker.join(2)
    assert not node.expanded and not d.tree.poll()
