"""Going about: folders, the location menu, the two panels, tabs, the info
panel."""
from console_ui.dialogs import form_dialog
from console_ui.menus import popup_menu

from .. import text
from ..core import places
from ..ui import sizes
from ..ui.desk import PaneWindow
from ..ui.info import InfoPanel
from ..ui.screen import CommanderPanels
from . import fileops

__all__ = ["register"]


def register(app):
    add = app.add_command
    add("pane.open", lambda app, pane: pane.open_current(), keys=("ENTER",),
        menu="files/10")
    add("pane.stop", lambda app, pane: pane.give_up(), keys=("ESCAPE",),
        when=lambda app, pane: pane.move is not None)

    add("pane.up", lambda app, pane: pane.up(), keys=("CTRL_PGUP",), menu="commands/10")
    add("pane.root", lambda app, pane: pane.root(), keys=("CTRL_BACKSLASH",), menu="commands/11")
    add("pane.back", lambda app, pane: pane.back(), keys=("ALT_LEFT",), menu="commands/12",
        when=lambda app, pane: bool(pane.tab.back))
    add("pane.forward", lambda app, pane: pane.forward(), keys=("ALT_RIGHT",),
        menu="commands/13", when=lambda app, pane: bool(pane.tab.forward))
    add("pane.go_to", go_to, menu="commands/14")
    add("pane.refresh", refresh, keys=("CTRL_R",), menu="commands/15")
    two = {"scope": CommanderPanels, "shown": lambda app: not app.desk_mode.on}
    add("pane.places_left", lambda app, panels: choose_place(app, panels.panes[0]),
        keys=("ALT_F1",), menu="commands/20", **two)
    add("pane.places_right", lambda app, panels: choose_place(app, panels.panes[1]),
        keys=("ALT_F2",), menu="commands/21", **two)
    add("pane.places", choose_place, menu="side/60", shown=two["shown"])
    # a window on the desk has no side: both keys are for the one in front
    add("pane.places_here", lambda app, window: choose_place(app, window.pane),
        keys=("ALT_F1", "ALT_F2"), menu="side/60", scope=PaneWindow,
        shown=lambda app: app.desk_mode.on)
    add("pane.info", toggle_info, keys=("CTRL_L",), menu="commands/50",
        when=lambda app, pane: app.host.can_cover,
        checked=lambda app, pane: isinstance(app.host.covering, InfoPanel))

    add("panel.switch", lambda app, pane: app.host.switch_panel(app), keys=("TAB", "BACKTAB"),
        menu="window/10", scope="panels", when=lambda app, pane: app.host.other is not None)
    panels = {"scope": "panels", "when": lambda app, pane: app.host is app.panels,
              "shown": lambda app: not app.desk_mode.on}
    add("panel.swap", lambda app, pane: app.panels.swap_panels(app), keys=("CTRL_U",),
        menu="window/11", **panels)
    add("panel.halves", lambda app, pane: app.panels.set_ratio(0.5), menu="window/12", **panels)
    # (a command line with a text has these two keys for itself: ``ui.cmdline``)
    add("panel.divider_left", lambda app, pane: app.panels.divider_left(app),
        keys=("CTRL_LEFT",), menu="window/13", **panels)
    add("panel.divider_right", lambda app, pane: app.panels.divider_right(app),
        keys=("CTRL_RIGHT",), menu="window/14", **panels)
    add("panel.shorter", lambda app, pane: app.lower(pane, 1), keys=("CTRL_UP",),
        menu="window/15", **panels)
    add("panel.taller", lambda app, pane: app.lower(pane, -1), keys=("CTRL_DOWN",),
        menu="window/16", **panels)
    add("panel.left", lambda app, pane: app.panels.toggle_left(app), keys=("CTRL_F1",),
        menu="window/20", checked=lambda app, pane: app.panels.left_on, **panels)
    add("panel.right", lambda app, pane: app.panels.toggle_right(app), keys=("CTRL_F2",),
        menu="window/21", checked=lambda app, pane: app.panels.right_on, **panels)

    several = {"when": lambda app, pane: len(pane.tabs) > 1}
    add("tab.new", lambda app, pane: pane.new_tab(), keys=("CTRL_N",), menu="window/30")
    add("tab.close", lambda app, pane: pane.close_tab(), keys=("CTRL_W",), menu="window/31",
        **several)
    add("tab.next", lambda app, pane: pane.next_tab(), keys=("ALT_PGDN",), menu="window/32",
        **several)
    add("tab.previous", lambda app, pane: pane.next_tab(-1), keys=("ALT_PGUP",),
        menu="window/33", **several)

    # the sizes of the drives arrive later than the list of them
    app.pump.subscribe("roots", lambda *_event: app.invalidate())


def go_to(app, pane):
    """Ask for a folder and go there. What is typed counts from the folder
    of the pane."""
    title = text.t("goto.title")
    field, place = fileops.folder_field(app, pane.location, "folder", text.t("goto.prompt"), "",
                                        title, fileops.Known())

    def wrong(got):
        try:
            if got["folder"].strip():
                place(got["folder"])
            return None
        except (app.core.EngineError, UnicodeError, ValueError):
            return text.error("invalid-name")

    got = form_dialog(app, title, [field], validate=wrong)
    if got is not None and got["folder"].strip():
        at, trust = place(got["folder"])
        pane.go(at, trust=trust)


def ask_drives(app):
    """Ask for the sizes of the drives, a network drive only while a panel
    has a folder of it open."""
    places.ask_drives(app.engine, app.core,
                      [pane.location for pane in app.panes if not pane.held])


def refresh(app, pane):
    """Read the folder again. Those rows of a temp panel go whose
    entry is not there any more."""
    if pane.temp is not None and not pane.held:
        app.temp.drop_gone(pane.temp)
    return pane.refresh()


def choose_place(app, pane):
    """The location menu of ``pane``: the drives, then what the features
    add (``app.location_providers``). A panel that is hidden or covered is
    shown when a place is picked for it. An entry of a feature can be a
    function in the place of a location: ``fn(app, pane)`` is called when it
    is picked (a site that is connected first, a list that opens)."""
    items = []
    ask_drives(app)
    for at, label, kind, _fstype, _total, free in app.engine.roots(False):
        name = text.shown(at)
        if len(name) == 3 and name[1:] == ":\\":
            name = "&" + name[:2]               # a drive letter picks its row
        else:
            name = name.replace("&", " ")
        about = text.shown(label).replace("&", " ") if label else text.t("root." + kind)
        items.append({"label": "%s  %s" % (name, about), "location": at,
                      "hint": "" if free is None else sizes.said(free)})
    app.pump.kick()
    for provider in app.location_providers:
        more = provider(app)
        if more:
            items.append({"sep": True})
        for label, at in more:
            item = {"label": text.shown(label).replace("&", " "), "location": at}
            if at is None:                      # a remark
                item["disabled"] = True
            elif callable(at):
                item.update(location=None, run=at)
            items.append(item)
    if not items:
        return False
    lst = pane.list
    picked = popup_menu(app, lst.x + 2, lst.y + 1, items)
    if picked is not None:
        if app.host is app.panels and pane in app.panels.panes:
            app.panels.reveal(pane)
        if picked.get("run") is not None:
            picked["run"](app, pane)
        else:
            pane.go(picked["location"], trust=places.PICKED)


def toggle_info(app, _pane):
    """Show the info panel in the place of the passive panel, or take it
    away again."""
    host = app.host
    if isinstance(host.covering, InfoPanel):
        host.drop_cover()
        return
    host.cover(InfoPanel(app))
    ask_drives(app)
    app.pump.kick()
