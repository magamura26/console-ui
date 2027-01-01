"""Mountable ConVU components. Importing this module never starts an application."""

import os
import tarfile
import zipfile

from console_ui import syntax
from console_ui.widgets import Label
from .renderers.editor import EditorRenderer, read_only_reason
from .renderers.buffer_view import BufferRenderer
from .renderers.live_preview import LivePreview
from .core.persistence import Save, check_target
from console_ui.widgets_layout import Flex, Tabs, SplitPane

from . import commands as registry
from .core import browse, settings
from .core.document import FileSource, safe, sniff
from .core.host import DocumentHost, DocumentEvent
from .core.session import CHUNK, DocumentSession
from .core.workspace import Workspace
from .properties import PropertiesBox, document_rows
from .renderers import markdown, hex_view, image_view
from .renderers.compare import compare

__all__ = [
    "DocumentSession",
    "DocumentHost",
    "DocumentEvent",
    "DocumentPane",
    "DocumentSplit",
    "DocumentWorkspace",
    "PropertiesBox",
    "describe",
    "document_rows",
    "picture_mode",
    "picture_modes",
]


def picture_modes(app):
    """The ways to draw a picture in the terminal of app, names of
    settings.PICTURE_MODES. "sixel" and "kitty" are among them when the
    terminal answered that it has them."""
    return image_view.offered(app)


def picture_mode(app):
    """The way a picture is drawn in the terminal of app: the saved mode, or
    the best one there is when the terminal does not have it."""
    return image_view.fitting(app, settings.saved_picture_mode())


def describe(path_or_source, name=None, *, edit=False):
    """Say how a file or byte source opens, without building a view.

    Returns "text", "markdown", "binary", "image", "archive" or "unreadable".
    Reads at most the first 64 KiB, through the detection every session uses.
    "archive" is a ZIP or an uncompressed TAR, the kinds "Open archive" reads.
    A session shows its bytes in hex. "markdown" stops at the preview limit.
    A source has no name of its own, so pass one to recognize Markdown.
    A source whose first bytes are still pending counts as text, as in a
    session. Ask again after its "data" notice.
    With edit an SVG, a picture that is a text, counts as text.
    """
    source = path_or_source
    is_path = isinstance(source, (str, bytes, os.PathLike))
    try:
        if is_path:
            path = os.fsdecode(source)
            name = name or os.path.basename(path)
            if not os.path.isfile(path):
                return "unreadable"
            source = FileSource(path)
        try:
            sample, binary, picture = sniff(source)
            size = source.size
            if size and not sample and source.error:
                return "unreadable"
        finally:
            if is_path:
                source.close()
    except Exception:  # noqa: BLE001 - a supplied source may raise anything
        return "unreadable"
    sample = sample or b""
    if picture and (binary or not edit or picture.format != "SVG"):
        return "image"
    if browse.looks_like_archive(sample):
        return "archive"
    if binary:
        return "binary"
    name = safe(name or "")
    if name.lower().endswith(markdown.SUFFIXES) and size <= markdown.PREVIEW_LIMIT:
        try:
            language = syntax.get_language(filename=name)
        except (OSError, ValueError, TypeError, KeyError):
            language = None
        if language is not None and language.name == "markdown":
            return "markdown"
    return "text"


class DocumentSplit(SplitPane):
    """Two document panes sharing a divider and independent wheel targets."""

    def joined(self):
        # Each pane delegates its frame to the renderer inside it.
        return bool(self.first and self.second and self.first.boxed and self.second.boxed)

    def on_wheel(self, d, app):
        if app.mouse_at is None:
            return super().on_wheel(d, app)
        x, y = app.mouse_at
        pane = self.child_at(x - self.x, y - self.y)
        return bool(pane and not pane.disabled and pane.on_wheel(d, app))


