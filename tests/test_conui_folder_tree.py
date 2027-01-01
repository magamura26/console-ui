import contextlib
import os
import stat
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from console_ui.filesource import NotFollowed, _names
from console_ui.folder_tree import FolderTree

from files_fakes import Links


def finish(tree):
    tree.worker.join(2)
    assert not tree.worker.is_alive()
    assert tree.poll()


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


def test_up_at_the_root(tmp_path):
    root = Path(tmp_path.anchor)
    tree = FolderTree(root)
    assert tree.up() is tree.root and tree.active is None


# ---- several roots -----------------------------------------------------------
class Entry:
    """What a scanner yields, without a disk behind it."""

    def __init__(self, folder, name, attributes=0):
        self.name = name
        self.path = os.path.join(folder, name)
        self.info = SimpleNamespace(st_ino=0, st_dev=0, st_file_attributes=attributes)

    def is_dir(self, follow_symlinks=True):
        return True

    def stat(self, follow_symlinks=True):
        return self.info


class Disk:
    """A scanner over ``{folder: names}`` that records its calls. A folder in
    ``gates`` answers only when its event is set."""

    def __init__(self, folders):
        self.folders = {os.path.normcase(str(k)): v for k, v in folders.items()}
        self.calls = []
        self.gates = {}
        self.blocked = threading.Event()

    def __call__(self, path):
        self.calls.append(path)
        gate = self.gates.get(path)
        if gate:
            self.blocked.set()
            gate.wait(5)
        names = self.folders.get(os.path.normcase(path), [])
        if isinstance(names, OSError):
            raise names
        return contextlib.nullcontext([Entry(path, name) for name in names])


def step(tree):
    """Wait for one answer of the running scan and take it."""
    end = time.monotonic() + 5
    while not tree.poll():  # it starts a scan that waits for an old worker, too
        assert time.monotonic() < end
        with tree.results.not_empty:
            tree.results.not_empty.wait_for(lambda: tree.results.queue, 0.01)


def settle(tree):
    """Poll until nothing runs and no parent waits."""
    tree.poll()
    while tree.waiting or (tree.active and tree.active.state == "loading"):
        if tree.active and tree.active.state == "loading":
            step(tree)
        else:  # the workers of the stopped parents have not ended yet
            tree.waiting[0].worker.join(2)
            assert tree.poll()


def shown(tree):
    return [(os.path.basename(n.path) or n.path, depth, action) for n, depth, action in tree.rows()]


def chain(tmp_path):
    """tmp/a/b as strings, outermost first. The folders exist."""
    b = tmp_path / "a" / "b"
    b.mkdir(parents=True)
    return str(tmp_path), str(b.parent), str(b)


def test_reveal_loads_start_first_then_parents(tmp_path):
    top, a, b = chain(tmp_path)
    disk = Disk({top: ["z", "a", "A0"], a: ["c", "b", "a"], b: ["x"]})
    disk.gates[b] = threading.Event()
    t = FolderTree(b, disk, roots=[top])
    name = tmp_path.name
    try:
        assert t.current.path == b and t.root is t.roots[0] and not t.quiet
        assert not t.poll()
        assert shown(t) == [(name, 0, False), ("a", 1, False), ("b", 2, False)]
    finally:
        disk.gates[b].set()
    step(t)
    assert t.active.path == a and t.quiet
    start = t.current
    settle(t)
    assert disk.calls == [b, a, top]
    assert not t.quiet and t.current is start
    assert shown(t) == [
        (name, 0, False), ("a", 1, False), ("a", 2, False), ("b", 2, False), ("x", 3, False),
        ("c", 2, False), ("A0", 1, False), ("z", 1, False)]


def test_opening_a_folder_pauses_the_parents(tmp_path):
    top, a, b = chain(tmp_path)
    disk = Disk({top: ["a", "z"], a: ["b", "c"], b: ["x"]})
    gate = disk.gates[a] = threading.Event()
    t = FolderTree(b, disk, roots=[top])
    try:
        step(t)
        parent = t.active
        assert parent.path == a and t.quiet
        assert disk.blocked.wait(2)
        other = next(iter(t.current.children.values()))
        t.expand(other)
        assert t.active is other and not t.quiet
        assert not any(action for _n, _d, action in shown(t))
        step(t)
        assert other.state == "loaded"
        assert t.active is t.root and t.quiet and t.waiting == [parent]
        step(t)
        assert not t.poll() and t.waiting == [parent]
    finally:
        gate.set()
    settle(t)
    assert disk.calls == [b, a, other.path, top, a]
    assert [n.state for n in (t.root, parent, other)] == ["loaded"] * 3


