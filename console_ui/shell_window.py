"""A movable shell over the current App, using the same Desk as ConMux."""
import os
import time

from .widgets_window import Desk, Window
from .widgets_localterm import LocalTerminal


class _ShellDesk(Desk):
    def wallpaper(self, scr, t):
        # Leave the calling page visible around the window.
        pass

    def draw_over(self, app, scr):
        self.w, self.h = scr.cols, scr.rows
        scr.cursor = None
        self.draw(scr, app.palette, app, True)

    def mouse(self, app, event):
        kind, x, y = event[:3]
        app.mouse_at = (x, y)
        if kind == "MOUSE_DOWN":
            btn = event[3] if len(event) > 3 else 0
            now = time.monotonic()
            self.on_click(app, x, y, btn)
            if app._is_double_click(self.last_click, now, x, y, btn, None, app.DOUBLE_CLICK_SECS):
                # Desk consumes this on the title. TerminalView consumes
                # it as word selection while the second button is down.
                self.on_key("ENTER", app)
                self.last_click = None
            else:
                self.last_click = (now, x, y, btn, None)
        elif kind == "MOUSE_DRAG":
            self.last_click = None
            self.on_drag(app, x, y)
        elif kind == "MOUSE_UP":
            self.on_release(app, x, y)
        elif kind in ("MOUSE_WHEEL_UP", "MOUSE_WHEEL_DOWN") and self.window_at(x, y):
            self.on_wheel(-1 if kind == "MOUSE_WHEEL_UP" else 1, app)


def shell_window(app, argv=None, *, title="Shell", cwd=None):
    """Run one shell for the lifetime of a modal. Raw input stays with
    the terminal, including Ctrl+C, Esc, Tab and application mouse mode."""
    factory = LocalTerminal
    if os.name == "nt":
        from ._conpty import WindowsShell
        factory = WindowsShell
    w, h = max(20, round(app.cols * 0.8)), max(6, round(app.rows * 0.8))
    term = factory(app, argv, w=w - 2, h=h - 2, cwd=cwd)
    capture, recording = app.capture_modals, app._macro_rec
    try:
        win = Window("shell", title, term.view, spot=(0.5, 0.5, w, h),
                     min_size=(20, 6), raw=True, frame="box")
        desk = _ShellDesk([win], taskbar=False)
        desk.last_click = None
        # A shell can receive passwords. Keep those events out of macro
        # recording, host shortcuts and application-level input observers.
        app.capture_modals, app._macro_rec = False, None

        def handle(event):
            if event in ("F12", "EOF"):
                return None
            if event == "F11":
                desk.toggle_max(win)
            elif isinstance(event, tuple):
                if event[0] == "PASTE":
                    desk.on_paste(event[1], app)
                elif event[0].startswith("MOUSE_"):
                    desk.mouse(app, event)
            elif event not in ("FOCUS_IN", "FOCUS_OUT"):
                term.view.on_key(event, app)
            return app._CONTINUE if win.open else None

        app.modal(handle, lambda scr: desk.draw_over(app, scr), finished=lambda: not term.running)
        if term.error:
            raise OSError(term.error)
        return term.status
    finally:
        app.capture_modals, app._macro_rec = capture, recording
        term.close()
        app.invalidate()
