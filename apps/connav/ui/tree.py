"""The folder tree (Ctrl+T) in the place of the passive panel, and the search
for a folder by its name (Alt+F10).

``TreePanel`` drives the panel beside it: that shows the folder under the
cursor when the cursor has rested for ``DELAY`` seconds. The nodes come from
listings of the engine, read on a worker thread when a node is expanded; until
they are there the node says so.

Every folder is looked at before it is listed, as in a panel (``places.way``).
One whose way leads to a server that nobody chose is *held*: the node says why
and has nothing below it. Moving the cursor on it shows it as held in the
panel too, and Enter asks, as it does there. After a yes the node opens.

"*" opens all that is below a folder, which can be thousands of nodes at once.
``READERS`` workers read them, and each tells the loop what it has every
``BATCH`` seconds, so there is one frame for many folders. The way to each is
checked all the same; what is above many of them is asked about once for the
few that are read together (``_Once``).
"""
import collections
import time

from console_ui.screen import BOLD
from console_ui.widgets import Widget, paint, place
from console_ui.widgets_data import Tree
from console_ui.widgets_files import ROLES

from .. import text
from ..core import engine as _engine
from ..core import places

__all__ = ["FolderSearch", "Node", "TreePanel"]

#: Seconds one folder may take to be read.
READ_SECONDS = 20.0


class Node:
    """A folder. ``state``: "new" (never read), "reading", "open" (``kids``
    is what is in it), "held" or "failed" (``why`` says it)."""

    __slots__ = ("location", "name", "state", "kids", "why")

    def __init__(self, location, name):
        self.location, self.name = location, name
        self.state, self.kids, self.why = "new", [], None


class _Once:
    """What ``places.way`` asks of the engine, asked once. For folders that
    are looked at together, in a fraction of a second."""

    def __init__(self, engine):
        self._engine, self._reasons, self._known = engine, {}, {}

    def away_reason(self, at):
        if at not in self._reasons:
            self._reasons[at] = self._engine.away_reason(at)
        return self._reasons[at]

    def link_text(self, at, away):
        return self._engine.link_text(at, away=away)

    def stat(self, at, follow, away=()):
        """The row, or the error once more."""
        key = at, follow, away
        if key not in self._known:
            try:
                self._known[key] = self._engine.stat(at, follow=follow, away=away), None
            except _engine.load().EngineError as e:
                self._known[key] = None, e
        row, error = self._known[key]
        if error is not None:
            raise error
        return row


