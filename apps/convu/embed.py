"""Mountable ConVU components. Importing this module never starts an application."""

import os
import tarfile
import zipfile

from console_ui.widgets import Label
from .renderers.editor import EditorRenderer, read_only_reason
from .renderers.buffer_view import BufferRenderer
from .renderers.live_preview import LivePreview
from .core.persistence import Save, check_target
from console_ui.widgets_layout import Flex, Tabs, SplitPane

from . import commands as registry
from .core import browse
from .core.document import safe
from .core.host import DocumentHost, DocumentEvent
from .core.session import CHUNK, DocumentSession
from .core.workspace import Workspace
from .renderers import markdown, hex_view
from .renderers.compare import compare

__all__ = [
    "DocumentSession",
    "DocumentHost",
    "DocumentEvent",
    "DocumentPane",
    "DocumentSplit",
    "DocumentWorkspace",
]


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
    """One document. Detach preserves the session, dispose closes it."""

    def __init__(self, session, host, features=("viewer",), *, boxed=True):
        self.workspace = None
        super().__init__(0, 0, 40, 10)
        self.host = host
        self.features = frozenset(features)
        self.boxed = boxed
        self.session = session
        self.editor = self.live = None
        self.edit_renderer = EditorRenderer(self.save_key)
        self.inspector = BufferRenderer()
        self.pending_mode = "editor"
        self.timer = self.steps = None
        self.attached = False
        self.was_dirty = session.dirty
        self.attach()

    def attach(self):
        doc = self.session
        if self.attached:
            return
        if doc.closed or doc.owner is not None:
            raise ValueError("Session closed or already mounted")
        if doc.dirty and "editor" not in self.features:
            raise ValueError("Unsaved changes require an editor")
        want_editor = doc.state.mode == "editor" and "editor" in self.features and doc.can_edit
        if doc.state.mode == "editor":
            doc.state.mode = "hex" if doc.view.hex else "source"
        if "viewer" not in self.features and ("editor" not in self.features or not doc.can_edit):
            raise ValueError("No compatible view")
        if doc.view.source is None:
            doc.view.set_source(doc.source)
            doc.state.restore(doc.view)
        if doc.buffer is not None:
            self.inspector.attach(doc, self.host)
        doc.owner = self
        doc.listeners.append(self.changed)
        self.attached = True
        self.refresh_view()
        if doc.dirty or "viewer" not in self.features or want_editor:
            self.set_mode("editor")

    def changed(self, doc):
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
            self.host.emit("error", doc, safe(exc))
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
                self.editor = self.edit_renderer.attach(doc, self.host)
                self.editor.key_capture = self.editor_key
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
        doc.state.capture(doc.view)
        doc.view.cancel(quiet=True)
        if doc.view.follow:
            doc.view.set_follow(False)
        if doc.saving:
            doc.saving.cancel()
        self.stop_live()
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

    def save(self, doc=None, *, save_as=False, callback=None):
        doc = doc or self.ws.active
        app = self.host.app

        def done(ok, error=""):
            if error:
                app.toast(safe(error), "warning")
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

        if (
            doc not in self.panes
            or doc.saving
            or doc.buffer is None
            or "editor" not in self.features
        ):
            return done(False)
        editor = self.panes[doc].editor
        if not editor:
            return done(False)
        try:
            path = doc.path
            if save_as or doc.untitled:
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

    def reload(self, old):
        try:
            new = DocumentSession(old.path)
        except OSError as exc:
            self.host.app.toast(safe(exc), "warning")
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
        new.state = old.state
        new.auto_language = old.auto_language
        new.state.selection = None
        new.state.bookmarks.clear()
        if new.binary:
            new.state.mode = "hex"
        new.state.restore(new.view)
        new.view.set_hex(new.binary or old.view.hex)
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
            self.errors.append(str(exc))

    def select(self, i, app=None):
        self.ws.pair = self.diff = None
        self.suspended_pair = None
        self.ws.active = self.ws.docs[i % len(self.ws.docs)]
        self.host.emit("active", self.ws.active)
        self.refresh()
