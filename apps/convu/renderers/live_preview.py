"""Live Markdown over the same unsaved EditBuffer as the text editor."""

from console_ui.widgets import place
from console_ui.widgets_layout import SplitPane

from ..core.document import safe
from ..core.renderer_base import BaseRenderer
from . import markdown


class _Split(SplitPane):
    """Keep the editor mounted once, also when the terminal gets narrow."""

    narrow_preview = False
    on_reflow = None
    on_draw = None
    geometry = None

    @property
    def narrow(self):
        return self.w < 72

    @property
    def min_wh(self):
        return self.first.min_wh

    def children(self):
        if self.narrow:
            return (self.second if self.narrow_preview else self.first,)
        return super().children()

    def layout(self):
        if self.narrow:
            place(self.children()[0], self.x, self.y, self.w, self.h)
            divider = None
        else:
            divider = super().layout()
        geometry = self.w, self.h, divider, self.narrow_preview, self.first.encoding
        if geometry != self.geometry:
            self.geometry = geometry
            if self.on_reflow:
                self.on_reflow()
        return divider

    def draw(self, scr, t, app, focused):
        self.layout()
        if self.on_draw:
            self.on_draw()
        if self.narrow:
            self.draw_children(scr, t, app, focused)
        else:
            super().draw(scr, t, app, focused)

    def on_divider(self, lx, ly):
        return not self.narrow and super().on_divider(lx, ly)

    def on_wheel(self, d, app):
        if app.mouse_at is None:
            return super().on_wheel(d, app)
        x, y = app.mouse_at
        child = self.child_at(x - self.x, y - self.y)
        if child is None or child.disabled:
            return False
        return child.on_wheel(d, app) is not False


class LivePreview(BaseRenderer):
    """The host owns the editor. This adapter owns only preview and callbacks."""

    def __init__(self, editor):
        self.editor = editor
        self.doc = self.timer = self.split = self.preview = None
        self.active = False
        self.generation = 0
        self.rendered = None
        self.paused = False
        self.anchor = (0, None)
        self.synced = None

    def attach(self, doc, host):
        if (
            not markdown.recognized(doc)
            or doc.buffer is None
            or self.editor.buffer is not doc.buffer
        ):
            raise ValueError("Live preview requires an editable Markdown document")
        if self.doc is not None:
            raise ValueError("Live preview already mounted")
        self.doc, self.host = doc, host
        editor = self.editor
        rect = editor.x, editor.y, editor.w, editor.h
        self.preview = markdown.Preview(*rect, title="Live Preview", on_link=markdown._destination)
        self.preview.frame = editor.frame
        self.split = _Split(*rect, first=editor, second=self.preview, min_size=16)
        self.split.on_reflow = self._reflow
        self.split.on_draw = self.sync
        self.synced = None
        doc.listeners.append(self.invalidate)
        self.rendered = None
        self.paused = False
        self.anchor = (doc.state.preview_top, None)
        self.resume()
        return self.split

    def widget(self, doc):
        return self.split

    def toggle_narrow(self):
        if not self.split or not self.split.narrow:
            return False
        self.split.narrow_preview = not self.split.narrow_preview
        self.split.layout()
        return True

    def _cancel(self):
        self.generation += 1
        if self.timer is not None:
            self.timer.cancel()
            self.timer = None

    def _reflow(self):
        # Width-dependent rendering is cached by MarkdownView. Only requeue
        # pending edits, never re-read an unchanged buffer while dragging.
        if self.timer is not None or self.rendered != self._key()[:3]:
            self.invalidate(self.doc)
        else:
            self.generation += 1

    def _key(self):
        return self.doc.id, self.doc.revision, self.editor.encoding, self.generation

    def invalidate(self, doc):
        if doc is self.doc and self.active and not doc.closed:
            self._cancel()
            key = self._key()
            self.timer = self.host.app.call_later(0.180, lambda: self._refresh(key))

    def _valid(self, key):
        return self.active and not self.doc.closed and key == self._key()

    def _refresh(self, key):
        if not self._valid(key):
            return
        self.timer = None
        error = None
        try:
            if self.doc.buffer.size > markdown.PREVIEW_LIMIT:
                raise ValueError("Markdown exceeds 2 MiB")
            text = markdown._read(self.doc, self.editor.encoding)
        except (ValueError, OSError) as exc:
            error = safe(exc)
            text = "Preview paused. " + error
        if not self._valid(key):
            return
        if not self.paused and self.rendered is not None:
            self.capture(self.doc)
        if text != self.preview.text:
            self.preview.replace(text, (0, None) if error else self.anchor)
        self.paused = bool(error)
        self.rendered = key[:3]

    #: Share of the preview's height at its top and at its bottom where the
    #: cursor's rendered line makes the preview move.
    follow_margin = 0.10

    def sync(self):
        """Keep the editor's cursor line in view in the preview, lazily.
        While that line is shown in the middle of the preview the preview
        stays still. When it falls into the top or bottom ``follow_margin``
        of the preview, the preview scrolls just enough to bring it back to
        that edge. When it is off the preview (a page key, a jump, an edit
        that moved the text), the preview scrolls so the line sits on the
        same row as the cursor in the editor. Runs before each draw but looks only when
        the cursor line, its row, the rendered text or the preview size
        changed, so a wheel scroll of the preview stays until then."""
        preview = self.preview
        if not self.active or preview is None or self.paused or self.rendered is None:
            return
        line = self.editor.position()[0]
        offset = self.editor.cursor_row()
        if line is None or offset is None:
            return
        key = line, offset, self.rendered, preview.w, preview.h
        if key == self.synced:
            return
        self.synced = key
        target = preview.row_of_line(line - 1)
        vis = max(1, preview.frame_inset()[3])
        margin = max(1, int(vis * self.follow_margin))
        pos = target - preview.top
        if margin <= pos <= vis - 1 - margin:
            return
        if 0 <= pos < margin:
            preview.scroll_to(max(0, target - margin))
        elif vis - 1 - margin < pos < vis:
            preview.scroll_to(max(0, target - (vis - 1 - margin)))
        else:
            preview.scroll_to(max(0, target - offset))

    def capture(self, doc):
        if self.preview and not self.paused:
            self.anchor = self.preview.anchor()
            doc.state.preview_top = self.anchor[0]

    def restore(self, doc):
        self.resume()

    def suspend(self):
        if self.active:
            self.capture(self.doc)
            self.active = False
            self._cancel()

    def resume(self):
        if self.active or self.doc is None or self.doc.closed:
            return
        self.active = True
        key = self._key()
        if self.rendered != key[:3]:
            self._refresh(key)

    def release(self, doc):
        if self.doc is None:
            return
        self.suspend()
        if self.invalidate in self.doc.listeners:
            self.doc.listeners.remove(self.invalidate)
        self.split.on_reflow = None
        self.split.on_draw = None
        self.doc =self.split = self.preview = None
