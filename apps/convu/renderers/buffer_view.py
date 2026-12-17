"""Borrow a session's current bytes for source and hex inspection."""

from console_ui.editbuf import BufferSource

from ..core.renderer_base import BaseRenderer


class BufferRenderer(BaseRenderer):
    """Own only the adapter. The editor and the session retain their undo history."""

    def __init__(self):
        self.source = None
        self.revision = None

    def attach(self, doc, host):
        if doc.buffer is None:
            return doc.view
        if self.source is None:
            self.source = BufferSource(doc.buffer)
            doc.listeners.append(self.changed)
            self.previous_capture = getattr(doc.view, "key_capture", None)
            doc.view.key_capture = self.capture_key
        doc.view.set_follow(False)
        doc.state.follow = False
        if doc.view.source is not self.source or self.revision != doc.revision:
            self.invalidate(doc)
        return doc.view

    def capture_key(self, widget, key, app):
        if key in ("f", "F"):
            return None
        if self.previous_capture:
            return self.previous_capture(widget, key, app)
        return key

    def changed(self, doc):
        # A hidden viewer can wait until the user actually asks for it.
        if doc.state.mode in ("source", "hex"):
            self.invalidate(doc)

    def invalidate(self, doc):
        view = doc.view
        if view.source is not None:
            self.capture(doc)
        doc.state.selection = None
        doc.state.follow = False
        doc.state.offset = min(doc.state.offset, max(0, self.source.size - 1))
        doc.hex_origin = None
        view.set_source(self.source, title=doc.name)
        self.restore(doc)
        self.revision = doc.revision

    def release(self, doc):
        if self.source is None:
            return
        doc.listeners.remove(self.changed)
        doc.view.key_capture = self.previous_capture
        if doc.view.source is self.source:
            self.capture(doc)
            doc.view.set_source(None)
        self.source.close()
        self.source = self.revision = None
