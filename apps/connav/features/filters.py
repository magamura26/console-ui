"""The filter of a panel (Ctrl+I), and the colour groups of the file names.

A filter is a mask and what a file must be besides: size, date, attributes
(``ui.facts``). The engine applies it while it reads the folder; folders are
always shown. It belongs to a tab, stands in the title of the panel and is kept
with the tab.

The colour groups say in what colour a name is drawn. The user makes a list of
masks, each with a colour; the first that fits counts, and what none of them
fits has the colour of its kind (folder, program, archive, hidden). State file
``colours``: ``{"version": 1, "groups": [[mask, colour], ...]}``.
"""
import functools

from console_ui.dialogs import form_dialog
from console_ui.widgets_files import GROUPS, file_group

from .. import text
from ..core import places, state
from ..ui import facts, masks
from ..ui.pick import pick

__all__ = ["ColourGroups", "ask_filter", "register"]

STATE = "colours"
#: Groups of the user that are kept.
KEPT = 50
#: The colours a group can have: roles of the theme.
COLOURS = ("accent", "success", "warning", "danger", "info", "secondary", "title", "textMuted",
           "text")
#: Names whose group is remembered: a panel asks for every row of every frame.
REMEMBERED = 4096


def register(app):
    app.add_command("view.filter", ask_filter, keys=("CTRL_I",), menu="side/41",
                    checked=lambda app, pane: pane.tab.mask is not None
                    or pane.tab.facts is not None)
    app.colours = groups = ColourGroups(app)
    app.save_hooks.append(groups.finish)
    app.add_command("options.colours", groups.ask, menu="options/33", scope="panels")
    for pane in app.panes:
        groups.dress(pane)


def ask_filter(app, pane):
    """The form of the filter. A form left empty shows all files."""
    was = pane.tab.mask or ""

    def mask_of(got):
        return text.unshown(got["mask"], was).strip()

    got = facts.ask(app, text.t("filter.title"), pane.tab.facts, [
        {"id": "mask", "kind": "text", "label": text.t("mask.label"), "value": text.shown(was)}],
        lambda got: masks.wrong(app.core, mask_of(got)) if mask_of(got) else None)
    if got is not None:
        pane.set_filter(mask_of(got), got["facts"])


class ColourGroups:
    """``app.colours``. The names of the user's groups in a ``FileList`` are
    ``"own-<colour>"``."""

    def __init__(self, app):
        self.app = app
        data = state.load(STATE)
        found = data.get("groups") if isinstance(data, dict) else None
        self.groups = [(one[0], one[1]) for one in (found if isinstance(found, list) else [])
                       if isinstance(one, list) and len(one) == 2 and isinstance(one[0], str)
                       and one[0] and one[1] in COLOURS
                       and masks.wrong(app.core, one[0]) is None][:KEPT]
        self._unsaved = False
        self._fresh()

    def _fresh(self):
        self._of = functools.lru_cache(REMEMBERED)(self._group)

    def _group(self, name):
        core = self.app.core
        for mask, colour in self.groups:
            try:
                if core.mask_match(mask, name):
                    return "own-" + colour
            except (core.EngineError, UnicodeError, ValueError):
                pass
        return None

    def classify(self, name, mode=None, flags=0):
        """``FileList.classify``. A folder keeps its colour."""
        own = None if (flags or 0) & (places.DIR | places.PARENT) or not self.groups \
            else self._of(name)
        return own or file_group(name, mode, flags)

    def dress(self, pane):
        pane.list.classify = self.classify
        pane.list.groups = dict(GROUPS, **{"own-" + colour: (colour, 0) for colour in COLOURS})

    def change(self, groups):
        self.groups = groups[:KEPT]
        self._fresh()
        self._unsaved = True
        data = self._data()

        def written(why):
            if why is not None:
                self.app.say(text.t("state.not_saved", why=why), "danger", 6)
            elif data == self._data():
                self._unsaved = False

        self.app.work(state.save, STATE, data, done=written)
        self.app.invalidate()

    def _data(self):
        return {"version": 1, "groups": [list(group) for group in self.groups]}

    def finish(self, app):
        if self._unsaved:
            self._unsaved = not app.save(STATE, self._data())

    # ---- the dialog ------------------------------------------------------------------
    def ask(self, app, _pane):
        """Options > Colour groups."""
        at = 0
        while True:
            known = list(self.groups)
            got = pick(app, text.t("colours.title"),
                       [("%-10s " % text.t("colours." + colour), mask) for mask, colour in known],
                       at, ("INSERT", "DELETE", "u"), text.t("colours.hint"))
            if got is None:
                return
            key, index = got
            at = index or 0
            if key == "INSERT":
                new = self._ask_one(("", COLOURS[0]))
                if new is not None:
                    known.insert(at, new)
            elif index is None:
                continue
            elif key == "DELETE":
                del known[index]
            elif key == "u":
                if index:
                    known.insert(index - 1, known.pop(index))
                    at = index - 1
            else:
                known[index] = self._ask_one(known[index]) or known[index]
            if known != self.groups:
                self.change(known)

    def _ask_one(self, group):
        got = form_dialog(self.app, text.t("colours.title"), [
            {"id": "mask", "kind": "text", "label": text.t("mask.label"),
             "value": text.shown(group[0])},
            {"id": "colour", "kind": "radio", "label": text.t("colours.colour"), "value": group[1],
             "choices": [(colour, text.t("colours." + colour)) for colour in COLOURS]}],
            validate=lambda got: masks.wrong(self.app.core, got["mask"].strip())
            if got["mask"].strip() else text.error("invalid-mask"))
        return None if got is None else (text.unshown(got["mask"], group[0]).strip(), got["colour"])
