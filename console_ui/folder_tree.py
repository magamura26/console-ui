"""Lazy directory tree. Only the modal thread changes nodes and selection."""

import errno
import os
import queue
import stat
import threading
import time
from dataclasses import dataclass, field

from .filesource import NotFollowed, _follows, _is_link, _may_ask

_REPARSE = stat.FILE_ATTRIBUTE_REPARSE_POINT


@dataclass(eq=False)
class Folder:
    path: str
    parent: object = None
    children: dict = field(default_factory=dict)
    expanded: bool = False
    state: str = "unloaded"
    error: str = ""
    why: object = None  # the OSError behind ``error``
    hidden: bool = False  # as listed: a leading dot or the hidden attribute
    asked: bool = False  # it was revealed: ``hidden`` stays False
    worker: object = field(default=None, repr=False)  # of its scan that was stopped
    listed: object = field(default=None, repr=False)  # keys read so far by a ``reload``


class FolderTree:
    """One active enumeration per picker. A fresh queue fences off late replies.

    ``roots``
        the paths at the top of the tree. ``path`` is revealed at once (see
        ``reveal``), so a scan runs when the constructor returns. A given root
        is the top: ``up`` stops there, and an error adds no row, it is in
        ``state`` and ``error`` of its node. ``enter`` and ``expand`` open a
        partial folder without loading; its action row calls ``load_more``.
        None: ``path`` is the only root, nothing is read until ``expand``,
        ``up`` puts a new root above it, an error has an action row, and
        ``enter`` and ``expand`` load the next page of a partial folder.
    ``hidden``
        True shows names with a leading dot and, on Windows, entries with the
        hidden attribute. An attribute too; a change shows in what is read
        after it (``reload``). ``Folder.hidden`` tells such a folder from the
        others; one that was revealed has False, as it was asked for.
    ``links``
        that of ``App.file_dialog``. A link gets no row, unless it was
        revealed. When a ``reload`` finds a link in the place of a folder that
        the tree has, True asks the system whether it leads to one, and then it
        stays. Anything else: only for a folder that was revealed, and when
        ``links`` says yes; another one goes, and nothing is asked. Before a
        folder is read, each link on the way to it is asked about again; after a
        no ``why`` is a ``NotFollowed``.
    ``named``
        what is not asked about, see ``filesource._may_ask``.

    ``poll`` takes the results and starts the parents in ``waiting``. Call it
    while ``active`` is loading or ``waiting`` is not empty. A dialog gives Esc
    to ``stop`` when ``active`` is loading and ``quiet`` is False; a parent that
    loads by itself does not hold Esc up.

    The system can hold a stopped worker for long. With ``roots`` a folder has
    one at a time: while the old one is alive, the folder is ``active`` and
    loading, and ``poll`` starts its scan when that worker has ended.
    """

    def __init__(self, path, scanner=None, page_size=256, *, roots=None, hidden=False,
                 links=True, named=()):
        self.scanner = scanner or os.scandir
        self.page_size = page_size
        self.hidden = hidden
        self.links, self.named = links, named
        self.active = None
        self.generation = 0
        self.waiting = []  # parents that load by themselves, the next one first
        self._auto = False  # ``active`` came from ``waiting``
        self._held = False  # ``active`` waits for its old worker to end
        self._fixed = roots is not None
        if not self._fixed:
            self.current = Folder(_full(path))
            self.roots = [self.current]
            return
        unique = {}
        for root in map(_full, roots):
            unique.setdefault(os.path.normcase(root), Folder(root))
        self.roots = list(unique.values())
        self.reveal(path)

    @property
    def root(self):
        """The root above ``current``."""
        node = self.current
        while node.parent:
            node = node.parent
        return node

    @property
    def quiet(self):
        """Is the running scan a parent that loads by itself?"""
        return self._auto and self.active is not None and self.active.state == "loading"

    def reveal(self, path):
        """Make ``path`` the current folder and return its node.

        The nodes between it and the nearest root above it are made where they
        are missing, without a look at the disk, and expanded. When no root is
        above it, the anchor of the path (a drive, a share, ``/``) becomes a
        new one. The folder itself loads first, as if the user had opened it,
        then its parents from the inside out. None of them counts as hidden
        from now on."""
        roots = {os.path.normcase(root.path): root for root in self.roots}
        path = _full(path)
        names = []
        while os.path.normcase(path) not in roots:
            parent = os.path.dirname(path)
            if parent == path:
                self.roots.append(Folder(path))
                roots[os.path.normcase(path)] = self.roots[-1]
                break
            names.append(os.path.basename(path))
            path = parent
        node = roots[os.path.normcase(path)]
        parents = []
        for name in reversed(names):
            node.expanded = True
            parents.insert(0, node)
            path = os.path.join(node.path, name)
            node = node.children.setdefault(os.path.normcase(path), Folder(path, node))
            node.asked, node.hidden = True, False
        if self.active in parents:
            self._auto = True
        self.current = node
        if node.state == "partial":
            node.expanded = True
        else:
            self.expand(node)
        self.waiting = [p for p in parents if p.state == "unloaded"] + [
            p for p in self.waiting if p not in parents
        ]
        return node

    def reload(self, node):
        """Read ``node`` again. Its children stay as they are, open or not. When
        the scan has ended, the ones it did not list go, and ``node`` becomes
        the current folder if ``current`` was in one of them. After an error
        all of them stay. ``hidden`` and the case of a name follow the new
        listing."""
        self.stop()
        node.listed = set()
        self._start(node)

    def stop(self):
        if self.active is None:
            return False
        self.cancel.set()
        self.more.set()
        self._held = False
        self.active.worker = self.worker
        if self.quiet:
            self.active.state = "unloaded"
            self.waiting.insert(0, self.active)
        else:
            self.active.state = "partial"
        self.active = None
        self.generation += 1
        return True

    def expand(self, node):
        node.expanded = True
        if not (self._fixed and node.state == "partial"):
            self.load_more(node)

    def load_more(self, node):
        """Read ``node``, or its next page when it is partial: what the action
        row does. Nothing when it is loaded."""
        if self.active is node:
            self._auto = False
        if node.state in ("loaded", "loading"):
            return
        if self.active is node:
            node.state = "loading"
            self.more.set()
            return
        self.stop()
        self._start(node)

    def _start(self, node, auto=False):
        if node in self.waiting:
            self.waiting.remove(node)
        self._auto = auto
        self.generation += 1
        self.active = node
        node.state, node.error, node.why = "loading", "", None
        self.cancel = threading.Event()
        self.more = threading.Event()
        self.results = queue.Queue(4)
        self._held = self._fixed and node.worker is not None and node.worker.is_alive()
        if self._held:
            self.worker = node.worker
            return
        node.worker = None
        children = frozenset(node.children)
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
                children if node.listed is None else frozenset(node.listed),
                self.hidden,
                frozenset() if node.listed is None else children,
                children if self.links is True else frozenset(
                    key for key, child in node.children.items() if child.asked),
                self.links,
                frozenset(self.named),
            ),
        )
        self.worker.start()

    def poll(self):
        changed = False
        if self._held:
            if not self.worker.is_alive():
                self._start(self.active, self._auto)
            elif self._auto:
                changed = self.stop()  # back to the parents: the next one may load
        node = self.active
        for _ in range(4 if node else 0):
            try:
                state, names, error = self.results.get_nowait()
            except queue.Empty:
                break
            changed = True
            for name, hidden in names:
                path = os.path.join(node.path, name)
                key = os.path.normcase(path)
                child = node.children.setdefault(key, Folder(path, node))
                child.hidden = hidden and not child.asked
                if child.path != path:
                    _rename(child, path)
                if node.listed is not None:
                    node.listed.add(key)
            node.state, node.error, node.why = state, str(error or ""), error
            if node.listed is not None and state == "loaded":
                self._drop_unlisted(node)
            elif node.listed is not None and state == "error":
                node.listed = set()  # the next try begins anew
            if state != "loading":
                if state != "partial":
                    self.active = None
                elif self._auto:
                    self.stop()
                break
        # A scan that waits for "Load more" does not run: the next parent takes
        # its place, and "Load more" starts it again.
        if self.active is None or self.active.state == "partial":
            for parent in self.waiting:
                # The system can hold a stopped worker for long. One is enough.
                if parent.worker is None or not parent.worker.is_alive():
                    self.stop()
                    self._start(parent, auto=True)
                    changed = True
                    break
        return changed

    def _drop_unlisted(self, node):
        """The ``reload`` of ``node`` has ended: what it did not list is gone."""
        gone = [child for key, child in node.children.items() if key not in node.listed]
        node.children = {k: c for k, c in node.children.items() if k in node.listed}
        node.listed = None
        for child in gone:
            self.waiting = [p for p in self.waiting if not _inside(p, child)]
            if _inside(self.current, child):
                self.current = node

    def wait(self, seconds):
        """``poll`` until the running scan has ended or filled a page, for
        ``seconds`` at most. The parent that loads after it is not waited for."""
        node, until = self.active, time.monotonic() + seconds
        changed = self.poll()
        while node is not None and self.active is node and node.state == "loading":
            left = until - time.monotonic()
            if self._held:
                self.worker.join(max(0, left))
                if self.worker.is_alive():
                    break
            else:
                ready = self.results.not_empty
                with ready:
                    if not ready.wait_for(lambda: self.results.queue, left):
                        break
            changed = self.poll() or changed
        return changed

    def enter(self, node):
        if node is not self.active and not self.quiet:
            self.stop()
        self.current = node
        if self._fixed or not (node is self.active and node.state == "partial"):
            self.expand(node)

    def up(self):
        node = self.current
        if not node.parent:
            parent = os.path.dirname(node.path)
            if self._fixed or parent == node.path:
                return node
            self.roots[self.roots.index(node)] = node.parent = Folder(parent)
            node.parent.children[os.path.normcase(node.path)] = node
        self.enter(node.parent)
        return self.current

    def collapse(self, node):
        if not self.quiet and _inside(self.active, node):
            self.stop()
        node.expanded = False

    def rows(self):
        # Iterative projection also handles paths deeper than Python recursion.
        stack = [(root, 0, False) for root in reversed(self.roots)]
        while stack:
            node, depth, action = stack.pop()
            yield node, depth, action
            if node.expanded and not action:
                if node.state == "partial" or (node.state == "error" and not self._fixed):
                    stack.append((node, depth + 1, True))
                for key in sorted(node.children, key=str.casefold, reverse=True):
                    stack.append((node.children[key], depth + 1, False))


