"""Per-host services. Components never install actions on the host's App."""

from dataclasses import dataclass


@dataclass(frozen=True)
class DocumentEvent:
    kind: str
    document_id: str
    revision: int
    value: object = None


class DocumentHost:
    def __init__(self, app, *, notify=None, confirm_discard=None):
        self.app = app
        self.notify = notify
        self.confirm_discard = confirm_discard

    def emit(self, kind, doc, value=None):
        if self.notify:
            self.notify(DocumentEvent(kind, doc.id, doc.revision, value))

    def allow_close(self, doc):
        return not doc.dirty or bool(self.confirm_discard and self.confirm_discard(doc))

    def schedule(self, callback):
        return self.app.call_later(0.001, callback)

    def focused(self):
        return self.app.focused()
