"""Standalone terminal shell around the public ConVU workspace."""

import os
from console_ui.app import App
from console_ui.screen import display_width, Screen
from . import __version__, commands
from .embed import DocumentHost, DocumentWorkspace


class ViewerApp(App):
    LOGO = "CONVU"
    LOGO_PICTURE = True

    def __init__(self, paths=(), diff=False, edit=False):
        super().__init__(title=f"ConVU {__version__} Viewer & Editor", system_menu=False)
        self.groups = {}
        self.chrome = "hotkeys"
        self.show_size = False
        host = DocumentHost(self, notify=self.notify_document)
        self.workspace = self.add(
            DocumentWorkspace(host, features={"viewer", "editor", "open", "tabs", "compare"})
        )
        self.key_capture = self.capture_key
        self.workspace.on_layout = self.update_chrome
        self.ws = self.workspace.ws
        self.errors = self.workspace.errors
        self.groups = commands.register(self, self.workspace)
        self.on_escape = lambda _: (
            self.toggle_zen() if self.workspace.zen else self.workspace.back()
        )
        self.resume_live = None
        self.on_resize = self.resize_workspace
        self.pending_dirs = []
        self.edit_start = edit
        for path in paths:
            if os.path.isdir(path):
                self.pending_dirs.append(path)
            elif (
                edit
                and not os.path.lexists(path)
                and os.path.isdir(os.path.dirname(os.path.abspath(path)))
            ):
                self.workspace.new(path)
            else:
                self.workspace.open_path(path, refresh=False)
        if edit and not paths:
            self.workspace.new()
        if self.pending_dirs:
            self.post(self.open_dirs)
        if self.ws.docs:
            self.ws.active = self.ws.docs[0]
        if diff and len(self.ws.docs) == 2:
            self.pair(self.ws.docs[1], True)
        elif diff and len(self.ws.docs) == 1 and not self.errors:
            self.toast("Select two distinct files to compare", "warning")
        self.resize_workspace(self)
        if edit:
            for d in self.ws.docs:
                self.workspace.panes[d].set_mode("editor")

    def toggle_zen(self):
        w = self.workspace
        w.sync_focus()
        pane = w.active_pane
        if not w.zen and (not pane or w.diff):
            return False
        w.zen = not w.zen
        self.chrome = "none" if w.zen else "hotkeys"
        w.after_draw = self.draw_zen_status if w.zen else None
        if w.zen and pane.live:
            self.resume_live = pane
            pane.stop_live()
        self.resize_workspace(self)
        if not w.zen:
            if pane and pane is self.resume_live and pane.session.state.mode == "editor":
                pane.set_mode("live")
            self.resume_live = None
        return True

    def draw_zen_status(self, widget, scr, *args):
        w = self.workspace
        if not w.zen or not w.active_pane:
            return
        doc = w.ws.active
        mode = doc.state.mode
        message = ""
        if mode == "editor":
            editor = w.active_pane.editor
            pos, size = editor.cursor, editor.size
            line, col = editor.position()
            location = f"Ln {line or '?'}  Col {col or '?'}"
            _, message = editor.status_text()
        elif mode == "markdown":
            pos = size = None
            view = doc.preview
            location = f"Row {view.top + 1}"
            for _, heading, row in reversed(view.headings):
                if row <= view.top:
                    location += "  " + heading
                    break
        elif mode == "image" and doc.picture is not None:
            pos = size = None
            location = doc.picture.status_text()
        else:
            start, pos = doc.view.visible_range()
            size = doc.view.size
            location = (
                f"Ln {doc.view.top_line}"
                if doc.view.top_line and not doc.view.hex
                else f"@{start:,}"
            )
            _, message = doc.view.status_text()
        pct = "" if size is None else f"{100 if not size else pos * 100 // size}%  "
        left = (
            ("* " if doc.dirty else "")
            + pct
            + location
            + "  "
            + mode.upper()
            + "  "
            + doc.view.encoding
        )
        if mode == "image":
            # The long part comes last, and pixels have no encoding.
            left = "IMAGE  " + location
        if message:
            left = message + "  " + left
        width, y = scr.cols, scr.rows - 1
        limit = max(1, width // 2)
        stem, ext = os.path.splitext(doc.name)
        if display_width(ext) < limit:
            name = Screen.fit(stem, limit - display_width(ext)) + ext
        else:
            name = Screen.fit(doc.name, limit)
        right = width - display_width(name)
        scr.fill(0, y, width, 1, " ", "winBg", "text")
        scr.text(0, y, left, "winBg", "text", clip=max(0, right - 1))
        scr.text(right, y, name, "winBg", "text")

    def notify_document(self, event):
        if event.kind == "error":
            self.toast(event.value, "warning")
        elif event.kind == "progress":
            size, total = event.value
            if size < total:
                self.toast(f"Preparing editor {size*100//total}%   Esc cancels")

    def request_quit(self):
        self.workspace.request_close(lambda ok: self.quit() if ok else None)
        return True

    def capture_key(self, app, key):
        w = self.workspace
        w.sync_focus()
        pane = w.active_pane
        if w.closing:
            if key == "ESCAPE":
                w.back()
            return None
        if w.diff or not pane:
            return key
        if pane.session.saving and key != "ESCAPE":
            return None
        if key == "CTRL_TAB" and self.ws.pair and not w.zen:
            a, b = self.ws.pair
            self.ws.active = b if self.ws.active is a else a
            self.update_chrome(w)
            return None
        if pane.session.state.mode == "editor":
            if key == "F8" and pane.live and not pane.live.split.narrow:
                return None
            if key == "F8" and not pane.live:
                pane.editor.cycle_encoding()
                pane.session.view.set_encoding(pane.editor.encoding)
                return None
            if key == "F2":
                w.save()
                return None
            if key == "CTRL_C":
                pane.editor.copy(self)
                return None
            if self.focused() is pane.editor and (
                len(key) == 1
                or key
                in ("TAB", "BACKTAB", "SHIFT_TAB", "CTRL_X", "CTRL_V", "CTRL_Z", "CTRL_Y", "CTRL_A")
            ):
                pane.editor.on_key("BACKTAB" if key == "SHIFT_TAB" else key, self)
                return None
        return key

    @property
    def diff(self):
        return self.workspace.diff

    @property
    def tabs(self):
        return self.workspace.tabs

    def select(self, i):
        self.workspace.select(i)

    def pair(self, other, difference=False):
        self.workspace.pair(other, difference)

    def unpair(self):
        self.workspace.unpair()

    def reload(self, doc):
        self.workspace.reload(doc)

    def layout(self):
        self.workspace.refresh()

    def menus(self):
        if hasattr(self, "workspace"):
            self.workspace.sync_focus()
        return commands.menus(self)

    def about_lines(self):
        return self.about_rows("Viewer", "ConVU", __version__) + ["(c) 2026 by dprezzz of DEF IT"]

    def resize_workspace(self, app):
        w = self.workspace
        w.sync_focus()
        w.x, w.y, w.w, w.h = self.page_rect()
        w.refresh()

    def open_dirs(self):
        for path in self.pending_dirs:
            doc = self.workspace.pick(start=path)
            if doc and self.edit_start:
                self.workspace.set_mode("editor")

    def update_chrome(self, workspace):
        if workspace.zen and not self.ws.active:
            workspace.zen = False
            workspace.after_draw = self.resume_live = None
            self.chrome = "hotkeys"
            self.resize_workspace(self)
            return
        if workspace.zen:
            self.focus_idx = 0
            return
        self.focus_idx = int(bool(workspace.tabs))
        if self.ws.pair and not self.diff and workspace.w >= 36:
            self.focus_idx = int(self.ws.active is self.ws.pair[1])
        self.hotkeys = [("F1", "Help"), ("^O", "Open")]
        if self.diff:
            self.hotkeys += [("n/N", "Hunks"), ("m", "Layout"), ("Esc", "Back")]
        elif self.ws.active:
            if self.ws.active.state.mode == "editor":
                self.hotkeys = [("F2", "Save"), ("F6", "View")]
                if workspace.active_pane.live and workspace.w < 74:
                    self.hotkeys += [("F8", "Preview")]
                self.hotkeys += [("F1", "Help")]
            elif self.ws.active.widget is self.ws.active.preview:
                self.hotkeys += [("[ ]", "Links"), ("Enter", "Follow")]
            elif self.ws.active.state.mode == "image":
                self.hotkeys += [("p", "Mode")]
            elif not self.ws.active.view.hex:
                self.hotkeys += [("F2", "Wrap")]
            if self.ws.active.state.mode != "editor" and not self.ws.active.can_edit:
                self.hotkeys.insert(0, ("", "Read-only"))
            if self.ws.active.state.mode != "editor" and self.ws.active.can_edit:
                self.hotkeys += [("F6", "Edit")]
            self.hotkeys += [("F4", "Hex"), ("F7", "Find")]
        self.hotkeys += [("F9", "Menu"), ("F10", "Quit")]

    def shutdown(self):
        if not self.workspace.dispose():
            self.request_quit()