class DocumentPane(Flex):
    """One document. Detach preserves the session, dispose closes it.

    pictures is a picture mode, such as "quad", for a pane that shows one file
    after the other. Every picture is drawn in it and an animation stands on
    its first frame. The saved mode is neither read nor changed, and there is
    no next one.
    """

    def __init__(self, session, host, features=("viewer",), *, boxed=True, pictures=None):
        if pictures is not None and pictures not in settings.PICTURE_MODES:
            raise ValueError("Unknown picture mode")
        self.workspace = None
        super().__init__(0, 0, 40, 10)
        self.host = host
        self.features = frozenset(features)
        self.boxed = boxed
        self.session = session
        self.editor = self.live = None
        self.edit_renderer = EditorRenderer(self.save_key)
        self.inspector = BufferRenderer()
        self.images = image_view.ImageRenderer(self.picture_failed, pictures)
        self.pending_mode = "editor"
        self.timer = self.steps = None
        self.attached = False
        self.was_dirty = session.dirty
        self.attach()

    def check_session(self, doc):
        """Raise ValueError when this pane cannot show the session."""
        if doc.closed or doc.owner is not None:
            raise ValueError("Session closed or already mounted")
        if doc.dirty and "editor" not in self.features:
            raise ValueError("Unsaved changes require an editor")
        if "viewer" not in self.features and ("editor" not in self.features or not doc.can_edit):
            raise ValueError("No compatible view")

    def attach(self):
        doc = self.session
        if self.attached:
            return
        self.check_session(doc)
        try:
            self.mount(doc)
        except BaseException:
            self.attached = True  # Lets detach() undo what was done.
            doc.owner = self
            self.detach()
            raise

    def mount(self, doc):
        want_editor = doc.state.mode == "editor" and "editor" in self.features and doc.can_edit
        if doc.state.mode == "editor":
            doc.state.mode = "hex" if doc.view.hex else "source"
        if doc.view.source is None:
            doc.view.set_source(doc.source)
            doc.state.restore(doc.view)
        if doc.buffer is not None:
            self.inspector.attach(doc, self.host)
        doc.owner = self
        doc.listeners.append(self.changed)
        self.attached = True
        if hasattr(doc.source, "on_miss"):
            doc.source.on_miss = self.missed
        if doc.unsniffed:
            doc.source.subscribe(self.arrived)
            self.arrived(doc.source, "data")  # In case they came before.
        if doc.state.mode == "image" and "viewer" in self.features:
            self.images.attach(doc, self.host)
        self.refresh_view()
        if doc.dirty or "viewer" not in self.features or want_editor:
            self.set_mode("editor")

    def show(self, session, *, discard=False):
        """Replace the document of a live pane and dispose the old session.

        Focus, position and size of the pane stay. Returns False and changes
        nothing when the old document is being saved, or has unsaved changes
        and discard is not set. Raises ValueError when this pane cannot show
        the new session. After any exception the old document is on screen
        again. In all these cases the caller still owns the new session and
        has to close it.
        """
        if self.workspace:
            raise ValueError("Use open_path() to change the document of a workspace")
        old = self.session
        if session is old:
            self.attach()
            return True
        self.check_session(session)
        if not old.closed:
            if (old.owner is not None and old.owner is not self) or old.saving:
                return False
            if old.dirty and not discard:
                return False
        # The old session lives on, detached, until the new one is mounted.
        mounted = self.attached
        before = self.pending_mode, getattr(self, "return_editor", False), self.was_dirty
        self.detach()
        self.session = session
        self.pending_mode = "editor"
        self.return_editor = False
        self.was_dirty = session.dirty
        try:
            self.attach()
        except BaseException:
            self.session = old
            self.pending_mode, self.return_editor, self.was_dirty = before
            if mounted:
                self.attach()
            raise
        if not old.closed:
            old.close(discard=discard)
            self.host.emit("closed", old)
        self.host.emit("active", session)
        return True

    def missed(self, reason):
        """A read has no answer and never will. Called from any thread."""
        view = self.session.view
        if view.busy or view.message != reason:
            self.host.app.post(self.give_up, self.session, reason)

    def give_up(self, doc, reason):
        """End a search or jump that waits for such a read, and say why."""
        if doc is self.session and self.attached:
            doc.view.cancel(quiet=True)
            doc.view.message = reason
            doc.view.invalidate(self.host.app)

    def arrived(self, source, what):
        """The first bytes of a remote source may be here. From any thread."""
        self.host.app.post(self.sniff_again, self.session)

    def sniff_again(self, doc):
        if doc is not self.session or not self.attached or not doc.unsniffed:
            return
        if not doc.sniff_again():
            return
        doc.source.unsubscribe(self.arrived)
        if doc.binary:
            doc.view.set_syntax(None)
        if doc.state.mode == "source" and (doc.image or doc.binary):
            self.set_mode("image" if doc.image else "hex")

    def release(self):
        """Close the file and keep the drawn page, so others can replace it.

        On Windows an open file cannot be replaced, and its folder cannot be
        renamed. Up to 1 MiB around the page stays readable. Editing goes on
        in the private copy. A switch to the editor that is still copying the
        file is cancelled without an event, and the viewer stays. A search or
        jump beyond the kept part ends with a message that the file was
        released. Returns False while saving, after dispose() and for a
        supplied source, whose owner decides when to close it. Follow with
        show(), or with "reload" in a workspace, to read the file again.
        """
        if self.session.closed or self.session.saving:
            return False
        self.cancel_promotion()
        return self.session.release()

    def picture_failed(self, doc, error):
        if error:
            self.host.emit("error", doc, error)
        self.refresh_view()
        self.host.emit("mode", doc, doc.state.mode)
        if self.workspace:
            self.workspace.mode_changed(self)

    def changed(self, doc):
        if doc.buffer is not None and self.inspector.source is None:
            # The host edited the buffer itself. Show those bytes.
            self.inspector.attach(doc, self.host)
        if self.was_dirty != doc.dirty:
            self.was_dirty = doc.dirty
            self.host.emit("dirty", doc, doc.dirty)
        self.host.emit("changed", doc, doc.dirty)
        if self.workspace:
            self.workspace.changed(doc)

    def editor_key(self, widget, key, app):
        if self.session.saving:
            if key == "ESCAPE":
                self.session.saving.cancel()
            return None
        return key

    def save_key(self, editor):
        if self.workspace:
            self.workspace.save(self.session)

    def ready_editor(self):
        """The editor over the session's buffer, also when it is not on screen."""
        if self.editor is None:
            self.editor = self.edit_renderer.attach(self.session, self.host)
            self.editor.key_capture = self.editor_key
        return self.editor

    def stop_live(self):
        if self.live:
            self.live.release(self.session)
            self.live = None

    def on_wheel(self, d, app):
        if not self.attached or not self.body or self.body[0].disabled:
            return False
        return self.body[0].on_wheel(d, app)

    def inner_rect(self):
        x, y, w, h = super().inner_rect()
        if self.workspace and self.workspace.zen:
            # The parent clips the scrollbar just beyond the right edge.
            # Only Markdown lacks its own bottom status row.
            return x, y, w + 1, max(1, h - int(self.session.state.mode == "markdown"))
        return x, y, w, h

    def refresh_view(self):
        doc = self.session
        widget = self.editor if doc.state.mode == "editor" and self.editor else doc.widget
        widget.frame = "box" if self.boxed else "none"
        if self.live:
            widget = self.live.split
        if not self.body or self.body[0] is not widget:
            self.clear()
            self.add(widget, "1fr")

    def cancel_promotion(self):
        if self.timer:
            self.timer.cancel()
            self.timer = None
        if self.steps:
            self.steps.close()
            self.steps = None

    def _advance(self, steps):
        doc = self.session
        if steps is not self.steps:
            return
        self.timer = None
        if not self.attached or self.steps is None:
            return
        try:
            progress = next(self.steps)
        except StopIteration:
            self.steps = None
            self.set_mode(self.pending_mode)
        except OSError as exc:
            self.steps = None
            self.host.emit("error", doc, safe(self.host.reason(exc)))
        else:
            self.timer = self.host.schedule(lambda: self._advance(steps))
            self.host.emit("progress", doc, progress)

    def set_mode(self, mode):
        doc = self.session
        if not self.attached or doc.closed or doc.saving:
            return False
        if mode in ("markdown", "live") and not markdown.recognized(doc):
            return False
        if mode in ("editor", "live"):
            if "editor" not in self.features or not doc.can_edit:
                self.host.emit("error", doc, read_only_reason(doc) or "Viewer only")
                return False
            if doc.buffer is None:
                self.pending_mode = mode
                if self.steps is None:
                    self.steps = doc.promotion()
                    self._advance(self.steps)
                    if self.workspace and self.steps and doc.source.size <= CHUNK:
                        if self.timer:
                            self.timer.cancel()
                        self._advance(self.steps)
                return True
            if doc.view.hex:
                doc.view.set_hex(False)
            self.return_editor = False
            if self.editor is None:
                self.ready_editor()
            elif self.editor.encoding != doc.view.encoding:
                self.editor.set_encoding(doc.view.encoding)
            self.inspector.attach(doc, self.host)
            doc.state.mode = "editor"
            if mode == "live" and not self.live:
                self.clear()
                self.editor.frame = "box" if self.boxed else "none"
                self.live = LivePreview(self.editor)
                self.live.attach(doc, self.host)
            elif mode == "editor":
                self.stop_live()
        elif mode == "image" and "viewer" in self.features:
            if not image_view.recognized(doc):
                return False
            self.cancel_promotion()
            self.images.attach(doc, self.host)
            if doc.state.mode != "image":
                return False
        elif mode in ("source", "hex", "markdown") and "viewer" in self.features:
            self.stop_live()
            if self.editor and doc.state.mode == "editor":
                self.edit_renderer.capture(doc)
            self.inspector.attach(doc, self.host)
            self.cancel_promotion()
            if mode == "markdown":
                error = markdown.show(doc)
                if error:
                    self.host.emit("error", doc, error)
                    self.refresh_view()
                    if self.workspace:
                        self.workspace.mode_changed(self)
                    return False
            else:
                if doc.view.hex != (mode == "hex"):
                    hex_view.toggle(doc)
                doc.state.mode = mode
        else:
            return False
        self.refresh_view()
        self.host.emit("mode", doc, mode)
        if self.workspace:
            self.workspace.mode_changed(self)
        return True

    def next_picture_mode(self):
        """Draw the picture in the next of picture_modes(), and remember it."""
        doc = self.session
        if doc.picture is None:
            return False
        modes = image_view.offered(self.host.app)
        at = modes.index(doc.picture.choice) if doc.picture.choice in modes else -1
        return self.set_picture_mode(modes[(at + 1) % len(modes)])

    def set_picture_mode(self, mode):
        """Draw the picture in this mode, and remember it. False without a
        picture, in a pane with a mode of its own, and for a mode that
        picture_modes() does not have."""
        doc = self.session
        if not self.attached or doc.state.mode != "image" or doc.picture is None:
            return False
        if self.images.mode is not None or mode not in image_view.offered(self.host.app):
            return False
        error = settings.set_picture_mode(mode)
        if error:
            self.host.emit("error", doc, "Picture mode not saved. " + safe(error))
        doc.picture.wanted = mode
        self.images.choose(doc, self.host, mode)
        self.host.app.invalidate()
        return True

    def can_zoom(self):
        """Is there a picture whose size on the screen the user may change?
        Not in a pane with a picture mode of its own."""
        doc = self.session
        return bool(
            self.attached
            and doc.state.mode == "image"
            and doc.picture is not None
            and self.images.mode is None
        )

    def zoom_picture(self, step, at=None):
        """The next larger (1) or smaller (-1) size of the picture, or the one
        at which the whole of it fits the window (0). The point at the cell at
        of the picture's area stays where it is, else the one in the middle.
        False without a picture to zoom."""
        if not self.can_zoom():
            return False
        picture = self.session.picture
        if picture.zoom_step(step, at) if step else picture.zoom_to(100):
            self.host.app.invalidate()
        return True

    def pan_picture(self, x, y):
        """Move over a picture that is larger than the window, by these parts
        of the window, to the right and down. False when none is."""
        if not self.can_zoom() or not self.session.picture.can_pan():
            return False
        picture = self.session.picture
        _dx, _dy, w, h = picture.frame_inset()
        cells = [
            (1 if part > 0 else -1) * max(1, round(abs(part) * side)) if part else 0
            for part, side in ((x, w), (y, h))
        ]
        if picture.pan(*cells):
            self.host.app.invalidate()
        return True

    def commands(self):
        return registry.collect(self)

    def invoke(self, id):
        return registry.invoke(self.commands(), id)

    def detach(self):
        if not self.attached:
            return
        self.attached = False
        self.cancel_promotion()
        doc = self.session
        if self.changed in doc.listeners:
            doc.listeners.remove(self.changed)
        if hasattr(doc.source, "on_miss"):
            doc.source.on_miss = None
        doc.source.unsubscribe(self.arrived)
        doc.state.capture(doc.view)
        doc.view.cancel(quiet=True)
        if doc.view.follow:
            doc.view.set_follow(False)
        if doc.saving:
            doc.saving.cancel()
        self.stop_live()
        self.images.release(doc)
        self.inspector.release(doc)
        doc.view.set_source(None)
        self.edit_renderer.release(doc)
        self.editor = None
        self.clear()
        doc.owner = None

    def dispose(self, *, discard=False):
        doc = self.session
        if doc.closed:
            return True
        if (doc.owner is not None and doc.owner is not self) or (doc.dirty and not discard):
            return False
        self.detach()
        doc.close(discard=discard)
        self.host.emit("closed", doc)
        return True

    def request_close(self, on_result):
        on_result(self.host.allow_close(self.session) and self.dispose(discard=True))


