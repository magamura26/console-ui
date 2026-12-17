from typing import Protocol


class RendererProtocol(Protocol):
    def widget(self, doc): ...
    def attach(self, doc, host): ...
    def invalidate(self, doc): ...
    def capture(self, doc): ...
    def restore(self, doc): ...
    def release(self, doc): ...


class BaseRenderer:
    """Source offsets are bytes, styled spans are character ranges."""

    def widget(self, doc):
        return doc.view

    def attach(self, doc, host):
        return self.widget(doc)

    def invalidate(self, doc):
        doc.widget.invalidate()

    def capture(self, doc):
        doc.state.capture(doc.view)

    def restore(self, doc):
        doc.state.restore(doc.view)

    def release(self, doc):
        doc.view.cancel(quiet=True)

    def comparison_rows(self, data):
        return data.splitlines()