def test_a_blocked_parent_keeps_one_thread(tmp_path):
    top, a, b = chain(tmp_path)
    disk = Disk({top: ["a", "z"], a: ["b"], b: "0123456789"})
    gate = disk.gates[top] = threading.Event()
    before = set(threading.enumerate())
    t = FolderTree(b, disk, roots=[top])
    try:
        step(t)
        step(t)
        assert t.active is t.root and disk.blocked.wait(2)
        for node in list(t.current.children.values()):
            t.enter(node)
            step(t)
            assert node.state == "loaded" and t.waiting == [t.root]
            t.worker.join(2)
        assert not t.poll() and t.active is None
        left = {x for x in threading.enumerate() if x.name == "folder-picker"} - before
        assert len(left) == 1 and disk.calls.count(top) == 1
    finally:
        gate.set()
    settle(t)
    assert t.root.state == "loaded" and disk.calls.count(top) == 2
    assert [n.path for n in t.root.children.values()] == [a, os.path.join(top, "z")]


def test_stopped_parent_waits_and_loads_later(tmp_path):
    top, a, b = chain(tmp_path)
    disk = Disk({top: ["a"], a: ["b", "c"]})
    gate = disk.gates[a] = threading.Event()
    t = FolderTree(b, disk, roots=[top])
    try:
        step(t)
        assert t.stop() and t.active is None and not t.quiet
        assert [n.path for n in t.waiting] == [a, top]
    finally:
        gate.set()
    settle(t)
    assert t.current.parent.state == t.root.state == "loaded"


def test_opening_the_loading_parent_makes_it_the_users(tmp_path):
    top, a, b = chain(tmp_path)
    disk = Disk({top: ["a"], a: ["b", "c"]})
    gate = disk.gates[a] = threading.Event()
    t = FolderTree(b, disk, roots=[top])
    try:
        step(t)
        parent = t.active
        t.collapse(parent)
        assert t.active is parent and t.quiet
        t.enter(parent)
        assert t.active is parent and not t.quiet and parent.expanded
    finally:
        gate.set()
    settle(t)
    assert disk.calls == [b, a, top]


def test_entering_a_loaded_folder_does_not_restart_a_parent(tmp_path):
    top, a, b = chain(tmp_path)
    disk = Disk({top: ["a"], a: ["b"]})
    gate = disk.gates[a] = threading.Event()
    t = FolderTree(b, disk, roots=[top])
    try:
        step(t)
        t.enter(t.current)
        assert t.active.path == a and t.quiet
    finally:
        gate.set()
    settle(t)
    assert disk.calls == [b, a, top]


def test_a_parent_with_more_than_one_page_does_not_block_the_next(tmp_path):
    top, a, b = chain(tmp_path)
    disk = Disk({top: ["a", "z"], a: ["b", "c", "d", "e", "f"]})
    t = FolderTree(b, disk, page_size=2, roots=[top])
    settle(t)
    parent = t.current.parent
    assert parent.state == "partial" and t.root.state == "loaded"
    assert [row for row in t.rows() if row[2]] == [(parent, 2, True)]

    def names():
        return [os.path.basename(n.path) for n in parent.children.values()]

    assert names() == ["b", "c", "d"]
    t.load_more(parent)
    assert t.active is parent and not t.quiet
    settle(t)
    assert parent.state == "loaded" and names() == ["b", "c", "d", "e", "f"]


def test_a_parent_with_more_pages_is_not_active(tmp_path):
    top, a, b = chain(tmp_path)
    t = FolderTree(b, Disk({top: "avwxyz", a: ["b"]}), page_size=2, roots=[top])
    settle(t)
    root = t.root
    assert root.state == "partial" and len(root.children) == 3
    assert t.active is None and not t.quiet and not t.stop()
    t.load_more(root)
    settle(t)
    assert root.state == "partial" and t.active is root and len(root.children) == 5
    t.load_more(root)
    settle(t)
    assert root.state == "loaded" and len(root.children) == 6


