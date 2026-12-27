"""Run from the checkout with python -m examples.convu_embed [--edit] [file].

A host with its own shortcuts, an independent reader and an in-memory scratch
editor. The scratch buffer intentionally has no persistence. The reader changes
its document in place and can give the file back to other programs.

With --edit a second host opens the file in an editor that saves.
"""

import sys
from pathlib import Path

from console_ui.app import App
from apps.convu.embed import (
    DocumentHost,
    DocumentPane,
    DocumentSession,
    DocumentSplit,
    DocumentWorkspace,
    describe,
)


class SampleHost(App):
    def __init__(self, path):
        super().__init__(title="Reader and scratchpad", system_menu=False)
        host = DocumentHost(
            self,
            confirm_discard=lambda doc: self.confirm(
                "Unsaved scratchpad", "Discard your notes and quit?"
            ),
        )
        self.reader = DocumentPane(DocumentSession.open(path), host)
        scratch = DocumentSession.new("scratch.md")
        scratch.name = "Scratchpad (not saved)"
        self.notes = DocumentPane(scratch, host, features={"editor"})
        self.split = self.add(
            DocumentSplit(*self.page_rect(), first=self.reader, second=self.notes)
        )
        self.on_resize = self.resize
        self.actions.add(
            "sample.remount", lambda *_: self.remount(), keys=("F6",), label="Remount reader"
        )
        self.menubar = [
            (
                "&Sample",
                [
                    {"label": "&Open in reader", "action": lambda _: self.open()},
                    {"label": "&Hex or picture", "action": lambda _: self.reader.invoke("hex")},
                    {"label": "R&elease the file", "action": lambda _: self.reader.release()},
                    {"label": "&Find in reader", "action": lambda _: self.reader.invoke("find")},
                    {"label": "&Remount reader  F6", "action": lambda _: self.remount()},
                    {"label": "&Live Markdown", "action": lambda _: self.toggle_live()},
                    {"label": "&Quit", "action": lambda _: self.quit()},
                ],
            )
        ]
        self.STATUS_KEYS = "Tab  Change focus   F6  Remount reader   Ctrl+Q  Quit"
        self.keymap.bind("app.quit", ["CTRL_Q"])

    def open(self, path=None):
        """The quick view of a file manager: one pane, one document at a time."""
        path = path or self.file_dialog("Open in reader")
        if not path:
            return
        kind = describe(path)
        if kind == "unreadable":
            self.toast("Cannot read this file", "warning")
            return
        # The file may change after describe(), and a session that show() does
        # not take is still ours to close.
        try:
            session = DocumentSession.open(path)
        except OSError as exc:
            self.toast(str(exc), "warning")
            return
        shown = False
        try:
            shown = self.reader.show(session)
        except ValueError as exc:
            self.toast(str(exc), "warning")
        finally:
            if not shown:
                session.close()
        if shown and kind == "markdown":
            self.reader.set_mode("markdown")

    def toggle_live(self):
        if self.notes.live and self.notes.live.split.narrow:
            self.notes.live.toggle_narrow()
        else:
            self.notes.set_mode("editor" if self.notes.live else "live")
        self.split.layout()

    def resize(self, app):
        s = self.split
        s.x, s.y, s.w, s.h = self.page_rect()
        s.layout()

    def remount(self):
        self.reader.detach()
        self.reader.attach()
        self.split.layout()

    def quit(self):
        self.notes.request_close(self.finish)

    def finish(self, accepted):
        if accepted:
            self.reader.dispose()
            super().quit()


class EditorHost(App):
    """One editor that saves, driven through commands() and invoke()."""

    def __init__(self, path):
        super().__init__(title="Hosted editor", system_menu=False)
        host = DocumentHost(self, notify=self.notify_document)
        self.editor = self.add(
            DocumentWorkspace(host, features=("viewer", "editor"), on_layout=self.focus_document)
        )
        self.on_resize = self.resize
        ids = ("save", "save_as", "reload", "close")
        items = []
        for cmd in self.editor.commands():
            if cmd.id in ids:
                self.actions.add(
                    "sample." + cmd.id,
                    lambda *_, id=cmd.id: self.editor.invoke(id),
                    keys=cmd.keys,
                    label=cmd.label,
                    enabled=lambda *_, cmd=cmd: cmd.enabled(),
                )
                items.append(
                    {"label": cmd.label, "action": lambda _, id=cmd.id: self.editor.invoke(id)}
                )
        self.menubar = [("&File", items)]
        self.STATUS_KEYS = "Ctrl+S  Save   Ctrl+W  Close   Ctrl+Q  Quit"
        self.keymap.bind("app.quit", ["CTRL_Q"])
        self.resize(self)
        self.editor.open_path(path)
        self.editor.set_mode("editor")

    def focus_document(self, workspace):
        # The tab row is the first focus stop, the document the second.
        self.focus_idx = 1

    def notify_document(self, event):
        if event.kind == "error":
            self.toast(event.value, "warning")
        elif event.kind == "closed":
            super().quit()

    def resize(self, app):
        w = self.editor
        w.x, w.y, w.w, w.h = self.page_rect()
        w.refresh()

    def quit(self):
        # Asks to save, discard or cancel when there are unsaved changes.
        self.editor.request_close(self.finish)

    def finish(self, accepted):
        if accepted:
            super().quit()


if __name__ == "__main__":
    args = [arg for arg in sys.argv[1:] if arg != "--edit"]
    host = EditorHost if "--edit" in sys.argv[1:] else SampleHost
    host(args[0] if args else Path(__file__)).run()
