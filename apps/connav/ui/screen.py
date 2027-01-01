"""The two panels as one widget, and what ConNAV calls the host of the panes.

``PaneHost`` marks a widget that shows panes. The panel commands of ConNAV
are actions of the scope "widget" that belong to this class
(``ConnavApp.add_command``), so a key runs one only while a ``PaneHost`` is
in the top window of the desk; with a viewer or a terminal there the same
key is that program's. What a host does with a key is ``route``.

``CommanderPanels`` is the host of the commander screen: a ``FilePanels``
whose two lists belong to two ``Pane`` objects. A widget can take the place
of the passive panel for a while (``cover``): the info panel does. The host
of one pane in a window of the desk is ``ui.desk.PaneWindow``.

The two can be lower than the screen (``lowered``). The rows below them show the
shell; the desk of the app gives both windows their rows (``app._Desk``).
"""
from console_ui.widgets_files import FilePanels

from .pane import PaneList

__all__ = ["CommanderPanels", "PaneHost"]

#: What a POSIX terminal sends for a key that has a name only with the kitty
#: protocol.
_NAMES = {"\x1d": "CTRL_]"}


class PaneHost:
    """What a host has:

    ``pane``     the ``Pane`` the keys act on, or None (no panel is shown,
                 or the active one is another widget)
    ``other``    the pane beside it, also when it is hidden or covered, or
                 None when there is no second one
    ``panes``    all that this host shows, from left to right

    A key goes first to the quick search while that is on, then to the
    command line when that has a use for it, then to the actions of
    ``PaneHost``, then to the list for moving about. The plain characters
    among the keys of the actions (``+ - *``) run one only while the command
    line is empty."""

    #: The Enter of a double click may come: a button is down on the host.
    _pressed = False

    pane = other = None
    panes = ()

    #: The widget that covers a pane, or None.
    covering = None
    #: Can ``cover`` put a widget in the place of the passive pane?
    can_cover = False

    def shows(self, pane):
        """Is ``pane`` drawn, when this host is?"""
        return False

    def cover(self, widget):
        """Show ``widget`` in the place of the passive pane."""

    def uncover(self):
        """Take the covering widget away; it, or None."""

    def switch_panel(self, app=None):
        """Give the keys to the other pane. False when there is none."""
        return False

    # ---- keys -----------------------------------------------------------------------
    def route(self, key, app, to_list):
        """A key of this host; ``to_list(key)`` gives it to the list."""
        if app.keymap.pending:
            return False                # the app finishes the chord
        key = _NAMES.get(key, key)
        pane = self.pane
        if pane is not None and (key == "ENTER" or pane.list.search_text is not None):
            # Enter may be the one of a double click that landed on no row;
            # both end here with False for a key they have no use for
            if to_list(key):
                return True
        pressed, self._pressed = self._pressed, False
        if pane is not None and app.command_line is not None and \
                not (pressed and key == "ENTER") and app.command_line.takes(key, app):
            return True
        if len(key) > 1 or app.command_empty():
            if self.run_key_action(key, app):
                return True
        return to_list(key)

    def on_paste(self, said, app):
        """A paste is for the command line. It can be a list of files, too."""
        line = app.command_line
        before = None if line is None else line.value
        if self.pane is None or line is None or not line.on_paste(said, app):
            return False
        app.dnd.pasted(self.pane, before, said)
        return True


