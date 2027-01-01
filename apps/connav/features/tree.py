"""The folder tree (Ctrl+T) and the search for a folder (Alt+F10)."""
from console_ui.dialogs import form_dialog

from .. import text
from ..ui import masks
from ..ui.pick import pick
from ..ui.tree import FolderSearch, TreePanel
from .fileops import closed

__all__ = ["register"]


def register(app):
    app.add_command("pane.tree", toggle, keys=("CTRL_T",), menu="commands/52", scope="panels",
                    when=lambda app, pane: app.host.can_cover,
                    checked=lambda app, pane: isinstance(app.host.covering, TreePanel))
    app.add_command("folder.find", find, keys=("ALT_F10",), menu="commands/16")


def toggle(app, _pane):
    """Show the tree in the place of the passive panel, with the keys, or
    take it away again."""
    host = app.host
    if isinstance(host.covering, TreePanel):
        host.drop_cover()
        return
    if host.pane is None:
        return False
    tree = TreePanel(app, host)
    host.cover(tree)
    host.switch_panel(app)
    tree.start()


def find(app, pane):
    """Alt+F10: ask for a name, and list the folders that have it while the
    search goes on. Enter goes to one."""
    core = app.core
    if closed(app, pane):
        return
    here, root, away = pane.location, core.loc_root(pane.location), pane.away

    def mask_of(got):
        """A mask as it is, a part of a name as one that finds it."""
        said = got["name"].strip()
        return said if any(c in said for c in "*?[,|/") else "*%s*" % said

    def wrong(got):
        if not got["name"].strip():
            return text.error("invalid-mask")
        return masks.wrong(core, mask_of(got))

    fields = [{"id": "name", "kind": "text", "label": text.t("find.name"), "value": ""}]
    if root != here:
        fields.append({"id": "top", "kind": "radio", "label": text.t("find.in"), "value": "here",
                       "choices": [("here", text.t("find.here")),
                                   ("root", text.shown(root))]})
    got = form_dialog(app, text.t("find.title"), fields, validate=wrong)
    if got is None:
        return
    whole = got.get("top") == "root"
    search = FolderSearch(app.engine, core, root if whole else here, mask_of(got),
                          pane.tab.hidden, () if whole else away)

    def rows():
        found = search.rows()
        if not search.over:
            found.append(text.t("find.looking", count=search.looked))
        return found

    app.work(search.run, done=lambda _r: app.invalidate())
    tick = app.call_every(0.25, app.invalidate)
    at = 0
    try:
        while True:
            picked = pick(app, text.t("find.title"), rows, at, (), text.t("find.hint"))
            if picked is None:
                return
            at = picked[1] or 0
            if at < len(search.found):      # else the line that says it still looks
                pane.go(search.found[at])
                return
    finally:
        tick.cancel()
        search.stop()
