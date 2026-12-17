"""Run python -S -m apps.convu.tests.benchmark from the checkout."""

import platform
import statistics
import tempfile
import time
import tracemalloc
from pathlib import Path

from console_ui.testing import Harness
from console_ui.widgets_edit import EditorView
from apps.convu.app import ViewerApp
from apps.convu.embed import DocumentSession


def elapsed(fn):
    start = time.perf_counter()
    fn()
    return (time.perf_counter() - start) * 1000


def main():
    print(platform.system(), platform.python_version())
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "notes.md"
        path.write_bytes(b"# Heading\n\nSome **text** here.\n\n" * 256)
        start = time.perf_counter()
        app = ViewerApp([path], edit=True)
        harness = Harness(app, (100, 30))
        harness.frame()
        print("first paint ms", round((time.perf_counter() - start) * 1000, 2))
        pane = app.workspace.active_pane
        samples = [elapsed(lambda: harness.key("x")) for _ in range(20)]
        print("median input and frame ms", round(statistics.median(samples), 2))

        def preview():
            app.workspace.set_mode("live")
            harness.frame()

        print("initial live render ms", round(elapsed(preview), 2))
        pane.editor.insert_text("y")
        start = time.perf_counter()
        time.sleep(0.19)
        harness.key()
        assert pane.live.preview.text.startswith("x" * 20 + "y")
        print("debounced refresh incl. 190 ms wait", round((time.perf_counter() - start) * 1000, 2))
        app.workspace.dispose(discard=True)

        doc = DocumentSession.new()
        doc.buffer.insert(0, b"old value\n" * 1000)
        editor = EditorView(0, 0, 100, 30, buffer=doc.buffer)
        print("1000 replacements ms", round(elapsed(lambda: editor.replace_all("old", "new")), 2))
        assert doc.buffer.read(0, 3) == b"new"
        editor.close()
        doc.close(discard=True)

        large = Path(tmp) / "large.txt"
        with large.open("wb") as stream:
            for _ in range(64):
                stream.write(b"0123456789abcde\n" * 16384)
        doc = DocumentSession.open(large)
        steps = doc.promotion()
        next(steps)
        print("cancel after one chunk ms", round(elapsed(steps.close), 3))
        assert doc.pending is None
        tracemalloc.start()
        doc.promote()
        peak = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
        print("16 MiB snapshot peak traced KiB", round(peak / 1024))
        doc.close()


if __name__ == "__main__":
    main()
