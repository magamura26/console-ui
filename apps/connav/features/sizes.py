"""The size of a folder: F3 on it, and the command for all that is marked. And
how sizes are written: the setting ``size_display_mode``.

A quiet job counts what is in the folder; the number stands in the size column
and in the status row of the panel until another folder is shown there or a
quick view covers it. A link below the folder is not gone through, and what
could not be read is said. The order by size goes by these numbers: the pane
gives them to the engine, which sorts. A count that still runs or that left
something out does not count there."""
import threading

from .. import text
from ..core import places, state
from ..ui import sizes
from . import fileops

__all__ = ["SETTING", "SizeMode", "Sizes", "register"]

#: The name in the ``connav`` block of the config file.
SETTING = "size_display_mode"


def register(app):
    app.sizes = Sizes(app)
    app.add_command("folder.size", app.sizes.of_marked, menu="files/72")
    app.size_mode = SizeMode(app)
    app.save_hooks.append(app.size_mode.finish)
    app.add_command("view.size_mode", app.size_mode.step, keys=("SHIFT_F8",),
                    menu="options/40", scope="panels")


class SizeMode:
    """The setting. Shift+F8 and a right click on the title "Size" step
    through ``sizes.MODES``; each step is written on a worker thread."""

    def __init__(self, app):
        self.app = app
        self._lock = threading.Lock()
        kept = state.settings().get(SETTING)
        self.use(kept if kept in sizes.MODES else sizes.MODES[0])
        self._kept = sizes.mode

    def use(self, mode):
        """Write sizes in ``mode`` from now on, everywhere."""
        sizes.mode = mode
        for pane in self.app.panes:
            pane.list.size_mode = mode
        self.app.invalidate()

    def step(self, app, _pane):
        self.use(sizes.MODES[(sizes.MODES.index(sizes.mode) + 1) % len(sizes.MODES)])
        app.say(text.t("size.mode." + sizes.mode), seconds=2)
        app.work(self._store, done=self._stored)

    def _store(self):
        """Write the mode there is now, not the one of the key: of two of these
        that run at a time the last one may be the one of the first key."""
        with self._lock:
            mode = sizes.mode
            return mode, state.change_settings({SETTING: mode})

    def _stored(self, result):
        mode, why = result
        if why is None:
            self.written(mode)
        else:
            self.app.say(text.t("state.not_saved", why=why), "danger", 6)

    def written(self, mode):
        """``mode`` is in the file now."""
        self._kept = mode

    def finish(self, app):
        """The end of the run: what is not in the file yet."""
        if self._kept != sizes.mode:
            mode, why = self._store()
            if why is None:
                self._kept = mode
            else:
                app.save_errors.append(why)


class Sizes:
    def __init__(self, app):
        self.app = app

    def of_marked(self, app, pane):
        """Every folder among the marked entries."""
        names = fileops.taken(app, pane)
        if names is None:
            return
        folders = [n for n in names if fileops.flags_of(pane, n) & places.DIR
                   and not fileops.flags_of(pane, n) & places.LINK]
        sources = fileops.joined(app, pane.location, folders)
        if not folders:
            app.say(text.t("size.no_folder"))
        for name, at in zip(folders, sources or ()):
            self.count(pane, name, at)

    def count(self, pane, name, at):
        """Count what is in the folder ``at``, the row ``name`` of ``pane``."""
        app, here = self.app, pane.location
        if app.temp.held_of(pane, [name]):
            app.temp.confirm(pane, [name])
            return
        if pane.size_text(name) == text.t("size.counting"):
            return

        waits = pane.sizes

        def done(job):
            if pane.location != here or pane not in app.panes or pane.sizes is not waits:
                return
            found = app.board.jobs.results(job.id) or []
            if found:
                pane.set_size(name, found[0][3], job.errors + job.skipped)
                return
            pane.drop_size(name)
            log = app.board.jobs.whole_log(job.id)
            code = job.error or next((line for line in log if line.kind != "note"), None)
            if code is not None:
                app.say_error(code.code, code.path, code.reason)
                pane.refused(code.code, False)

        if app.board.submit("size", [at], away=pane.away, what=name, quiet=True, errors="skip",
                            done=done) is not None:
            pane.set_size(name, None)