def test_opening_a_partial_folder_loads_no_page(tmp_path):
    top, a, b = chain(tmp_path)
    disk = Disk({b: "vwxyz"})
    t = FolderTree(b, disk, page_size=2, roots=[top])
    settle(t)
    start = t.current
    for open_it in (t.enter, t.expand):
        t.collapse(start)
        open_it(start)
        assert start.expanded and start.state == "partial" and t.active is None
    assert not t.poll() and len(start.children) == 2 and disk.calls.count(b) == 1
    t.load_more(start)
    assert t.active is start and not t.quiet
    settle(t)
    t.collapse(start)
    t.enter(start)
    assert not t.poll() and len(start.children) == 4
    assert [row for row in t.rows() if row[2]] == [(start, 3, True)]


def test_start_with_more_than_one_page_does_not_block_the_parents(tmp_path):
    top, a, b = chain(tmp_path)
    t = FolderTree(b, Disk({b: "xyz"}), page_size=2, roots=[top])
    settle(t)
    assert t.current.state == "partial" and len(t.current.children) == 2
    assert t.root.state == t.current.parent.state == "loaded"


def test_start_outside_the_roots_adds_a_root(tmp_path):
    top, a, b = chain(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    disk = Disk({tmp_path.anchor: ["zz"]})
    t = FolderTree(b, disk, roots=[other])
    settle(t)
    assert [r.path for r in t.roots] == [str(other), tmp_path.anchor]
    assert t.root is t.roots[1] and t.root.state == "loaded"
    assert t.roots[0].state == "unloaded"
    assert disk.calls[0] == b and disk.calls[-1] == tmp_path.anchor
    assert str(other) not in disk.calls
    assert t.reveal(tmp_path).path == top and len(t.roots) == 2


@pytest.mark.skipif(os.name != "nt", reason="drives and shares")
def test_drives_and_shares(monkeypatch):
    real = os.stat

    def stat(path, *args, **kw):
        if str(path).startswith("\\\\server"):
            raise OSError("no such server")
        return real(path, *args, **kw)

    monkeypatch.setattr(os, "stat", stat)
    disk = Disk({"\\\\server\\share\\": ["Docs", "more"], "\\\\server\\share\\docs": ["x"]})
    t = FolderTree("\\\\server\\share\\docs", disk, roots=["C:\\", "Q:\\"])
    settle(t)
    assert [r.path for r in t.roots] == ["C:\\", "Q:\\", "\\\\server\\share\\"]
    assert shown(t)[2:] == [
        ("\\\\server\\share\\", 0, False), ("docs", 1, False), ("x", 2, False),
        ("more", 1, False)]
    assert t.reveal("\\\\SERVER\\Share") is t.roots[2]
    node = t.reveal("q:\\Films")
    settle(t)
    assert node.parent is t.roots[1] and node.path == "Q:\\Films"
    assert t.reveal("Q:\\FILMS") is node and len(t.roots[1].children) == 1
    assert len(t.roots) == 3


def test_reveal_what_is_there_keeps_the_nodes(tmp_path):
    top, a, b = chain(tmp_path)
    disk = Disk({top: ["a"], a: ["b", "c"], b: ["x"]})
    t = FolderTree(b, disk, roots=[top, top])
    settle(t)
    assert len(t.roots) == 1
    start = t.current
    rows = shown(t)
    t.collapse(t.root)
    assert t.reveal(b) is start and t.active is None and not t.waiting
    assert shown(t) == rows and len(disk.calls) == 3
    c = t.reveal(os.path.join(a, "c"))
    assert c is start.parent.children[os.path.normcase(c.path)] and t.current is c
    settle(t)
    assert disk.calls[3:] == [c.path]


def test_reveal_what_the_listing_does_not_have(tmp_path):
    t = FolderTree(tmp_path, roots=[tmp_path])
    settle(t)
    (tmp_path / "late").mkdir()
    gone = t.reveal(tmp_path / "nowhere" / "gone")
    settle(t)
    assert gone.state == gone.parent.state == "error" and gone.error
    assert shown(t)[1:] == [("nowhere", 1, False), ("gone", 2, False)]
    hidden = tmp_path / ".cache" / "x"
    hidden.mkdir(parents=True)
    t = FolderTree(hidden, roots=[tmp_path])
    settle(t)
    assert shown(t)[1:] == [(".cache", 1, False), ("x", 2, False), ("late", 1, False)]


def test_reveal_leaves_a_page_of_the_target_alone(tmp_path):
    disk = Disk({tmp_path: "vwxyz"})
    t = FolderTree(tmp_path, disk, page_size=2, roots=[tmp_path])
    settle(t)
    assert t.reveal(tmp_path).state == "partial"
    assert not t.poll() and len(t.root.children) == 2


def test_hidden_option(tmp_path):
    for name in (".git", "src"):
        (tmp_path / name).mkdir()
    for hidden, names in ((False, ["src"]), (True, [".git", "src"])):
        t = FolderTree(tmp_path, roots=[tmp_path], hidden=hidden)
        settle(t)
        assert [row[0] for row in shown(t)[1:]] == names


def test_hidden_attribute(tmp_path):
    def scan(path):
        return contextlib.nullcontext([Entry(path, "AppData", 0x12), Entry(path, "src", 0x10)])

    t = FolderTree(tmp_path, scan, roots=[tmp_path])
    settle(t)
    assert [row[0] for row in shown(t)[1:]] == ["src"]
    t.hidden = True
    t.reload(t.root)
    settle(t)
    assert [row[0] for row in shown(t)[1:]] == ["AppData", "src"]


def test_a_node_knows_that_it_is_hidden(tmp_path):
    def scan(path):
        return contextlib.nullcontext([
            Entry(path, "AppData", 0x12), Entry(path, "src", 0x10), Entry(path, ".git")])

    t = FolderTree(tmp_path, scan, roots=[tmp_path], hidden=True)
    settle(t)
    assert {os.path.basename(n.path): n.hidden for n in t.root.children.values()} == {
        "AppData": True, "src": False, ".git": True}
    # one that was revealed was asked for
    t = FolderTree(tmp_path / ".git", scan, roots=[tmp_path], hidden=True)
    settle(t)
    assert not t.current.hidden


@pytest.mark.parametrize("links, asked, stays", [
    (True, ["listed", "shown"], True), (lambda path: True, ["shown"], False),
    (False, [], None)])
def test_reload_finds_links_in_the_place_of_folders(tmp_path, links, asked, stays):
    """Only a folder that was revealed is still asked where it leads, and only
    when ``links`` says yes."""
    top = str(tmp_path)
    questions = []

    class Link(Entry):
        def is_dir(self, follow_symlinks=True):
            if follow_symlinks:
                questions.append(self.name)
            return follow_symlinks

        def stat(self, follow_symlinks=True):
            return Links.info(stat.S_IFLNK)

    disk = Disk({top: ["listed", "shown"], str(tmp_path / "shown"): []})
    t = FolderTree(tmp_path / "shown", disk, roots=[top], links=links)
    settle(t)
    t.scanner = lambda path: contextlib.nullcontext([Link(path, n) for n in ("listed", "shown")])
    t.reload(t.root)
    settle(t)
    assert sorted(questions) == asked
    names = [os.path.basename(child.path) for child in t.root.children.values()]
    assert sorted(names) == {True: ["listed", "shown"], False: ["shown"], None: []}[stays]


def test_a_revealed_folder_is_asked_about_again(tmp_path):
    """The start folder became a link: a function has the word, and without one
    it stays the choice of the caller."""
    top, start = str(tmp_path), str(tmp_path / "start")
    (tmp_path / "start").mkdir()
    for links, named, stays, state in ((lambda path: path != start, (), False, None),
                                       (lambda path: path == start, (), True, "loaded"),
                                       (False, _names(start), True, "loaded")):
        t = FolderTree(start, Disk({top: ["start"], start: []}), roots=[top], links=links,
                       named=named)
        settle(t)
        with pytest.MonkeyPatch.context() as patch:
            found = Links({start: "dir"})
            for name in ("stat", "lstat"):
                patch.setattr(os, name, getattr(found, name))
            t.scanner = found.scandir
            node = t.current
            t.reload(t.root)
            settle(t)
            assert (node in t.root.children.values()) is stays
            if stays:
                t.reload(node)
                settle(t)
                assert node.state == state
            else:
                t.reload(node)
                settle(t)
                assert isinstance(node.why, NotFollowed) and found.asked == []


def test_reload_sees_a_new_folder(tmp_path):
    top, a, b = chain(tmp_path)
    t = FolderTree(b, roots=[top])
    settle(t)
    parent = t.current.parent
    os.rmdir(b)
    new = os.path.join(a, "new")
    os.mkdir(new)
    t.reload(parent)
    assert t.active is parent and not t.quiet
    settle(t)
    assert t.current is parent
    assert [row[0] for row in shown(t)[1:]] == ["a", "new"]


def test_reveal_in_a_folder_that_reloads(tmp_path):
    top, a, b = chain(tmp_path)
    disk = Disk({top: ["a"], a: ["b", "new"]})
    t = FolderTree(b, disk, roots=[top])
    settle(t)
    parent = t.current.parent
    gate = disk.gates[a] = threading.Event()
    t.reload(parent)
    try:
        assert disk.blocked.wait(2)
        new = t.reveal(os.path.join(a, "new"))
        step(t)
        assert new.state == "loaded" and t.active is None and t.waiting == [parent]
    finally:
        gate.set()
    settle(t)
    assert [row[0] for row in shown(t)[1:]] == ["a", "b", "new"]
    assert t.current is new


def test_reload_keeps_the_parents_that_wait_below(tmp_path):
    top, a, b = chain(tmp_path)
    disk = Disk({top: ["a"], a: ["b", "c"]})
    disk.gates[b] = threading.Event()
    t = FolderTree(b, disk, roots=[top])
    start = t.current
    try:
        assert disk.blocked.wait(2)
        t.reload(t.root)
        assert [p.path for p in t.waiting] == [a] and t.current is start
        settle(t)
    finally:
        disk.gates[b].set()
    assert disk.calls == [b, top, a] and t.current is start
    assert [row[0] for row in shown(t)[1:] if not row[2]] == ["a", "b", "c"]


def test_a_refresh_keeps_the_open_folders(tmp_path):
    top, a, b = chain(tmp_path)
    disk = Disk({top: ["a", "z"], a: ["b", "c"], b: ["x"]})
    t = FolderTree(b, disk, roots=[top])
    settle(t)
    start, before = t.current, shown(t)
    disk.folders[os.path.normcase(top)] = ["a", "new"]
    gate = disk.gates[top] = threading.Event()
    t.reload(t.root)
    try:
        assert disk.blocked.wait(2)
        assert shown(t) == before and t.root.state == "loading" and not t.quiet
    finally:
        gate.set()
    settle(t)
    assert [row[:2] for row in shown(t)[1:]] == [
        ("a", 1), ("b", 2), ("x", 3), ("c", 2), ("new", 1)]
    assert t.current is start and start.parent.parent is t.root
    assert disk.calls.count(a) == disk.calls.count(b) == 1


def test_a_refresh_brings_the_hidden_attribute_up_to_date(tmp_path):
    top = str(tmp_path)
    hidden = {"x", "asked", "late"}

    def scan(path):
        names = ["x", "y", "asked", "late"] if path == top else []
        return contextlib.nullcontext(
            [Entry(path, name, 0x12 if name in hidden else 0x10) for name in names])

    def flags():
        return {os.path.basename(n.path): n.hidden for n in t.root.children.values()}

    t = FolderTree(os.path.join(top, "asked"), scan, roots=[top], hidden=True)
    settle(t)
    t.reveal(os.path.join(top, "late"))  # the listing had it already
    settle(t)
    assert flags() == {"x": True, "y": False, "asked": False, "late": False}
    hidden ^= {"x", "y"}
    t.reload(t.root)
    settle(t)
    assert flags() == {"x": False, "y": True, "asked": False, "late": False}


@pytest.mark.skipif(os.name != "nt", reason="names that differ in case only are the same")
def test_a_refresh_takes_the_name_as_it_is_written_now(tmp_path):
    top, a, b = chain(tmp_path)
    disk = Disk({top: ["a"], a: ["b"], b: ["x"]})
    t = FolderTree(b, disk, roots=[top])
    settle(t)
    start = t.current
    disk.folders[os.path.normcase(top)] = ["A"]
    t.reload(t.root)
    settle(t)
    assert [row[0] for row in shown(t)[1:]] == ["A", "b", "x"]
    assert t.current is start and start.path == os.path.join(top, "A", "b")
    assert next(iter(start.children.values())).path == os.path.join(top, "A", "b", "x")


def test_a_refresh_that_fails_keeps_what_was_there(tmp_path):
    top, a, b = chain(tmp_path)
    disk = Disk({top: ["a"], a: ["b", "c"], b: ["x"]})
    t = FolderTree(b, disk, roots=[top])
    settle(t)
    parent, before = t.current.parent, shown(t)
    disk.folders[os.path.normcase(a)] = PermissionError("denied")
    t.reload(parent)
    settle(t)
    assert parent.state == "error" and "denied" in parent.error
    assert shown(t) == before
    disk.folders[os.path.normcase(a)] = ["b", "d"]
    t.expand(parent)  # what is gone goes now, too
    settle(t)
    assert parent.state == "loaded" and not parent.error
    assert [row[0] for row in shown(t)[1:]] == ["a", "b", "x", "d"]


def test_current_below_a_folder_that_is_gone(tmp_path):
    top, a, b = chain(tmp_path)
    c = os.path.join(b, "c")
    disk = Disk({top: ["a"], a: ["b"], b: ["c"]})
    disk.gates[b] = threading.Event()
    t = FolderTree(c, disk, roots=[top])
    try:
        step(t)
        assert t.active.path == b and [p.path for p in t.waiting] == [a, top]
        parent = t.current.parent.parent
        disk.folders[os.path.normcase(a)] = ["other"]
        t.reload(parent)
        assert t.current.path == c
        settle(t)
        assert t.current is parent and not t.waiting  # b waits no more: it is gone
        assert [row[0] for row in shown(t)[1:]] == ["a", "other"]
    finally:
        disk.gates[b].set()


def test_a_refresh_and_pages(tmp_path):
    disk = Disk({tmp_path: "abcde"})
    t = FolderTree(tmp_path, disk, page_size=2, roots=[tmp_path])
    settle(t)
    for _ in range(2):
        t.load_more(t.root)
        settle(t)
    assert t.root.state == "loaded"

    def names():
        return "".join(sorted(os.path.basename(n.path) for n in t.root.children.values()))

    disk.folders[os.path.normcase(str(tmp_path))] = "abdefgh"
    t.reload(t.root)
    settle(t)  # the ones that are there do not count, c may still come
    assert t.root.state == "partial" and names() == "abcdefg"
    t.stop()
    t.load_more(t.root)
    settle(t)
    assert t.root.state == "loaded" and names() == "abdefgh"


def test_a_refresh_that_was_stopped_goes_on(tmp_path):
    disk = Disk({tmp_path: "abc"})
    t = FolderTree(tmp_path, disk, roots=[tmp_path])
    settle(t)
    disk.folders[os.path.normcase(str(tmp_path))] = "bd"
    gate = disk.gates[str(tmp_path)] = threading.Event()
    t.reload(t.root)
    assert disk.blocked.wait(2) and t.stop()
    assert t.root.state == "partial" and len(t.root.children) == 3
    gate.set()
    t.load_more(t.root)
    settle(t)
    assert t.root.state == "loaded"
    assert [row[0] for row in shown(t)[1:]] == ["b", "d"]


def test_a_refresh_keeps_a_link_that_was_revealed(tmp_path):
    def scan(path):
        return contextlib.nullcontext([Entry(path, "link", 0x410), Entry(path, "src")])

    t = FolderTree(tmp_path / "link" / "src", scan, roots=[tmp_path])
    settle(t)
    start = t.current
    t.reload(t.root)
    settle(t)
    assert t.current is start and [row[0] for row in shown(t)[1:3]] == ["link", "src"]


def workers():
    return {x for x in threading.enumerate() if x.name == "folder-picker"}


def test_a_folder_that_hangs_costs_one_thread(tmp_path):
    top, a, b = chain(tmp_path)
    other = os.path.join(top, "other")
    disk = Disk({top: ["a", "other"], a: ["b", "c"], b: ["x"], other: ["y"]})
    t = FolderTree(top, disk, roots=[top])
    settle(t)
    node, free = (t.root.children[os.path.normcase(p)] for p in (a, other))
    before = workers()
    gate = disk.gates[a] = threading.Event()
    try:
        for _ in range(5):
            t.expand(node)
            if node.state == "partial":
                t.load_more(node)
            assert disk.blocked.wait(2)
            assert t.active is node and node.state == "loading" and not t.quiet
            assert not t.poll() and not t.wait(0.01)
            assert t.stop() and t.active is None and node.state == "partial"
        assert len(workers() - before) == 1 and disk.calls.count(a) == 1
        t.reload(node)  # it waits again, and another folder does not wait for it
        t.expand(free)
        settle(t)
        assert free.state == "loaded" and len(workers() - before) == 1
        t.reload(node)
    finally:
        gate.set()
    assert t.wait(5)
    assert node.state == "loaded" and len(node.children) == 2 and disk.calls.count(a) == 2


def test_reload_of_a_parent_that_was_put_off(tmp_path):
    top, a, b = chain(tmp_path)
    disk = Disk({top: ["a"], a: ["b", "c"], b: ["x"]})
    gate = disk.gates[a] = threading.Event()
    t = FolderTree(b, disk, roots=[top])
    try:
        step(t)
        assert t.active.path == a and disk.blocked.wait(2)
        parent = t.active
        t.stop()
        t.reload(parent)
        assert t.active is parent and not t.quiet and disk.calls.count(a) == 1
        t.reveal(b)  # it is a parent that loads by itself again: the next one may go on
        assert t.wait(5) and t.wait(5)
        assert t.root.state == "loaded"
        assert t.waiting == [parent] and parent.state == "unloaded"
    finally:
        gate.set()
    settle(t)
    assert parent.state == "loaded" and disk.calls.count(a) == 2


def test_error_is_on_the_node(tmp_path):
    top, a, b = chain(tmp_path)
    disk = Disk({top: ["a"], a: PermissionError("denied")})
    t = FolderTree(b, disk, roots=[top])
    settle(t)
    parent = t.current.parent
    assert parent.state == "error" and "denied" in parent.error
    assert isinstance(parent.why, PermissionError)
    assert [row[1:] for row in shown(t)] == [(0, False), (1, False), (2, False)]
    disk.folders[os.path.normcase(a)] = ["b", "c"]
    t.expand(parent)
    settle(t)
    assert parent.state == "loaded" and not parent.error and len(parent.children) == 2
    assert parent.why is None


def test_wait_takes_what_comes_in_time(tmp_path):
    top, a, b = chain(tmp_path)
    disk = Disk({top: ["a"], a: ["b"], b: [str(i) for i in range(200)]})
    gate = disk.gates[a] = threading.Event()
    t = FolderTree(b, disk, roots=[top])
    try:
        assert t.wait(5)
        assert t.current.state == "loaded" and len(t.current.children) == 200
        assert t.active.path == a and t.quiet  # the next one is not waited for
        assert not t.wait(0.01)
        assert t.active.state == "loading"
    finally:
        gate.set()
    assert t.wait(5) and t.wait(5)
    assert t.active is None and not t.wait(5)


def test_without_roots_an_error_has_its_row(tmp_path):
    t = FolderTree(tmp_path, Disk({tmp_path: PermissionError("denied")}))
    t.expand(t.root)
    finish(t)
    assert list(t.rows()) == [(t.root, 0, False), (t.root, 1, True)]


def test_up_stays_below_a_given_root(tmp_path):
    top, a, b = chain(tmp_path)
    t = FolderTree(b, Disk({}), roots=[top])
    settle(t)
    assert t.up().path == a and t.up() is t.root
    assert t.up() is t.root and t.roots == [t.root]


def test_a_parent_that_cannot_be_looked_at_does_not_stop_a_child(tmp_path, monkeypatch):
    top, a, b = chain(tmp_path)
    real = os.stat

    def stat(path, *args, **kw):
        if path == a:
            raise PermissionError("denied")
        return real(path, *args, **kw)

    monkeypatch.setattr(os, "stat", stat)
    t = FolderTree(b, Disk({b: ["x"]}), roots=[top])
    settle(t)
    assert t.current.state == "loaded" and len(t.current.children) == 1
