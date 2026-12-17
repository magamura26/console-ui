"""Run from the checkout with python -m examples.convu_embed [file].

A host with its own shortcuts, an independent reader and an in-memory scratch
editor. The scratch buffer intentionally has no persistence.
"""

import sys
from pathlib import Path

from console_ui.app import App
from apps.convu.embed import DocumentHost, DocumentPane, DocumentSession, DocumentSplit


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
                    {"label": "&Find in reader", "action": lambda _: self.reader.invoke("find")},
                    {"label": "&Remount reader  F6", "action": lambda _: self.remount()},
                    {"label": "&Live Markdown", "action": lambda _: self.toggle_live()},
                    {"label": "&Quit", "action": lambda _: self.quit()},
                ],
            )
        ]
        self.STATUS_KEYS = "Tab  Change focus   F6  Remount reader   Ctrl+Q  Quit"
        self.keymap.bind("app.quit", ["CTRL_Q"])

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


if __name__ == "__main__":
    SampleHost(sys.argv[1] if len(sys.argv) > 1 else Path(__file__)).run()
