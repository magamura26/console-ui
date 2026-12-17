import os
from .document import safe
from .session import DocumentSession


class Workspace:
    def __init__(self):
        self.docs = []
        self.active = None
        self.pair = None

    def open(self, path, source=None):
        key = os.path.normcase(os.path.abspath(path))
        for doc in self.docs:
            if not doc.untitled and os.path.normcase(doc.path) == key:
                if source is not None:
                    source.close()
                self.active = doc
                return doc
        self.active = DocumentSession(path, source)
        self.docs.append(self.active)
        return self.active

    def label(self, doc):
        return ("* " if doc.dirty else "") + self._label(doc)

    def _label(self, doc):
        parts = doc.path.split(os.sep)
        for i in range(1, len(parts) + 1):
            suffix = parts[-i:]
            if sum(d.path.split(os.sep)[-i:] == suffix for d in self.docs) == 1:
                return safe(os.sep.join(suffix))
        return doc.name

    def close(self, *, discard=False):
        doc = self.active
        if doc:
            i = self.docs.index(doc)
            doc.close(discard=discard)
            self.docs.remove(doc)
            self.pair = None
            self.active = self.docs[min(i, len(self.docs) - 1)] if self.docs else None