class TreePanel(Widget):
    """See the module text. ``app.panels`` is the host it covers a panel of;
    it drives the pane on the other side."""

    kind = "connav_tree"
    stretch = "both"

    #: Seconds the cursor rests before the panel follows it.
    DELAY = 0.25
    #: Workers that read folders at the most, the seconds one of them reads
    #: before it hands over what it has, and the folders it looks at together.
    #: One that has nothing left to read hands it over at once.
    READERS, BATCH, TOGETHER = 4, 1.0, 32

    def __init__(self, app, host):
        super().__init__(0, 0, 20, 8, focusable=True, frame="none")
        self.app, self.host = app, host
        self.tree = Tree(0, 0, 18, 6, children=self._children, label=self._label,
                         on_select=self._moved, on_activate=self._chosen)
        self._wanted = collections.deque()      # nodes to read
        self._readers = 0
        self._timer = None
        self._first = True              # the first step of the panel can be taken back
        self._down = []                 # the way to the folder the tree begins on
        self._closed = False

    # ---- where it is ------------------------------------------------------------------
    @property
    def pane(self):
        """The pane it drives."""
        return self.host.beside(self)

    def start(self):
        """Begin at the folder of the pane: the drives, or the root of the
        place it is in, and the way down to it."""
        app, core = self.app, self.app.core
        at = self.pane.location
        way = places.chain(core, at)
        roots = [Node(root[0], root[0]) for root in app.drives()]
        first = next((i for i, step in enumerate(way) for n in roots
                      if places.folded(n.location) == places.folded(step)), None)
        if first is None:               # a server, or an archive: a root of its own
            roots.append(Node(way[0], way[0]))
            first = 0
        self.tree.roots = roots
        self._down = way[first:]
        self._descend(roots)

    def _descend(self, nodes):
        """Go on with the way down, as far as it is read."""
        core = self.app.core
        while self._down:
            here = places.folded(self._down[0])
            node = next((n for n in nodes if places.folded(n.location) == here), None)
            if node is None:
                self._down = []
                return
            self._select(node)
            self._down.pop(0)
            if not self._down or core.loc_archive_parts(self._down[0]):
                self._down = []
                return
            self.tree.expand(node)
            if node.state != "open":
                return                  # ``_read`` goes on
            nodes = node.kids

    def _select(self, node):
        """The cursor on ``node``; the panel is not told."""
        for i, (at, _depth, _mark) in enumerate(self.tree.rows()):
            if at is node:
                self.tree.sel = i

    # ---- the nodes ------------------------------------------------------------------------
    def _children(self, node):
        """The provider of the tree: what is known now. ``_set`` tells the
        tree to ask again; only an expanded node is read."""
        if node.state == "new" and self.tree.is_expanded(node):
            self.read(node)
        # a folder nobody looked into may have some: a mark to open it
        return node.kids if node.state != "new" else [node]

    def _label(self, node):
        said = text.shown(node.name)
        if node.state == "reading":
            return "%s  %s" % (said, text.t("tree.reading"))
        return "%s  (%s)" % (said, node.why) if node.why else said

    def _set(self, node, state, kids=(), why=None):
        node.state, node.kids, node.why = state, list(kids), why
        self.tree.reload(node, self.app)

    def read(self, node):
        """Read the folders in ``node``, off the loop thread."""
        node.state, node.why = "reading", None
        self._wanted.append(node)
        self._work()

    def _work(self):
        """One more worker, when there is something to read for it."""
        app, wanted = self.app, self._wanted
        if self._closed or not wanted or self._readers >= self.READERS:
            return
        engine, core, allowed = app.engine, app.core, frozenset(app.allowed)
        hidden = self.pane.tab.hidden
        self._readers += 1

        def closed(once, node, away):
            """What to say of a node that is not read, None for one that is."""
            found = places.way(once, core, node.location, allowed)
            if found.block is not None:
                return "held", [], text.t("tree.held")
            if found.missing is not None or found.error is not None:
                return "failed", [], text.error(found.error or "not-found")
            if found.away:
                away.update(found.away)
            return None

        def opened(node, rows, error):
            kids = []
            for row in rows:
                if (row[4] or 0) & places.DIR:
                    try:
                        kids.append(Node(core.loc_join(node.location, row[0]), row[0]))
                    except (core.EngineError, UnicodeError):
                        pass
            if error is not None and not kids:
                return "failed", [], text.error(error[0])
            return "open", kids, None

        def together():
            """Read some of the wanted nodes: ``[(node, what it is now)]``."""
            nodes, out, once, away = [], [], _Once(engine), set()
            while len(nodes) + len(out) < self.TOGETHER:
                try:
                    node = wanted.popleft()
                except IndexError:
                    break
                said = tried(closed, once, node, away)
                if said is None:
                    nodes.append(node)
                else:
                    out.append((node, said))
            read = _engine.read_many(engine, [n.location for n in nodes], READ_SECONDS, hidden,
                                     lambda: self._closed, away)
            try:
                for node, (_at, rows, error) in zip(list(nodes), read):
                    out.append((node, tried(opened, node, rows, error)))
                    nodes.remove(node)
            except Exception as e:  # noqa: BLE001  (the rest of them is not read)
                out += [(node, failed(e)) for node in nodes]
            return out

        def tried(fn, *args):
            try:
                return fn(*args)
            except Exception as e:  # noqa: BLE001  (one folder; the others are read)
                return failed(e)

        def failed(e):
            return "failed", [], text.error(getattr(e, "code", "internal"))

        def some():
            out, end = [], time.monotonic() + self.BATCH
            while wanted and not self._closed and time.monotonic() < end:
                out += together()
            return out

        def looked(found):
            self._readers -= 1
            if self._closed:
                return
            for node, (state, kids, why) in found:
                self._set(node, state, kids, why)
                if state == "held":
                    self.tree.collapse(node)
                self._descend(node.kids)
            self._work()

        app.work(some, done=looked)

    def refresh(self):
        """Ctrl+R: read the folder under the cursor again."""
        node = self.tree.selected()
        if node is not None and node.state != "reading":
            self._set(node, "new")

    # ---- the panel beside it ------------------------------------------------------------------
    def _moved(self, node, app):
        self._down = []                 # the user has the cursor now
        self._stop()
        self._timer = app.call_later(self.DELAY, self._follow, node)

    def _stop(self):
        timer, self._timer = self._timer, None
        if timer is not None:
            timer.cancel()

    def _follow(self, node):
        """The cursor rests on a folder: the panel shows it. Nobody chose it,
        so the panel does not ask; it shows a held folder as one."""
        self._timer = None
        self._go(node, False)

    def _go(self, node, ask):
        pane = self.pane
        if pane.location == node.location and not pane.held and pane.move is None:
            return
        step, self._first = ("new" if self._first else None), False
        pane.go(node.location, step=step, ask=ask, done=lambda: self._opened(node))

    def _opened(self, node):
        """The panel shows the folder: one that was held may be read now."""
        if node.state in ("held", "failed"):
            self._set(node, "new")

    def _chosen(self, node, app):
        """Enter: go there, with a question where one is due."""
        self._stop()
        self._go(node, True)

    # ---- the widget ------------------------------------------------------------------------------
    def close(self):
        self._closed = True
        self._stop()

    def on_key(self, key, app):
        if key == "ESCAPE":
            app.post(self.host.drop_cover)
            return True
        if key == "CTRL_R":
            self.refresh()
            return True
        return bool(self.tree.on_key(key, app))

    def on_click(self, app, lx, ly, btn=0):
        self.tree.on_click(app, self.x + lx - self.tree.x, self.y + ly - self.tree.y, btn)

    def on_drag(self, app, lx, ly):
        self.tree.on_drag(app, self.x + lx - self.tree.x, self.y + ly - self.tree.y)

    def on_wheel(self, d, app):
        return self.tree.on_wheel(d, app)

    def draw(self, scr, t, app, focused):
        x, y, w, h = self.x, self.y, self.w, self.h
        if w < 4 or h < 3:
            return
        bg = ROLES["bg"]
        scr.box(x, y, w, h, ROLES["frame"], bg, "double")
        scr.text_center(x, y, w, " %s " % text.t("tree.title"), ROLES["title"], bg, BOLD,
                        clip=w - 2)
        tree = self.tree
        if (tree.x, tree.y, tree.w, tree.h) != (x + 1, y + 1, w - 2, h - 2):
            place(tree, x + 1, y + 1, w - 2, h - 2)
        paint(self.tree, scr, t, app, focused)


