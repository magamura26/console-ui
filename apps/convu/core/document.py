import codecs
import os
import threading
from console_ui.bytesource import PENDING, ByteSource, BytesSource, LocalSource
from console_ui.widgets_view import FileViewer
from .picture import probe
from .viewport import ViewportState

SAMPLE = 65536
RELEASED = "File released. Reload to read on."


def safe(text):
    return "".join(c if c.isprintable() else "�" for c in str(text))


def sniff(source):
    """Return (sample, binary, picture) from the first bytes of a source.

    One place decides how a file opens, for DocumentModel and describe().
    sample is None while the first bytes are still on their way. So it is for
    a source that opens its file on a thread of its own and says so with
    "opened" False: its size is not known then, and 0 is not that of the file.
    """
    if not getattr(source, "opened", True):
        return None, False, None
    sample = source.read(0, min(SAMPLE, source.size, source.max_read))
    if sample is PENDING:
        return None, False, None
    try:
        codecs.getincrementaldecoder("utf-8-sig")().decode(
            sample, final=len(sample) == source.size
        )
        binary = b"\0" in sample
    except UnicodeDecodeError:
        binary = True
    return sample, binary, probe(sample, source.size)


def trouble(source):
    """Why a pending read of this source will not be answered, or ""."""
    if getattr(source, "kept", None) is not None:
        return RELEASED
    if source.error:
        code, detail = source.error
        return safe(detail or code)
    return ""


class FileSource(LocalSource):
    """A local file whose handle can be given back while its page stays readable.

    Windows refuses to replace an open file or to rename a folder holding
    one. After release() reads are answered from the kept bytes. Nothing can
    answer the rest, so those reads call on_miss for whoever waits.
    Reads and release() may come from different threads.
    """

    KEEP = 1024 * 1024
    PAGE = 4096
    on_miss = None

    def __init__(self, path):
        self.guard = threading.RLock()
        self.kept = None
        super().__init__(path, use_mmap=False)

    def read(self, off, n):
        with self.guard:
            if self.kept is None:
                return super().read(off, n)
            if n <= 0 or off < 0 or off >= self.size:
                return b""
            start, data = self.kept
            if start <= off < start + len(data):
                # Short at the end of the kept part, so a search sees all of it.
                return data[off - start : off - start + n]
        if self.on_miss:
            self.on_miss(RELEASED)
        return PENDING

    def release(self, around=0):
        """Keep up to KEEP bytes around an offset and close the handle."""
        with self.guard:
            if self.kept is None:
                start = max(0, min(around - self.KEEP // 2, self.size - self.KEEP))
                # Viewers cache whole pages, so do not begin inside one.
                start += -start % self.PAGE
                data = super().read(start, self.KEEP)
                self.kept = start, data or b""
                self.max_read = self.PAGE
                self.close()

    def close(self):
        with self.guard:
            super().close()


class SuppliedSource(ByteSource):
    """Another program's source. A read that raises becomes an error state.

    Viewers read while they draw, where an exception would end the program.
    """

    on_miss = None
    failure = None

    def __init__(self, inner):
        self.inner = inner
        self.pushes = getattr(inner, "pushes", False)
        self.max_read = getattr(inner, "max_read", ByteSource.max_read)
        self.last_size = inner.size

    @property
    def size(self):
        try:
            self.last_size = self.inner.size
        except Exception as exc:  # noqa: BLE001
            self.failed(exc)
        return self.last_size

    @property
    def opened(self):
        """False while the inner source has yet to open its file."""
        return getattr(self.inner, "opened", True)

    @property
    def error(self):
        return self.failure or getattr(self.inner, "error", None)

    def failed(self, exc):
        failure = "io", safe(exc) or type(exc).__name__
        if failure != self.failure:
            self.failure = failure
            self._notify("error")

    def read(self, off, n):
        try:
            return self.inner.read(off, n)
        except Exception as exc:  # noqa: BLE001
            self.failed(exc)
        if self.on_miss:
            self.on_miss(trouble(self))
        return PENDING

    def refresh(self):
        try:
            changed = self.inner.refresh()
        except Exception as exc:  # noqa: BLE001
            self.failed(exc)
            return True
        return changed

    def relay(self, source, what):
        if what == "data":
            self.failure = None
        self._notify(what)

    def subscribe(self, fn):
        super().subscribe(fn)
        self.inner.subscribe(self.relay)

    def unsubscribe(self, fn):
        super().unsubscribe(fn)
        if not self.__dict__.get("_subs"):
            self.inner.unsubscribe(self.relay)

    def close(self):
        self.inner.close()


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
            source = FileSource(self.path)
        self.source = source
        #: True until the first bytes of a remote source have arrived.
        self.unsniffed = False
        self.state = ViewportState()
        self.generation = 0
        self.closed = False
        self.preview = None
        # The header read here, the widget once decoded, or why it cannot be.
        self.image = self.picture = None
        self.picture_error = ""
        try:
            sample, self.binary, self.image = sniff(source)
            self.unsniffed = sample is None
            if self.virtual and type(source) is not BytesSource:
                self.source = source = SuppliedSource(source)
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
            if self.image:
                self.state.mode = "image"
            elif self.binary:
                self.state.mode = "hex"
        except Exception:
            if self.owns_source:
                source.close()
            raise

    @property
    def widget(self):
        if self.state.mode == "markdown" and self.preview is not None:
            return self.preview
        if self.state.mode == "image" and self.picture is not None:
            return self.picture
        return self.view

    @property
    def released(self):
        """True after the file was given back and only the kept page is left."""
        return getattr(self.source, "kept", None) is not None

    @property
    def partial(self):
        """True when release() could not keep the whole file."""
        return self.released and len(self.source.kept[1]) < self.source.size

    def sniff_again(self):
        """Look at the first bytes once more. False while they are missing."""
        if self.unsniffed and not self.closed:
            sample, binary, image = sniff(self.source)
            if sample is None:
                return False
            self.unsniffed = False
            self.binary, self.image = binary, image
        return not self.unsniffed

    def close(self):
        if not self.closed:
            self.closed = True
            self.generation += 1
            self.view.close()
            self.picture = None
            if self.owns_source:
                self.source.close()
