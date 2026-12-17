"""
system.py: the app and the world around it.

Terminal: hand the terminal to an editor (``App.run_external``) or a shell
(``with App.suspend():``) and take it back; what came back is logged and
the edited scratch file is shown again. F5 and F6 do the same from the
keyboard. F4 opens a shell over the page without suspending the app.

Keys and mouse: a capture on the demo's key chain (``nav.push_capture``)
and ``App.mouse_capture`` see every event first, show it by name, and let
it go on. nav does not own ``mouse_capture``, so ``enter`` saves it and
``leave`` puts it back.

Clipboard and macros: ``App.copy`` and a macro recorded with F7 and played
with F8 (``App.macro_record_key`` / ``macro_play_key``, both put back in
``leave``) or the Play button (``App.play_macro``).

@key strings: the keys of ``demo/i18n/system`` in English and Hungarian side by side, read from the
tables themselves, and what ``i18n.resolve("@key")`` gives in the current
language.

What happened: a ``LogPanel``. Every action above appends a line to it,
and while the page is up its ``PanelHandler`` (``LogPanel.handler(app)``)
hangs on the library's ``console_ui`` logger, so what the library logs (a
missing i18n key, a config file it ignores) arrives there too, through
``app.post`` from any thread. ``leave`` takes the handler off again.
"""
import json
import os
import time
from pathlib import Path

from console_ui import i18n
from console_ui.forms import LogPanel
from console_ui.widgets import Button, Label, Table, TextInput
from console_ui.widgets_ext import TextView
from console_ui.widgets_layout import Flex, Grid, Rule

from demo import nav
from demo.kit.page import DemoPage
from demo.kit.widgets import Backdrop, Line, Para
from demo.registry import PageInfo

__all__ = ["SystemPage", "editor_argv", "shell_argv", "read_lines", "load_tables",
           "STRINGS_DIR", "SAMPLE_KEYS", "RECORD_KEY", "PLAY_KEY", "PAGE"]

#: The string tables shown on the page.
STRINGS_DIR = Path(__file__).resolve().parent.parent / "i18n" / "system"
#: Keys shown in the strings table.
SAMPLE_KEYS = ("demo.system.i18n.panel", "demo.system.i18n.intro", "demo.system.i18n.button",
               "demo.system.ask.title", "demo.system.ask.text", "demo.system.ask.yes",
               "demo.system.ask.no", "demo.system.title")
#: Macro keys while the page is up.
RECORD_KEY, PLAY_KEY = "F7", "F8"
#: How many keys the tester remembers.
HISTORY = 6
#: The logger whose records the log panel shows while the page is up: the
#: library's root logger (``console_ui.i18n``, ``console_ui.config`` below it).
LIBRARY_LOGGER = "console_ui"
#: Lines the log panel keeps.
LOG_KEEP = 200
#: How a library record reads in the panel. No time stamp: a static build
#: draws the same frame on every run.
LOG_FORMAT = "%(levelname)s %(name)s: %(message)s"


def _t(key, **kw):
    return i18n.t("demo.system." + key, **kw)


# --------------------------------------------------------------------------- #
# Commands to hand the terminal to.
# --------------------------------------------------------------------------- #
def editor_argv(path, env=None, platform=None):
    """The command that edits ``path``: ``$VISUAL``, else ``$EDITOR``, else
    notepad (Windows) or vi. The variable may carry arguments."""
    env = os.environ if env is None else env
    windows = (os.name if platform is None else platform) == "nt"
    for name in ("VISUAL", "EDITOR"):
        value = (env.get(name) or "").strip()
        if not value:
            continue
        import shlex                             # on use: the page list imports this module
        try:
            # Windows: backslashes are path separators, not escapes.
            words = shlex.split(value, posix=not windows)
        except ValueError:                       # an unclosed quote
            words = [value]
        if windows:
            words = [w[1:-1] if len(w) > 1 and w[0] == w[-1] == '"' else w for w in words]
        if words:
            return words + [str(path)]
    return ["notepad" if windows else "vi", str(path)]


