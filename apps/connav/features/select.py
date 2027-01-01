"""Selecting files: one by one, by mask, all, the others, the last ones.

A mask that has much to do does it on a worker (``masks.matching``). The names
are those that were read when the user said Enter."""
from console_ui.widgets_files import PENDING

from .. import text
from ..ui import masks
from .view import ask_mask

__all__ = ["register"]

#: Masks remembered for the dialog, while ConNAV runs.
_KEPT = 20


def register(app):
    last = ["*"]                        # the masks of before, the newest first

    def asked(on):
        """``app.ask_select``: the mask for a selection, or None."""
        mask = ask_mask(app, text.t("select.title" if on else "unselect.title"), last[0],
                        last)
        if mask is None:
            return None
        if mask in last:
            last.remove(mask)
        last.insert(0, mask)
        del last[_KEPT:]
        return mask

    app.ask_select = asked

    def by_mask(app, pane, on):
        mask = asked(on)
        if mask is not None:
            select(app, pane, mask, on)

    def whole(action):
        def run(app, pane):
            pane.keep_marks()
            pane.list.perform(action, app=app)
        return run

    add = app.add_command
    add("select.toggle", lambda app, pane: pane.list.perform("toggle_select", app=app),
        keys=("INSERT",), menu="files/20")
    # the plain characters count while the command line is empty
    add("select.mask", lambda app, pane: by_mask(app, pane, True), keys=("KP_PLUS", "+"),
        menu="files/21")
    add("select.unmask", lambda app, pane: by_mask(app, pane, False), keys=("KP_MINUS", "-"),
        menu="files/22")
    add("select.invert", whole("invert_selection"), keys=("KP_STAR", "*"), menu="files/23")
    add("select.all", whole("select_all"), keys=("SHIFT_KP_PLUS",), menu="files/24")
    add("select.none", whole("clear_selection"), keys=("SHIFT_KP_MINUS",), menu="files/25")
    add("select.restore", restore, keys=("CTRL_M",), menu="files/26")


def names_of(source):
    """The names of the rows but "..": all, or those that were read by now."""
    ask = getattr(source, "names_matching", None)
    if ask is None:                     # a folder that waits for a yes
        return []
    names = ask("*")
    if names is PENDING:
        names = [row[0] for row in source.rows(0, source.count())
                 if row is not None and row is not PENDING and row[0] not in (None, "..")]
    return names


def select(app, pane, mask, on):
    """Mark what ``mask`` matches in ``pane``, or take the marks away."""
    where = pane.location

    def ready(found):
        if pane in app.panes and pane.location == where:
            pane.keep_marks()
            pane.list.mark_names(found, on, app)

    masks.matching(app, names_of(pane.list.source), mask, ready)


def restore(app, pane):
    if pane.restore_marks() is False:
        app.say(text.t("select.nothing"))