class CommanderPanels(PaneHost, FilePanels):
    """Two panes side by side."""

    #: Rows of the smallest panels: the borders, the column titles, two rows,
    #: the status row with its line, and the info row.
    LEAST = 8
    #: Rows the user took from the panels. It stays when the terminal has no
    #: room for it (``cut``).
    lowered = 0
    #: Ctrl+Left and Ctrl+Right move the divider by one column, with the
    #: bounds of a drag (``FilePanels.set_ratio``).
    divider_step = 1

    def cut(self, rows):
        """How many of ``rows``, the full height, the panels leave free."""
        least = self.LEAST + any(self._shown(side) and bool(getattr(lst, "tabs", None))
                                 for side, lst in enumerate(self._lists))
        return max(0, min(self.lowered, rows - least))

    def __init__(self, app, left, right, ratio=0.5):
        super().__init__(0, 0, 80, 20, left.list, right.list, keymap={}, ratio=ratio,
                         divider=True)
        self.app = app
        self._cover = None              # (the covering widget, the list under it)

    # ---- the panes ----------------------------------------------------------------
    def pane_at(self, side):
        """The pane on ``side`` (0, 1, "left", "right"), covered or not."""
        lst = self._lists[self._side(side)]
        if not isinstance(lst, PaneList):
            lst = self._cover[1]
        return lst.pane

    @property
    def panes(self):
        return self.pane_at(0), self.pane_at(1)

    @property
    def pane(self):
        lst = self.active
        if not isinstance(lst, PaneList) or not self._takes_keys(self.active_index):
            return None
        return lst.pane

    @property
    def other(self):
        # FilePanels has an ``other`` of its own: the widget. The pane under a
        # cover is still the other pane.
        return self.pane_at(1 - self.active_index)

    def shows(self, pane):
        return any(self._shown(side) and getattr(lst, "pane", None) is pane
                   for side, lst in enumerate(self._lists))

    def reveal(self, pane):
        """Show the panel of ``pane`` when it is hidden or covered."""
        if self.shows(pane):
            return
        if self._cover is not None and self._cover[1] is pane.list:
            self.drop_cover()
        self.hide(self._lists.index(pane.list), False)

    # ---- a widget in the place of a panel -------------------------------------------
    can_cover = True

    @property
    def covering(self):
        """The widget that covers a panel, or None."""
        return self._cover[0] if self._cover else None

    def cover(self, widget):
        """Show ``widget`` in the place of the passive panel. One at a time:
        the one before is taken away."""
        if self.covering is not widget:
            self.drop_cover()
        side = 1 - self.active_index
        self._cover = (widget, self._lists[side])
        if getattr(widget, "ENDS_SIZES", False):
            self.pane_at(side).end_sizes()
        self.set_panel(side, widget)
        self.hide(side, False)

    def uncover(self):
        """Show the panel again; the widget that covered it, or None."""
        if self._cover is None:
            return None
        widget, lst = self._cover
        side = self._lists.index(widget)
        self.set_panel(side, lst)
        self._cover = None
        return widget

    def beside(self, widget):
        """The pane on the other side of a widget that covers one."""
        return self.pane_at(1 - self._lists.index(widget))

    def drop_cover(self):
        """Take the covering widget away for good: ``uncover``, and its
        ``close()`` when it has one. When it had the keys, the pane beside it
        gets them."""
        widget = self.covering
        if widget is None:
            return
        if self.active is widget:
            self._activate_index(1 - self.active_index, self.app)
        self.uncover()
        close = getattr(widget, "close", None)
        if close is not None:
            close()

    def switch_panel(self, app=None):
        """Tab: the other panel gets the keys. A widget that covers it and
        takes no keys changes sides."""
        widget = self.covering
        side = 1 - self.active_index
        if widget is None or widget.focusable or not self._shown(side):
            return FilePanels.switch_panel(self, app)
        self.uncover()
        self._activate_index(side, app)
        self.cover(widget)

    # ---- keys -----------------------------------------------------------------------
    def claims(self, key):
        return False                    # ``Desk.capture`` asks ``on_key`` for every key

    def on_key(self, key, app):
        self._app = app
        return self.route(key, app, lambda key: FilePanels.on_key(self, key, app))

    def on_click(self, app, lx, ly, btn=0):
        self._pressed = True
        return super().on_click(app, lx, ly, btn)

    def on_release(self, app, lx, ly):
        self._pressed = False
        return super().on_release(app, lx, ly)