class FolderSearch:
    """The folders below ``top`` whose name fits ``mask``, the nearest ones
    first. ``run`` is for a worker thread; ``rows()`` says what it found so
    far. Links are not entered and lead nowhere, so the search stays on the
    machine and in the folder it was started in."""

    #: Folders it finds at the most.
    KEPT = 5000

    def __init__(self, engine, core, top, mask, hidden=True, away=()):
        self.engine, self.core, self.top = engine, core, top
        self.away = away                # the links on the way to ``top`` that lead away
        self.mask, self.hidden = mask, hidden
        self.found = []
        self.looked = 0                 # folders that were read
        self.over = self.stopped = False

    def stop(self):
        self.stopped = True

    def run(self):
        core, near = self.core, [self.top]
        try:
            while near and not self.stopped:
                below = []
                for folder, rows, _error in _engine.read_many(
                        self.engine, near, READ_SECONDS, self.hidden, lambda: self.stopped,
                        self.away):
                    if self.stopped or len(self.found) >= self.KEPT:
                        return
                    self.looked += 1
                    for row in rows:
                        flags = row[4] or 0
                        if not flags & places.DIR:
                            continue
                        try:
                            at = core.loc_join(folder, row[0])
                            if core.mask_match(self.mask, row[0]):
                                self.found.append(at)
                        except (core.EngineError, UnicodeError):
                            continue
                        if not flags & places.LINK:
                            below.append(at)
                near = below
        finally:
            self.over = True

    def rows(self):
        return self.found[:self.KEPT]