def _full(path):
    """The absolute path; a bare share gets the separator its anchor has."""
    path = os.path.abspath(path)
    drive, tail = os.path.splitdrive(path)
    return path if tail else drive + os.sep


def _rename(node, path):
    """The name of ``node`` is written in another case now: correct its path
    and the paths below it."""
    todo = [(node, path)]
    while todo:
        node, path = todo.pop()
        node.path = path
        todo += [(child, os.path.join(path, os.path.basename(child.path)))
                 for child in node.children.values()]


def _inside(node, top):
    """Is ``node`` (or None) ``top`` or below it?"""
    while node and node is not top:
        node = node.parent
    return node is top


def _scan(scanner, ancestors, results, cancel, more, page_size, known, hidden, old, linked,
          links, named):
    """``known``: keys to pass over. ``old``: keys of folders the tree has and
    wants to hear of again. They do not count for the page, and a link among
    them stays when it is one of ``linked``, ``links`` lets it be followed and
    it leads to a folder."""
    def send(state, error=None):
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
        if not _may_ask(links, ancestors[0], named):
            raise NotFollowed(errno.EPERM, os.strerror(errno.EPERM), ancestors[0])
        identities = set()
        for path in ancestors:
            if cancel.is_set():
                return
            try:
                st = os.stat(path)
            except OSError:
                continue  # the scanner tells whether the folder itself can be read
            if st.st_ino:
                identities.add((st.st_dev, st.st_ino))
        with scanner(ancestors[0]) as entries:
            for entry in entries:
                if cancel.is_set():
                    return
                try:
                    dot = entry.name.startswith(".")
                    key = os.path.normcase(entry.path)
                    again = key in old
                    follow = again and key in linked and (
                        links is True or key in named
                        or not _is_link(entry.stat(follow_symlinks=False))
                        or _follows(links, entry.path)
                    )
                    if (
                        (dot and not hidden)
                        or key in known
                        or not entry.is_dir(follow_symlinks=follow)
                    ):
                        continue
                    st = entry.stat(follow_symlinks=False)
                    attributes = getattr(st, "st_file_attributes", 0)
                    unseen = dot or bool(attributes & stat.FILE_ATTRIBUTE_HIDDEN)
                    if (attributes & _REPARSE and not follow) or (unseen and not hidden):
                        continue
                    if not again and st.st_ino and (st.st_dev, st.st_ino) in identities:
                        continue
                except OSError:
                    continue
                if count == page_size and not again:
                    if not send("partial"):
                        return
                    more.wait()
                    more.clear()
                    if cancel.is_set():
                        return
                    count = 0
                batch.append((entry.name, unseen))
                count += not again
                if len(batch) == 32 and not send("loading"):
                    return
        send("loaded")
    except OSError as exc:
        send("error", exc)
