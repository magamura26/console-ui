"""Navigation commands shared by Convu menus and shortcuts."""

import os
from datetime import datetime

from console_ui.widgets import TextInput

from ..core.document import safe
from ..core.renderer_base import BaseRenderer
from ..core.search import search, search_args, symbols


class Navigation(BaseRenderer):
    def widget(self, doc):
        return doc.widget

    def source(self, app, doc):
        if doc.widget is not doc.view:
            doc.state.mode = "hex" if doc.view.hex else "source"
            if getattr(doc, "owner", None):
                doc.owner.refresh_view()
        return doc.view


def _leave_picture(app, doc):
    """A picture has no text or offsets. Search the bytes instead."""
    if doc.state.mode == "image":
        Navigation().source(app, doc)


def toggle_case(app, doc):
    doc.state.ignore_case = not doc.state.ignore_case
    app.toast("Ignore case" if doc.state.ignore_case else "Match case")


def _submit(app, doc, text, backwards, again=False):
    mode, term = search_args(text)
    if not term:
        app.toast("Enter a search term", "warning")
        return
    if doc.widget is not doc.view and mode != "text":
        if not app.confirm("Find", "Switch to source for a byte or regular expression search?"):
            return
        Navigation().source(app, doc)
    if not search(doc, text, backwards, again):
        app.toast(safe(doc.view.message or "Invalid search"), "warning")
    elif doc.widget is not doc.view and not doc.preview.highlight.found:
        app.toast("No matches in preview", "warning")


def find(app, doc, backwards=False):
    """A bottom field keeps source matches visible while the user types."""
    _leave_picture(app, doc)
    field = TextInput(0, 0, value=doc.state.query)
    if field.value:
        field.sel_anchor = 0
    view = doc.widget
    original = (view.top, doc.state.query)
    old_mark = view.match if view is doc.view else view.highlight
    old_line = doc.view.top_line
    old_row, old_pan, old_follow = doc.view.top_row, doc.view.hscroll, doc.view.follow
    generation = doc.generation
    timer = None

    def restore():
        doc.view.cancel(quiet=True)
        view.top, doc.state.query = original
        if view is doc.view:
            view.top_line = old_line
            view.top_row, view.hscroll, view.match = old_row, old_pan, old_mark
            view.set_follow(old_follow)
        else:
            view.highlight = old_mark

    def preview(value):
        if (
            not doc.closed
            and generation == doc.generation
            and doc.widget is view
            and value == field.value
        ):
            restore()
            search(doc, value, backwards)

    def draw(scr):
        field.y, field.w = scr.rows - 1, scr.cols
        field.label = "Find (re: / hex:)" if scr.cols >= 38 else "Find"
        field.draw(scr, app.palette, app, True)

    def handle(ev):
        nonlocal timer
        if ev in ("ESCAPE", "CTRL_C", "CTRL_Q"):
            return None
        if ev == "ENTER":
            return field.value
        before = field.value
        if isinstance(ev, tuple):
            if ev[0] == "MOUSE_DOWN" and ev[2] == field.y:
                field.on_click(app, ev[1], 0)
            elif ev[0] == "PASTE":
                field.on_paste(safe(ev[1]), app)
        else:
            field.on_key(ev, app)
        if field.value != before:
            if timer:
                timer.cancel()
            restore()
            if field.value and search_args(field.value)[0] == "text":
                timer = app.call_later(0.18, preview, field.value)
        return app._CONTINUE

    try:
        answer = app.modal(handle, draw)
    finally:
        if timer:
            timer.cancel()
    if doc.closed or generation != doc.generation or doc.widget is not view:
        return
    restore()
    if answer is not None:
        _submit(app, doc, answer, backwards)


def repeat(app, doc, backwards=False):
    if not doc.state.query:
        return find(app, doc, backwards)
    _leave_picture(app, doc)
    _submit(app, doc, doc.state.query, backwards, again=True)


def goto(app, doc):
    target = app.input_box("Go to", "Line, 50%, 0x1F00 or @8000")
    if target:
        Navigation().source(app, doc).goto(target)


def bookmark(app, doc):
    _leave_picture(app, doc)
    if doc.widget is not doc.view:
        app.toast("Switch to source to mark a byte position", "warning")
        return
    marks = doc.state.bookmarks
    offset = doc.view.visible_range()[0]
    if offset in marks:
        marks.remove(offset)
        app.toast("Bookmark removed")
    else:
        marks.append(offset)
        marks.sort()
        app.toast(f"Bookmarked byte {offset}")


def bookmarks(app, doc):
    marks = doc.state.bookmarks
    if not marks:
        app.toast("No bookmarks in this file")
        return
    index = app.popup_list(2, 1, None, [f"@{n}   0x{n:X}" for n in marks])
    if index is not None:
        Navigation().source(app, doc).goto_offset(marks[index])


def outline(app, doc):
    rendered = doc.preview is not None and doc.widget is doc.preview
    if rendered:
        labels = [
            "  " * (level - 1) + safe(title[:120]) for level, title, _ in doc.preview.headings[:500]
        ]
    else:
        entries = symbols(doc)
        labels = [f"{i:5}  {name}" for i, name in entries]
    if not labels:
        app.toast("No outline available")
        return
    index = app.popup_list(2, 1, None, labels)
    if index is not None:
        if rendered:
            doc.preview.scroll_to_heading(index)
        else:
            doc.view.goto_line(entries[index][0])


def info(app, doc):
    source = getattr(doc, "buffer", None) or doc.source
    rows = [safe(doc.path), f"Size  {source.size:,} bytes", f"Encoding  {doc.view.encoding}"]
    if getattr(doc, "dirty", False):
        rows.append("Modified in memory")
    if doc.state.mode == "editor":
        rows.append(f"Byte  {doc.buffer.cursor}")
    elif doc.state.mode == "image" and doc.picture is not None:
        width, height = doc.picture.pixels
        rows.append(f"Picture  {doc.image.format}, {width:,} x {height:,} pixels")
    elif doc.widget is doc.view:
        rows.append(f"Byte  {doc.view.visible_range()[0]}")
    else:
        rows.append(f"Preview row  {doc.preview.top + 1}")
    if not doc.virtual:
        try:
            modified = datetime.fromtimestamp(os.stat(doc.path).st_mtime)
            rows.append(f"Modified  {modified:%Y-%m-%d %H:%M:%S}")
        except (OSError, ValueError, OverflowError):
            rows.append("Modified  unavailable")
    app.message_box("info", "File info", rows)
