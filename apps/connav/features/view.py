"""How a panel shows its folder: view mode, order, hidden files."""
from console_ui.dialogs import form_dialog
from console_ui.menus import popup_menu

from .. import text
from ..ui import masks
from ..ui.pane import SORTS, VIEWS

__all__ = ["register", "ask_mask"]


def register(app):
    add = app.add_command
    for i, view in enumerate(VIEWS):
        add("view." + view, lambda app, pane, view=view: pane.set_view(view),
            keys=("CTRL_%d" % (i + 1),), menu="side/%d" % (10 + i),
            checked=lambda app, pane, view=view: pane.list.view == view)
    for i, key in enumerate(SORTS):
        add("sort." + key, lambda app, pane, key=key: pane.sort(key),
            keys=("CTRL_F%d" % (i + 3),), menu="side/%d" % (20 + i),
            checked=lambda app, pane, key=key: pane.list.sort_key == key)
    add("sort.reverse", lambda app, pane: pane.reverse(), keys=("CTRL_F10",), menu="side/30",
        checked=lambda app, pane: pane.list.sort_desc)
    add("sort.dirs_first", lambda app, pane: pane.toggle_dirs_first(), keys=("CTRL_F11",),
        menu="side/31", checked=lambda app, pane: bool(pane.list.dirs_first))
    add("sort.menu", sort_menu, keys=("CTRL_F12",), menu="commands/51")
    add("view.hidden", lambda app, pane: pane.toggle_hidden(), keys=("CTRL_H",), menu="side/40",
        checked=lambda app, pane: pane.tab.hidden)


def sort_menu(app, pane):
    """Ctrl+F12: the orders as a menu over the panel."""
    items = []
    for key in SORTS + ("reverse", "dirs_first"):
        cmd = app.commands["sort." + key]
        if key == "reverse":
            items.append({"sep": True})
        items.append({"label": text.t("act." + cmd.id), "hint": app.key_hint(cmd.id),
                      "checked": cmd.checked(app, pane),
                      "action": lambda app, cmd=cmd: cmd.run(app, pane)})
    popup_menu(app, pane.list.x + 2, pane.list.y + 1, items)


def ask_mask(app, title, value, history=(), empty=False):
    """Ask for a Far mask ("*.py,*.c|test*"); the mask, or None when the
    dialog was left. A text that is no mask is refused in the dialog.
    ``empty``: no text is an answer too ("")."""
    # the field shows direction marks as escapes; a mask that was left as it
    # was, or taken from the history, is the one meant
    meant = {text.shown(m): m for m in reversed([value] + list(history))}

    def mask_of(result):
        typed = result["mask"]
        return meant.get(typed, typed).strip()

    def wrong(result):
        mask = mask_of(result)
        if not mask:
            return None if empty else text.error("invalid-mask")
        return masks.wrong(app.core, mask)

    got = form_dialog(app, title, [{"id": "mask", "kind": "combo", "label": text.t("mask.label"),
                                    "value": text.shown(value),
                                    "history": [text.shown(m) for m in history]}],
                      validate=wrong)
    return None if got is None else mask_of(got)
