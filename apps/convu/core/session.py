"""Document identity and ownership, independent of the app and its widgets."""

import codecs
import os
import tempfile
from concurrent.futures import CancelledError
from itertools import count
from uuid import uuid4

from console_ui.bytesource import ByteSource, BytesSource
from console_ui.editbuf import EditBuffer
from .document import RELEASED, DocumentModel, FileSource

CHUNK = 256 * 1024
_untitled = count(1)


def fingerprint(st):
    # Windows path stat and descriptor stat can disagree about creation time.
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns


class _Snapshot(ByteSource):
    """Private, seekable backing store for original pieces."""

    def __init__(self):
        self.file = tempfile.TemporaryFile()
        self.length = 0

    @property
    def size(self):
        return self.length

    def read(self, off, n):
        self.file.seek(off)
        return self.file.read(n)

    def close(self):
        self.file.close()


class _SessionBuffer(EditBuffer):
    """Report one completed change to the session per undo or redo group."""

    replaying = False

    def _replay(self, operation):
        self.replaying = True
        try:
            changed = operation()
        finally:
            self.replaying = False
        if changed:
            self.after_replay()
        return changed

    def undo(self):
        return self._replay(super().undo)

    def redo(self):
        return self._replay(super().redo)


class DocumentSession(DocumentModel):
    """One durable session per document. Presentation may detach independently."""

    def __init__(self, path, source=None, *, owns_source=True):
        self.id = uuid4().hex
        initial = os.stat(path) if source is None else None
        self.identity = fingerprint(initial) if initial else None
        self.buffer = None
        self.revision = 0
        self.owner = None
        self.listeners = []
        self.pending = None
        self.saving = None
        self.conflict = False
        self.untitled = False
        self.auto_language = True
        super().__init__(path, source, owns_source=owns_source)
        self.can_edit = (
            not self.virtual
            and not self.binary
            and os.access(self.path, os.W_OK)
            and bool(initial.st_mode & 0o222)
        )

    @classmethod
    def open(cls, path, editable=False):
        doc = cls(path)
        if editable:
            try:
                doc.promote()
            except BaseException:
                doc.close()
                raise
        return doc

    @classmethod
    def from_source(cls, source, title, owns_source=False):
        return cls(title, source, owns_source=owns_source)

    @classmethod
    def new(cls, path=None):
        doc = cls(path or f"Untitled {next(_untitled)}", BytesSource())
        doc.can_edit = True
        doc.untitled = path is None
        doc.virtual = False
        doc._bind(doc.source)
        return doc

    @property
    def dirty(self):
        return self.buffer is not None and self.buffer.modified

    @property
    def saved_revision(self):
        return self.buffer.saved_gid if self.buffer is not None else 0

    def _bind(self, original):
        self.buffer = _SessionBuffer(original)
        self.buffer.after_replay = self._publish
        self.buffer.listen(self._changed)

    def _changed(self, pos, removed, inserted):
        if not self.buffer.replaying:
            self._publish()

    def _publish(self):
        self.revision += 1
        self.state.bookmarks.clear()
        self.state.selection = self.view.selection = self.view.match = None
        for callback in tuple(self.listeners):
            callback(self)

    def promotion(self):
        """Yield progress per chunk. Closing the iterator aborts without publishing."""
        if self.closed or not self.can_edit:
            raise PermissionError("Document is read-only")
        if self.buffer is not None:
            return
        if self.pending is not None:
            raise RuntimeError("Promotion in progress")
        snap = _Snapshot()
        self.pending = snap
        self.generation += 1
        generation = self.generation
        try:
            with open(self.path, "rb") as stream:

                def check():
                    if self.closed or generation != self.generation:
                        raise CancelledError()
                    if (
                        fingerprint(os.fstat(stream.fileno())) != self.identity
                        or fingerprint(os.stat(self.path)) != self.identity
                    ):
                        raise OSError("File changed. Reload before editing.")

                check()
                size = self.identity[2]
                decoder = codecs.getincrementaldecoder("utf-8")()
                while snap.size < size:
                    chunk = stream.read(min(CHUNK, size - snap.size))
                    try:
                        decoder.decode(chunk, final=snap.size + len(chunk) == size)
                        if b"\0" in chunk:
                            raise ValueError("Null byte")
                    except ValueError as exc:
                        self.binary = True
                        self.can_edit = False
                        raise OSError("Binary or unsupported text encoding. Read-only.") from exc
                    if not chunk or snap.file.write(chunk) != len(chunk):
                        raise OSError("Incomplete snapshot")
                    snap.length += len(chunk)
                    yield snap.size, size
                    check()
                snap.file.flush()
                check()
            self._bind(snap)
        finally:
            self.pending = None
            if self.buffer is None:
                snap.close()

    def promote(self, progress=None):
        """Synchronous convenience for non-interactive hosts. False cancels."""
        steps = self.promotion()
        try:
            for copied, total in steps:
                if progress and progress(copied, total) is False:
                    raise CancelledError()
        finally:
            steps.close()
        return self.buffer

    def release(self):
        """Close the file and keep the shown page. See DocumentPane.release()."""
        if self.closed or self.saving or self.virtual:
            return False
        if self.pending is not None:
            return False
        source = self.source
        if isinstance(source, FileSource) and not self.released:
            self.view.set_follow(False)
            # A buffer reads its private copy, so only a plain viewer needs the page.
            around = self.state.offset
            if self.buffer is None and self.view.source is source:
                around = self.view.visible_range()[0]
            if self.buffer is None:
                self.view.cancel(quiet=True)
            source.release(around)
            if self.buffer is None and self.partial:
                self.view.message = RELEASED
        return True

    def close(self, *, discard=False):
        if self.closed:
            return
        if self.dirty and not discard:
            raise RuntimeError("Unsaved edits")
        if self.saving:
            self.saving.cancel()
        if self.owner is not None:
            self.owner.detach()
        if self.pending is not None:
            self.pending.close()
        if self.buffer is not None:
            self.buffer.unlisten(self._changed)
            self.buffer.after_replay = lambda: None
            if self.buffer.original is not self.source:
                self.buffer.original.close()
        self.listeners.clear()
        super().close()
