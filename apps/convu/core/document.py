import codecs
import os
from console_ui.bytesource import LocalSource
from console_ui.widgets_view import FileViewer
from .viewport import ViewportState


def safe(text):
    return "".join(c if c.isprintable() else "�" for c in str(text))


class DocumentModel:
    """One owner for the source, with a persistent source viewer."""

    def __init__(self, path, source=None, *, owns_source=True):
        self.path = os.path.abspath(path)
        self.name = safe(os.path.basename(self.path))
        self.virtual = source is not None
        self.owns_source = source is None or owns_source
        if source is None:
            if not os.path.isfile(self.path):
                raise OSError("Not a regular file: " + self.path)
            source = LocalSource(self.path, use_mmap=False)
        self.source = source
        self.state = ViewportState()
        self.generation = 0
        self.closed = False
        self.preview = None
        try:
            sample = source.read(0, min(65536, source.size, source.max_read)) or b""
            try:
                codecs.getincrementaldecoder("utf-8-sig")().decode(
                    sample, final=len(sample) == source.size
                )
                self.binary = b"\0" in sample
            except UnicodeDecodeError:
                self.binary = True
            self.view = FileViewer(
                0,
                0,
                40,
                10,
                source=source,
                title=self.name,
                hex=self.binary,
                syntax=None if self.binary else "auto",
            )
            if self.binary:
                self.state.mode = "hex"
        except Exception:
            if self.owns_source:
                source.close()
            raise

    @property
    def widget(self):
        return (
            self.preview
            if self.state.mode == "markdown" and self.preview is not None
            else self.view
        )

    def close(self):
        if not self.closed:
            self.closed = True
            self.generation += 1
            self.view.close()
            if self.owns_source:
                self.source.close()