class DocumentWorkspace(Flex):
    """A tabbed workspace occupying only its assigned rectangle."""

    def __init__(self, host, features=("viewer", "tabs", "compare", "open"), *, on_layout=None):
        super().__init__(0, 0, 80, 22)
        self.host = host
        self.features = frozenset(features)
        if "viewer" not in self.features:
            raise ValueError("The tabbed workspace requires the viewer capability")
        self.on_layout = on_layout
        self.ws = Workspace()
        self.errors = []
        self.diff = None
        self.tabs = None
        self.ratio = 0.5
        self.panes = {}
        self.zen = False
        self.suspended_pair = None
        self.closing = False
        self.stale = False
        self.disposed = False
        self.refresh()

    @property
    def active_pane(self):
        return self.panes.get(self.ws.active)

    def commands(self):
        return registry.collect(self)

    def invoke(self, id):
        self.sync_focus()
        return not self.disposed and registry.invoke(self.commands(), id)

    def set_mode(self, mode):
        return bool(self.active_pane and self.active_pane.set_mode(mode))

    def mode_changed(self, pane):
        if pane.live and self.ws.pair:
            self.suspended_pair, self.ws.pair = self.ws.pair, None
            self.diff = None
        elif not pane.live and self.suspended_pair and pane is self.active_pane:
            self.ws.pair, self.suspended_pair = self.suspended_pair, None
        self.refresh()

    def changed(self, doc):
        if self.diff and self.ws.pair and doc in self.ws.pair:
            if not self.stale:
                self.diff.a_title = "[stale] " + self.diff.a_title
            self.stale = True
        if self.tabs:
            for i, (_, children) in enumerate(self.tabs.pages):
                if self.panes[doc] in children:
                    self.tabs.pages[i] = self.ws.label(doc), children
                    break

    def new(self, path=None):
        if self.disposed or "editor" not in self.features:
            return
        if path is not None:
            key = os.path.normcase(os.path.abspath(path))
            for i, existing in enumerate(self.ws.docs):
                if not existing.untitled and os.path.normcase(existing.path) == key:
                    self.select(i)
                    return existing
        doc = DocumentSession.new(path)
        doc.state.mode = "editor"
        self.ws.docs.append(doc)
        self.ws.active = doc
        self.unpair()
        return doc

    def on_wheel(self, d, app):
        if self.active_pane and not self.diff and self.active_pane.live:
            return self.active_pane.on_wheel(d, app)
        if self.body and isinstance(self.body[0], DocumentSplit):
            return self.body[0].on_wheel(d, app)
        # The flattened focus ring puts focus on a leaf, not on our Tabs.
        focused = self.host.focused()
        if self.diff is not None:
            return self.diff.on_wheel(d, app)
        visible = self.ws.pair if self.ws.pair and self.w >= 36 else (self.ws.active,)
        for doc in visible:
            if doc and focused is not None and focused in (doc.widget, self.panes[doc].editor):
                return focused.on_wheel(d, app)
        return False

    def placed(self, dx, dy):
        self.refresh()

    def refresh(self):
        if self.disposed:
            return
        if self.body and isinstance(self.body[0], SplitPane):
            self.ratio = self.body[0].ratio
        self.clear()
        self.tabs = None
        ws = self.ws
        for d in list(self.panes):
            if d not in ws.docs:
                self.panes.pop(d).detach()
        for d in ws.docs:
            if d not in self.panes:
                self.panes[d] = DocumentPane(d, self.host, self.features)
            pane = self.panes[d]
            pane.workspace = self
            if pane.live:
                if d is ws.active and not self.diff:
                    pane.live.resume()
                else:
                    pane.live.suspend()
            pane.boxed = bool(ws.pair) and not self.zen
            pane.refresh_view()
        rect = self.x, self.y, self.w, self.h
        if not ws.docs:
            child = Label(0, 0, "Convu   Ctrl+O  Open file")
        elif self.zen:
            child = self.active_pane
            child.layout()
        elif ws.pair:
            a, b = ws.pair
            if self.diff:
                self.diff.fit(rect)
                child = self.diff
            elif self.w >= 36:
                child = DocumentSplit(
                    *rect, first=self.panes[a], second=self.panes[b], ratio=self.ratio, min_size=14
                )
            else:
                child = self.active_pane
        else:
            pages = [(ws.label(d), [self.panes[d]]) for d in ws.docs]
            index = ws.docs.index(ws.active)
            tabs = Tabs(*rect, pages, index, on_change=self.select)
            if index >= len(tabs.tab_spans()):
                tabs = Tabs(
                    *rect,
                    pages[index:] + pages[:index],
                    on_change=lambda i, app: self.select(i + index),
                )
            self.tabs = child = tabs
            x, y, w, h = tabs.content_rect()
            for pane in self.panes.values():
                pane.x, pane.y, pane.w, pane.h = x, y, w + 1, h
                pane.layout()
        self.add(child, "1fr")
        if self.on_layout:
            self.on_layout(self)

    def dispose(self, *, discard=False):
        if self.disposed:
            return True
        if not discard and any(d.dirty or d.saving for d in self.ws.docs):
            return False
        self.disposed = True
        self.clear()
        for pane in self.panes.values():
            pane.dispose(discard=discard)
        self.panes.clear()
        self.ws.docs.clear()
        self.ws.active = self.ws.pair = self.tabs = self.diff = None
        return True

    def request_close(self, on_result):
        self.resolve_close(
            list(self.ws.docs), lambda ok: on_result(ok and self.dispose(discard=True))
        )

    def resolve_close(self, docs, callback):
        if self.closing or any(d.saving for d in docs):
            callback(False)
            return
        self.closing = True
        pending = [d for d in docs if d.dirty]
        revisions = {d.id: d.revision for d in docs}

        def finish(ok):
            self.closing = False
            callback(ok)

        def advance(ok=True):
            if not ok or any(d.revision != revisions[d.id] for d in docs):
                finish(False)
                return
            while pending:
                doc = pending.pop(0)
                self.select(self.ws.docs.index(doc))
                if self.host.confirm_discard:
                    if self.host.allow_close(doc):
                        continue
                    finish(False)
                    return
                choice = self.host.app.choose(
                    "Unsaved changes in " + doc.name, ["Save", "Discard", "Cancel"], 2
                )
                if choice == 0:
                    self.save(doc, callback=advance)
                    return
                if choice != 1:
                    finish(False)
                    return
            finish(True)

        advance()

    def save(self, doc=None, *, save_as=False, callback=None, path=None):
        """Save doc. With path the host has chosen the target already, so no
        dialog asks for it and none asks whether to overwrite it."""
        doc = doc or self.ws.active
        app = self.host.app

        def done(ok, error=""):
            if error:
                app.toast(safe(self.host.reason(error)), "warning")
            if ok:
                if self.panes[doc].live and not markdown.recognized(doc):
                    self.panes[doc].stop_live()
                self.panes[doc].was_dirty = doc.dirty
                self.host.emit("dirty", doc, doc.dirty)
                self.host.emit("title", doc, doc.name)
                self.host.emit("saved", doc, doc.path)
                self.changed(doc)
                self.refresh()
            if callback:
                callback(ok)
            return ok

        if doc not in self.panes or doc.saving or doc.buffer is None:
            return done(False)
        try:
            editor = self.panes[doc].ready_editor()
            chosen, path = path, path or doc.path
            if chosen:
                expected = check_target(doc, path, self.ws.docs)
            elif save_as or doc.untitled:
                path = app.file_dialog("Save As", start=os.path.dirname(path), mode="save")
                if not path:
                    return done(False)
                expected = check_target(doc, path, self.ws.docs)
                if expected and not app.confirm("Overwrite", "Replace " + safe(path) + "?"):
                    return done(False)
            else:
                expected = check_target(doc, path, self.ws.docs)
                if expected != doc.identity:
                    doc.conflict = True
                    choice = app.choose(
                        "File changed or removed", ["Reload", "Save As", "Overwrite", "Cancel"], 3
                    )
                    if choice == 0:
                        self.reload(doc)
                        return done(False)
                    if choice == 1:
                        return self.save(doc, save_as=True, callback=callback)
                    if choice != 2:
                        return done(False)
            return Save(doc, editor, path, expected, self.ws.docs, done).start()
        except (OSError, ValueError) as exc:
            return done(False, exc)

    def compare_saved(self):
        doc = self.ws.active
        if not doc or doc.identity is None:
            return False
        saved = None
        try:
            saved = DocumentSession.open(doc.path)
            if saved.identity != doc.identity:
                raise ValueError("File changed since the last save")
            saved.name += " [saved]"
            self.diff = compare(saved, doc)
            self.ws.pair = doc, doc
            self.stale = False
            self.refresh()
            return True
        except (OSError, ValueError) as exc:
            self.host.app.toast(safe(exc), "warning")
            return False
        finally:
            if saved:
                saved.close()

    def refresh_compare(self):
        if not self.diff:
            return False
        a, b = self.ws.pair
        if a is b:
            return self.compare_saved()
        self.ws.active = a
        self.pair(b, True)
        return True

    def pair(self, other, difference=False):
        if "compare" not in self.features or other not in self.ws.docs or other is self.ws.active:
            return
        self.suspended_pair = None
        self.stale = False
        for d in (self.ws.active, other):
            if d not in self.panes:
                continue
            self.panes[d].stop_live()
            if d.buffer:
                self.panes[d].inspector.attach(d, self.host)
        self.ws.pair = self.ws.active, other
        self.diff = None
        if difference:
            try:
                self.diff = compare(*self.ws.pair)
                if not self.diff.change_count():
                    self.host.app.toast("Files are identical")
            except (OSError, ValueError) as exc:
                self.host.app.toast(safe(exc) + ". Showing tiles.", "warning")
        self.refresh()

    def unpair(self):
        self.suspended_pair = None
        self.ws.pair = self.diff = None
        self.refresh()

    def pick_folder(self):
        doc = self.ws.active
        start = os.path.dirname(doc.path) if doc and not doc.virtual else "."
        folder = self.host.app.file_dialog("Choose folder", start=start, mode="dir")
        if folder:
            return self.pick(start=folder)

    def pick(self, archive=False, start=None):
        d = self.ws.active
        start = start or (os.path.dirname(d.path) if d and not d.virtual else ".")
        path = self.host.app.file_dialog("Open archive" if archive else "Open file", start=start)
        if not path:
            return
        try:
            if archive:
                item = browse.member(
                    path, lambda names: self.host.app.popup_list(2, 1, None, list(map(safe, names)))
                )
                if not item:
                    return
                doc = self.open_path(*item)
            else:
                doc = self.open_path(path)
            if doc:
                self.unpair()
                return doc
            else:
                self.host.app.toast(safe(self.errors[-1]), "warning")
        except (
            OSError,
            ValueError,
            RuntimeError,
            EOFError,
            tarfile.TarError,
            zipfile.BadZipFile,
        ) as exc:
            self.host.app.toast(safe(exc), "warning")

    def sync_focus(self):
        if not self.zen and self.ws.pair and not self.diff and self.w >= 36:
            focused = self.host.focused()
            for d in self.ws.pair:
                if (
                    focused is not None
                    and d in self.panes
                    and focused in (d.widget, self.panes[d].editor)
                ):
                    if d is not self.ws.active:
                        self.ws.active = d
                        self.host.emit("active", d)
                        if self.on_layout:
                            self.on_layout(self)
                    break

    def choose_pair(self, difference):
        choices = [d for d in self.ws.docs if d is not self.ws.active]
        i = (
            0
            if len(choices) == 1
            else self.host.app.popup_list(2, 1, None, list(map(self.ws.label, choices)))
        )
        if i is not None:
            self.pair(choices[i], difference)

    def swap(self):
        a, b = self.ws.pair
        if a is b:
            return
        self.ws.active = b
        self.pair(a, bool(self.diff))

    def switcher(self):
        self.host.app.command_palette(
            [
                (self.ws.label(d), lambda app, i=i: self.select(i), "")
                for i, d in enumerate(self.ws.docs)
            ],
            title="Tabs",
        )

    def reload(self, old, path=None, source=None):
        """Read the document again, in its place and with its view kept. A
        host that opens files itself passes the path to open, or a source of
        its own and the path to show for it."""
        try:
            new = DocumentSession(path or old.path, source)
        except OSError as exc:
            self.host.app.toast(safe(self.host.reason(exc)), "warning")
            return
        if old.saving or (
            old.dirty
            and not self.host.app.confirm("Reload", "Discard unsaved changes in " + old.name + "?")
        ):
            new.close()
            return False
        new.id = old.id
        new.generation = old.generation + 1
        old.state.capture(old.view)
        as_picture = old.state.mode == "image"
        new.state = old.state
        new.auto_language = old.auto_language
        new.state.selection = None
        new.state.bookmarks.clear()
        if new.image and (as_picture or old.picture_error):
            new.state.mode = "image"
        elif new.binary:
            new.state.mode = "hex"
        elif as_picture:
            new.state.mode = "source"
        new.state.restore(new.view)
        new.view.set_hex(new.binary or (old.view.hex and not as_picture))
        new.view.set_syntax(old.view.syntax)
        new.view.line_numbers = old.view.line_numbers
        new.view.show_whitespace = old.view.show_whitespace
        if old.preview is not None:
            new.state.preview_top = old.preview.top
        if old.widget is old.preview and not new.binary:
            error = markdown.show(new)
            if error:
                self.host.app.toast(error, "warning")
        self.ws.docs[self.ws.docs.index(old)] = self.ws.active = new
        old.close(discard=True)
        self.unpair()
        return True

    def close_tab(self):
        doc = self.ws.active
        if not doc:
            return

        def finish(ok):
            if ok:
                self.ws.active = doc
                self.ws.close(discard=True)
                self.host.emit("closed", doc)
                self.unpair()

        self.resolve_close([doc], finish)

    def back(self):
        self.sync_focus()
        d = self.ws.active
        if d and d.saving:
            d.saving.cancel()
        elif d and self.active_pane.steps:
            self.active_pane.cancel_promotion()
        elif self.diff:
            self.unpair()
        elif d and d.state.mode == "editor":
            if (
                not self.active_pane.editor.on_key("ESCAPE", self.host.app)
                and self.active_pane.live
            ):
                self.set_mode("editor")
        elif d and d.view.busy:
            d.view.cancel()
        elif self.ws.pair:
            self.unpair()
        elif d:
            self.close_tab()
        return True

    def open_path(self, path, source=None, *, refresh=True):
        if self.disposed:
            raise RuntimeError("Workspace disposed")
        try:
            doc = self.ws.open(path, source)
            if doc.buffer is None and markdown.recognized(doc) and doc.preview is None:
                error = markdown.show(doc)
                if error:
                    self.host.app.toast(error, "warning")
            self.ws.pair = self.diff = None
            if refresh:
                self.refresh()
                self.host.emit("active", doc)
            return doc
        except (OSError, ValueError) as exc:
            self.errors.append(self.host.reason(exc))

    def select(self, i, app=None):
        self.ws.pair = self.diff = None
        self.suspended_pair = None
        self.ws.active = self.ws.docs[i % len(self.ws.docs)]
        self.host.emit("active", self.ws.active)
        self.refresh()
