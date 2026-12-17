from dataclasses import dataclass, field


@dataclass
class ViewportState:
    mode: str = "source"
    query: str = ""
    bookmarks: list = field(default_factory=list)
    ignore_case: bool = False
    preview_top: int = 0
    offset: int = 0
    pan: int = 0
    wrap: bool = True
    follow: bool = False
    encoding: str = "utf-8"
    selection: tuple = None
    syntax: str = "auto"
    editor_top: int = 0
    editor_pan: int = 0

    def capture(self, view):
        self.offset, self.pan = view.visible_range()[0], view.hscroll
        self.wrap, self.follow = view.wrap, view.follow
        self.encoding, self.selection = view.encoding, view.selection
        self.syntax = view.syntax

    def restore(self, view):
        view.set_encoding(self.encoding)
        view.set_syntax(self.syntax)
        view.set_wrap(self.wrap)
        view.goto_offset(self.offset)
        view.hscroll, view.selection = self.pan, self.selection
        view.set_follow(self.follow)