def shell_argv(env=None, platform=None):
    """An interactive shell: ``%COMSPEC%`` on Windows, ``$SHELL`` elsewhere."""
    env = os.environ if env is None else env
    if (os.name if platform is None else platform) == "nt":
        return [env.get("COMSPEC") or "cmd.exe"]
    return [env.get("SHELL") or "/bin/sh"]


def read_lines(path):
    """The file as lines. Bytes that are not UTF-8 are shown as U+FFFD."""
    with open(path, "rb") as f:
        return f.read().decode("utf-8", "replace").splitlines() or [""]


def load_tables(directory=STRINGS_DIR):
    """``{code: {key: text}}`` of every table in ``directory``, ``_meta`` left out."""
    out = {}
    for path in sorted(Path(directory).glob("*.json")):
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        out[path.stem] = {k: v for k, v in data.items() if not k.startswith("_")}
    return out


def _clean(events):
    """A recorded macro without the clicks and keys that started and
    stopped it: a leading release, a trailing press / release / Enter, and
    the macro keys themselves."""
    events = [e for e in events if e not in (RECORD_KEY, PLAY_KEY)]
    while events and isinstance(events[0], tuple) and events[0][0] == "MOUSE_UP":
        events.pop(0)
    while events and ((isinstance(events[-1], tuple) and events[-1][0] in ("MOUSE_DOWN",
                                                                          "MOUSE_UP"))
                      or events[-1] in ("ENTER", " ")):
        events.pop()
    return events


def _name(ev):
    return ev[0] if isinstance(ev, tuple) else str(ev)


