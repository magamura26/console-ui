"""The folder history (Alt+F12): the folders the panels showed, the newest
first. State file ``history``: ``{"version": 1, "folders": [location, ...]}``;
other entries of the file are left as they are.

Nothing here looks a folder up: the list is texts, and one is opened when
the user picks it."""
from .. import text
from ..core import places, state
from ..ui.pick import pick

__all__ = ["FolderHistory", "register"]

STATE = "history"
#: Folders the file holds.
KEPT = 200


def _read(name):
    data = state.load(name)
    data = data if isinstance(data, dict) else {}
    folders = data.get("folders")
    data["folders"] = [f for f in folders if isinstance(f, str) and f] \
        if isinstance(folders, list) else []
    return data


class FolderHistory:
    """A list of folders in the state file ``name``: the ones the panels
    showed, or the ones something was copied to."""

    def __init__(self, name=STATE):
        self.name = name
        self.folders = _read(name)["folders"][:KEPT]
        self._removed = set()

    def entered(self, _app, pane):
        """A pane shows another folder: it is the newest now."""
        self.add(pane.location)

    def add(self, at):
        """Put the location ``at`` in front."""
        if at in self.folders:
            self.folders.remove(at)
        self.folders.insert(0, at)
        del self.folders[KEPT:]
        self._removed.discard(at)

    def remove(self, at):
        """Take the location ``at`` out."""
        if at in self.folders:
            self.folders.remove(at)
        self._removed.add(at)

    def save(self, app):
        """Write the file. Folders that another ConNAV put there since are
        kept, after the ones of this run."""
        was = _read(self.name)
        more = [f for f in was["folders"] if f not in self._removed]
        app.save(self.name, dict(was, version=1, folders=list(
            dict.fromkeys(self.folders + more))[:KEPT]), was)

    def show(self, app, pane):
        """The dialog. It shows the list as it was when it opened: a panel
        can enter a folder meanwhile (its own went away), and that moves the
        rows. So what is picked is the location of the row, not its number."""
        at = 0
        while True:
            rows = list(self.folders)
            got = pick(app, text.t("history.title"), rows, at, ("DELETE",),
                       text.t("history.hint"))
            if got is None:
                return
            key, at = got
            if key == "DELETE":
                if at is not None:
                    self.remove(rows[at])
                at = at or 0
                continue
            pane.go(rows[at], trust=places.PICKED)
            return


def register(app):
    history = FolderHistory()
    app.entered_hooks.append(history.entered)
    app.save_hooks.append(history.save)
    app.add_command("history.folders", history.show, keys=("ALT_F12",), menu="commands/40")
