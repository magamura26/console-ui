"""Lazy directory tree. Only the modal thread changes nodes and selection."""

import os
import queue
import threading
from dataclasses import dataclass, field


@dataclass(eq=False)
class Folder:
    path: str
    parent: object = None
    children: dict = field(default_factory=dict)
    expanded: bool = False
    state: str = "unloaded"
    error: str = ""


class FolderTree:
    """One active enumeration per picker. A fresh queue fences off late replies."""

    def __init__(self, path, scanner=None, page_size=256):
        self.root = self.current = Folder(os.path.abspath(path))
        self.scanner = scanner or os.scandir
        self.page_size = page_size
        self.active = None
        self.generation = 0

    def stop(self):
        if self.active is None:
            return False
        self.cancel.set()
        self.more.set()
        self.active.state = "partial"
        self.active = None
        self.generation += 1
        return True

    def expand(self, node):
        node.expanded = True
        if node.state in ("loaded", "loading"):
            return
        if self.active is node:
            node.state = "loading"
            self.more.set()
            return
        self.stop()
        self.generation += 1
        self.active = node
        node.state, node.error = "loading", ""
        self.cancel = threading.Event()
        self.more = threading.Event()
        self.results = queue.Queue(4)
        ancestors = []
        p = node
        while p:
            ancestors.append(p.path)
            p = p.parent
        self.worker = threading.Thread(
            target=_scan,
            daemon=True,
            name="folder-picker",
            args=(
                self.scanner,
                ancestors,
                self.results,
                self.cancel,
                self.more,
                self.page_size,
                frozenset(node.children),
            ),
        )
        self.worker.start()

    def poll(self):
        node = self.active
        if not node:
            return False
        changed = False
        for _ in range(4):
            try:
                state, names, error = self.results.get_nowait()
            except queue.Empty:
                break
            changed = True
            for name in names:
                path = os.path.join(node.path, name)
                node.children.setdefault(os.path.normcase(path), Folder(path, node))
            node.state, node.error = state, error
            if state != "loading":
                if state != "partial":
                    self.active = None
                break
        return changed

    def enter(self, node):
        if node is not self.active:
            self.stop()
        self.current = node
        if not (node is self.active and node.state == "partial"):
            self.expand(node)

    def up(self):
        node = self.current
        if not node.parent:
            parent = os.path.dirname(node.path)
            if parent == node.path:
                return node
            self.root = node.parent = Folder(parent)
            self.root.children[os.path.normcase(node.path)] = node
        self.enter(node.parent)
        return self.current

    def collapse(self, node):
        p = self.active
        while p:
            if p is node:
                self.stop()
                break
            p = p.parent
        node.expanded = False

    def rows(self):
        # Iterative projection also handles paths deeper than Python recursion.
        stack = [(self.root, 0, False)]
        while stack:
            node, depth, action = stack.pop()
            yield node, depth, action
            if node.expanded and not action:
                if node.state in ("partial", "error"):
                    stack.append((node, depth + 1, True))
                for key in sorted(node.children, key=str.casefold, reverse=True):
                    stack.append((node.children[key], depth + 1, False))


def _scan(scanner, ancestors, results, cancel, more, page_size, known):
    def send(state, error=""):
        while not cancel.is_set():
            try:
                results.put((state, batch[:], error), timeout=0.05)
                batch.clear()
                return True
            except queue.Full:
                pass
        return False

    batch = []
    count = 0
    try:
        identities = set()
        for path in ancestors:
            if cancel.is_set():
                return
            st = os.stat(path)
            if st.st_ino:
                identities.add((st.st_dev, st.st_ino))
        with scanner(ancestors[0]) as entries:
            for entry in entries:
                if cancel.is_set():
                    return
                try:
                    if (
                        entry.name.startswith(".")
                        or os.path.normcase(entry.path) in known
                        or not entry.is_dir(follow_symlinks=False)
                    ):
                        continue
                    st = entry.stat(follow_symlinks=False)
                    if getattr(st, "st_file_attributes", 0) & 0x400:
                        continue
                    if st.st_ino and (st.st_dev, st.st_ino) in identities:
                        continue
                except OSError:
                    continue
                if count == page_size:
                    if not send("partial"):
                        return
                    more.wait()
                    more.clear()
                    if cancel.is_set():
                        return
                    count = 0
                batch.append(entry.name)
                count += 1
                if len(batch) == 32 and not send("loading"):
                    return
        send("loaded")
    except OSError as exc:
        send("error", str(exc))
