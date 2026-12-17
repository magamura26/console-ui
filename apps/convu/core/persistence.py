"""Conflict checks around the framework's streamed, replace-on-success writer."""

import os
import stat

from console_ui.editbuf import FileSink
from .document import safe
from .session import fingerprint


class Conflict(OSError):
    pass


def identity(path):
    try:
        st = os.stat(path)
    except FileNotFoundError:
        if os.path.lexists(path):
            raise OSError("Broken symbolic link")
        return None
    if not stat.S_ISREG(st.st_mode):
        raise OSError("Choose a regular file")
    return fingerprint(st)


def check_target(doc, path, docs):
    real = os.path.normcase(os.path.realpath(path))
    target = identity(path)
    for other in docs:
        if other is doc or other.virtual:
            continue
        if other.saving and real == os.path.normcase(os.path.realpath(other.saving.path)):
            raise OSError("Another tab is saving to this file")
        if other.untitled:
            continue
        if real == os.path.normcase(os.path.realpath(other.path)) or (
            target and target[1] and other.identity and target[:2] == other.identity[:2]
        ):
            raise OSError("This file is open in another tab")
    return target


class _CheckedSink(FileSink):
    def __init__(self, operation):
        self.operation = operation
        super().__init__(operation.path)

    def close(self):
        op = self.operation
        op.check()
        if os.path.realpath(op.path) != self.path:
            raise Conflict("Symbolic link changed during save")
        super().close()


class Save:
    def __init__(self, doc, editor, path, expected, docs, callback):
        self.doc, self.editor = doc, editor
        self.path, self.expected = os.path.abspath(path), expected
        self.docs, self.callback = docs, callback
        self.revision = doc.revision
        self.generation = doc.generation
        self.sink = None

    def check(self):
        doc = self.doc
        if (
            doc.closed
            or doc.saving is not self
            or self.generation != doc.generation
            or self.revision != doc.revision
        ):
            raise OSError("Save superseded")
        if self.expected and not os.stat(self.path).st_mode & 0o222:
            raise PermissionError("Target is read-only")
        if check_target(doc, self.path, self.docs) != self.expected:
            raise Conflict("File changed during save")

    def start(self):
        doc, editor = self.doc, self.editor
        if doc.saving or doc.closed or editor.read_only or editor.buffer is not doc.buffer:
            self.callback(False, "Cannot start save")
            return False
        doc.saving = self
        doc.buffer.close_group()
        editor.set_read_only(True)
        try:
            self.check()
            self.sink = _CheckedSink(self)
            if not editor.save(self.sink, on_done=self.complete):
                raise OSError("Cannot start save")
        except (ValueError, OSError) as exc:
            self.finish(exc)
            return False
        return True

    def cancel(self):
        if self.doc.saving is self:
            self.editor.cancel()
            self.finish(OSError("Save cancelled"))

    def complete(self, editor, job):
        if self.doc.saving is self:
            self.finish(job.error)

    def finish(self, error):
        doc = self.doc
        if doc.saving is not self:
            return
        doc.saving = None
        self.editor.set_read_only(False)
        if error and self.sink:
            try:
                self.sink.abort()
            except OSError as cleanup:
                error = OSError(f"{error}. Cleanup failed. {cleanup}")
        if error is None:
            doc.path = self.path
            doc.name = safe(os.path.basename(self.path))
            doc.untitled = doc.conflict = False
            doc.buffer.close_group()
            for view in (doc.view, self.editor):
                view.path, view.title = doc.path, doc.name
                if doc.auto_language:
                    view.set_syntax("auto")
            try:
                doc.identity = identity(doc.path)
                if doc.identity is None:
                    raise Conflict("File disappeared after save")
            except OSError as exc:
                doc.conflict = True
                error = exc
        elif isinstance(error, Conflict):
            doc.conflict = True
        self.callback(error is None, safe(error) if error else "")