class StringTable(Table):
    """The strings table: the two language columns share the width."""

    KEY_W = 13

    def draw(self, scr, t, app, focused):
        if len(self.cols) == 3:
            room = max(8, (self.w - self.KEY_W - 5) // 2)
            self.cols[1]["w"] = self.cols[2]["w"] = room
        super().draw(scr, t, app, focused)


class SystemPage(DemoPage):
    """Suspend, keys and mouse, clipboard and macros, @key strings."""

    title = "@demo.system.title"
    help = "@demo.system.help"
    min_size = (76, 20)
    tick_interval = 0.1

    root = log = view = handler = None
    key = before = mouse = seen = text = macro = events = record = strings = now = None

    # ---- the page -----------------------------------------------------------
    def content(self, app):
        st = self.state
        st.setdefault("keys", [])
        st.setdefault("counts", [0, 0])

        edit = Button(0, 0, _t("edit"), "primary", self.edit)
        edit.tooltip = "app.run_external(editor_argv(path))"
        shell = Button(0, 0, "F6 " + _t("shell"), on_activate=self.shell)
        shell.tooltip = "with app.suspend(): subprocess.call(shell_argv())"
        window = Button(0, 0, "F4 " + _t("shell.window"), on_activate=self.window_shell,
                        disabled=not app.live)
        window.tooltip = "app.shell_window(shell_argv())"
        reload_ = Button(0, 0, _t("reload"), on_activate=lambda a: self.reload(a))
        self.view = TextView(0, 0, 30, 4, lines=st.get("lines") or _t("scratch").split("\n"),
                             wrap=False)
        self.view.frame = "none"
        name = os.path.basename(st["path"]) if st.get("path") else "scratch.txt"
        terminal = Flex(orientation="v", frame="box", pad=(0, 1), title=_t("box.terminal"),
                        children=[Flex(orientation="h", gap=1, children=[edit, reload_]),
                                  Flex(orientation="h", gap=1, children=[shell, window]),
                                  Rule(0, 0, 10, title=name), self.view],
                        sizes=[1, 1, 1, "1fr"])

        self.key = Line(role="accent")
        self.before = Line(role="text")
        self.mouse = Line(role="text")
        self.seen = Line(role="textMuted")
        lab = lambda k: Label(0, 0, _t(k), role="label")  # noqa: E731
        keys = Grid(frame="box", title=_t("box.keys"), pad=(0, 1), gap=(0, 1),
                    columns=["auto", "1fr"], rows=[1, 1, 1, 1, "1fr"],
                    children=[lab("key"), self.key, lab("keys"), self.before,
                              lab("mouse"), self.mouse, lab("count"), self.seen,
                              Para(_t("keys.hint"))],
                    cells=[None] * 8 + [[4, 0, 1, 2]])
        self._show_events()

        self.text = TextInput(0, 0, 20, value=st.get("text", _t("copy.default")))
        copy = Button(0, 0, _t("copy"), on_activate=self.copy)
        copy.tooltip = "app.copy(text)"
        self.record = Button(0, 0, _t("record"), on_activate=self.toggle_record)
        self.record.tooltip = "app.start_macro() / app.stop_macro()"
        play = Button(0, 0, _t("play"), on_activate=self.play)
        play.tooltip = "app.play_macro(events, interval)"
        self.macro = Line(role="textMuted")
        self.events = Line(role="text")
        clip = Flex(orientation="v", frame="box", pad=(0, 1), title=_t("box.clip"), gap=1,
                    children=[Flex(orientation="h", gap=1, children=[self.text, copy],
                                   sizes=["1fr", "auto"]),
                              Flex(orientation="v", children=[
                                  Flex(orientation="h", gap=1, children=[self.record, play,
                                                                         self.macro],
                                       sizes=["auto", "auto", "1fr"]),
                                  self.events], sizes=[1, 1]),
                              Para(_t("clip.hint"))],
                    sizes=[1, 2, "1fr"])

        tables = load_tables()
        en, hu = tables.get("en", {}), tables.get("hu", {})
        cols = [{"title": _t("col.key"), "w": StringTable.KEY_W},
                {"title": _t("col.en"), "w": 14}, {"title": _t("col.hu"), "w": 14}]
        rows = [["@" + k[len("demo.system."):], en.get(k, ""), hu.get(k, "")]
                for k in SAMPLE_KEYS]
        self.strings = StringTable(0, 0, cols, rows, w=44, h=6, header="border")
        self.strings.sel = st.get("row", 0)
        self.now = Line(role="accent")
        ask = Button(0, 0, i18n.resolve("@demo.system.i18n.button"), on_activate=self.ask)
        ask.tooltip = "app.confirm(t('demo.system.ask.title'), t('demo.system.ask.text'))"
        strings = Flex(orientation="v", frame="box", pad=(0, 1), title=_t("box.strings"),
                       children=[self.strings,
                                 Flex(orientation="h", gap=1, children=[ask, self.now],
                                      sizes=["auto", "1fr"])],
                       sizes=["1fr", 1])

        self.log = LogPanel(0, 0, 40, 6, title=_t("log"), max_lines=LOG_KEEP)
        self.log.lines = st.setdefault("log", [])
        self.root = Grid(fill=True, columns=["1fr", "1fr"], rows=["1fr", "1fr", 6], gap=(0, 1),
                         children=[terminal, keys, clip, strings, self.log],
                         cells=[[0, 0], [0, 1], [1, 0], [1, 1], [2, 0, 1, 2]],
                         variants=[(0, 24, {"rows": ["1fr", "1fr", 7]}),
                                   (0, 34, {"rows": ["1fr", "1fr", 10]})])
        self.root.x, self.root.y, self.root.w, self.root.h = app.page_rect()
        self.root.layout()
        self._show_macro(app)
        self._show_string()
        return [Backdrop(), self.root]

    # ---- terminal -------------------------------------------------------------
    def scratch(self):
        """The scratch file's path, made on first use."""
        path = self.state.get("path")
        if not path or not os.path.exists(path):
            import tempfile                      # on use (about 17 ms to import)
            fd, path = tempfile.mkstemp(prefix="conui-", suffix=".txt")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write("\n".join(self.view.lines) + "\n")
            self.state["path"] = path
        return path

    def reload(self, app, report=True):
        """Read the scratch file again; True when it changed, None on error."""
        path = self.scratch()
        try:
            lines = read_lines(path)
        except OSError as e:
            self.log.append("error", _t("cannot_read", path=path, error=e.strerror or e))
            return None
        changed = lines != self.view.lines
        self.view.set_lines(lines)
        self.state["lines"] = lines
        if report:
            self.log.append("info", _t("read", n=len(lines),
                                       state=_t("changed" if changed else "unchanged")))
        return changed

    def _result(self, what, argv, code, state=None):
        if state is None:
            text = _t("result", what=_t("what." + what), cmd=argv[0], code=code)
        else:
            text = _t("result.file", what=_t("what." + what), cmd=argv[0], code=code,
                      state=_t(state))
        self.log.append("ok" if code == 0 else "warn", text)

    def _failed(self, what, argv, e):
        self.log.append("error", _t("failed", what=_t("what." + what), cmd=argv[0],
                                    error=e.strerror or e))

    def edit(self, app):
        """Open the scratch file in the editor and show what came back."""
        path = self.scratch()
        argv = editor_argv(path)
        try:
            code = app.run_external(argv)          # suspend + subprocess.call
        except OSError as e:
            self._failed("editor", argv, e)
            return None
        changed = self.reload(app, report=False)
        if changed is not None:
            self._result("editor", argv, code, "changed" if changed else "unchanged")
        return code

    def shell(self, app):
        """Start a shell; the app comes back when it exits."""
        argv = shell_argv()
        import subprocess                        # on use
        try:
            with app.suspend():                    # the terminal is ours to print on
                print(_t("suspended"))
                code = subprocess.call(argv)
        except OSError as e:
            self._failed("shell", argv, e)
            return None
        self._result("shell", argv, code)
        return code

    def window_shell(self, app):
        """A child terminal over the page. Tours and snapshots never launch it."""
        if not app.live:
            return None
        argv = shell_argv()
        try:
            code = app.shell_window(argv, title=_t("shell.title"))
        except OSError as exc:
            self._failed("shell", argv, exc)
            return None
        if code is None:
            self.log.append("info", _t("shell.closed"))
        else:
            self._result("shell", argv, code)
        return code

    # ---- keys and mouse -------------------------------------------------------
    def _key(self, app, key):
        st = self.state
        keys = st["keys"]
        keys.append(str(key))
        del keys[:-HISTORY]
        st["counts"][0] += 1
        self._show_events()
        if key == "F4":
            self.window_shell(app)
            return None
        if key == "F5":
            self.edit(app)
            return None
        if key == "F6":
            self.shell(app)
            return None
        return key

    def _mouse(self, app, ev):
        st = self.state
        st["counts"][1] += 1
        st["mouse"] = (ev[0], ev[1], ev[2], ev[3] if len(ev) > 3 else None)
        self._show_events()
        prev = st.get("prev_mouse")
        return prev(app, ev) if prev is not None else ev

    def _show_events(self):
        st = self.state
        keys = st.get("keys", [])
        if self.key is None:
            return
        self.key.set_text(keys[-1] if keys else _t("nothing"))
        self.before.set_text("  ".join(reversed(keys[:-1])))
        m = st.get("mouse")
        if m is None:
            self.mouse.set_text("")
        elif m[3] is None:
            self.mouse.set_text(_t("mouse.short", kind=m[0], x=m[1], y=m[2]))
        else:
            self.mouse.set_text(_t("mouse.fmt", kind=m[0], x=m[1], y=m[2], btn=m[3]))
        k, n = st.get("counts", [0, 0])
        self.seen.set_text(_t("count.fmt", keys=k, mouse=n))

    # ---- clipboard and macros ---------------------------------------------------
    def copy(self, app):
        text = self.text.value
        app.copy(text)
        self.log.append("ok", _t("copied", n=len(text)))
        return text

    def toggle_record(self, app):
        if app.recording_macro:
            events = _clean(app.stop_macro())
            app.macro = events
            self.log.append("info", _t("macro.recorded", n=len(events)))
        else:
            app.start_macro()
        self._show_macro(app)

    def play(self, app):
        events = _clean(list(getattr(app, "macro", None) or []))
        now = time.monotonic()
        if not events or now < self.state.get("busy_until", 0.0):
            return 0
        interval = 0.0 if app.static else 0.03
        self.state["busy_until"] = now + len(events) * interval + 0.3
        app.play_macro(events, interval)
        self.log.append("info", _t("macro.played", n=len(events)))
        return len(events)

    def _show_macro(self, app):
        if self.macro is None:
            return
        rec = app.recording_macro
        n = len(getattr(app, "macro", None) or [])
        if rec:
            self.macro.set_text(_t("macro.rec"))
            self.macro.role = "warning"
        else:
            self.macro.set_text(_t("macro.ready", n=n) if n else _t("macro.idle"))
            self.macro.role = "textMuted"
        names = [_name(e) for e in (getattr(app, "macro", None) or [])]
        self.events.set_text(_t("macro.events", names="  ".join(names)) if names else "")

    # ---- strings ----------------------------------------------------------------
    def _show_string(self):
        if self.strings is None or not SAMPLE_KEYS:
            return
        sel = max(0, min(self.strings.sel, len(SAMPLE_KEYS) - 1))
        key = SAMPLE_KEYS[sel]
        names = dict(i18n.available())
        self.now.set_text(_t("lang", name=names.get(i18n.lang, i18n.lang),
                             value=i18n.resolve("@" + key)))

    def ask(self, app):
        ok = app.confirm(i18n.t("demo.system.ask.title"), i18n.t("demo.system.ask.text"))
        answer = i18n.t("demo.system.ask.yes" if ok else "demo.system.ask.no")
        app.toast(answer)
        self.log.append("ok" if ok else "info", _t("asked", answer=answer))
        return ok

    # ---- life cycle -------------------------------------------------------------
    def enter(self, app):
        st = self.state
        st["saved_keys"] = (app.macro_record_key, app.macro_play_key)
        app.macro_record_key, app.macro_play_key = RECORD_KEY, PLAY_KEY
        st["prev_mouse"] = app.mouse_capture
        self._mouse_fn = self._mouse
        app.mouse_capture = self._mouse_fn
        self._key_fn = nav.push_capture(app, self._key, self)
        if not self.log.lines:
            self.log.append("info", _t("ready"))
        self._unhook()
        self.handler = self.log.handler(app, fmt=LOG_FORMAT)
        import logging                           # on use (about 30 ms to import)
        logging.getLogger(LIBRARY_LOGGER).addHandler(self.handler)

    def _unhook(self):
        """Take this page's handler off the library logger."""
        handler = getattr(self, "handler", None)
        if handler is not None:
            import logging
            logging.getLogger(LIBRARY_LOGGER).removeHandler(handler)
            self.handler = None

    def leave(self, app):
        st = self.state
        self._unhook()
        nav.pop_capture(app, getattr(self, "_key_fn", None))
        if app.mouse_capture is getattr(self, "_mouse_fn", None):
            app.mouse_capture = st.get("prev_mouse")
        st.pop("prev_mouse", None)
        if app.recording_macro:
            app.stop_macro()
        app.macro_record_key, app.macro_play_key = st.pop("saved_keys", (None, None))
        path = st.pop("path", None)
        if path:
            try:
                os.remove(path)
            except OSError:
                pass
        return True

    def tick(self, app, now):
        if self.log is not None:
            # LogPanel drops its oldest lines by making a new list
            self.state["log"] = self.log.lines
        if self.text is not None:
            self.state["text"] = self.text.value
        if self.strings is not None and self.strings.sel != self.state.get("row"):
            self.state["row"] = self.strings.sel
            self._show_string()
        self._show_macro(app)
        return False            # what changed above is a widget write


PAGE = PageInfo("system", order=120, title="@demo.system.title", blurb="@demo.system.blurb",
                factory=SystemPage,
                tags=("suspend", "editor", "shell", "clipboard", "macro", "keys", "mouse",
                      "i18n", "strings", "logpanel", "logging"))
