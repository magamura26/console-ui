"""
pages.py — a lightweight page/navigation layer on top of the flat App widget
list. The framework has no navigation stack of its own; PageManager provides
one by swapping App.widgets / focus_list / focus_idx wholesale.

    from console_ui import App
    from console_ui.pages import Page, PageManager
    from console_ui.widgets import Label, Button

    class Home(Page):
        title = "Home"
        def build(self, app):
            return [Label(2, 2, "Hello"),
                    Button(2, 4, "&Next", on_activate=lambda a: pm.goto(Second()))]

    app = App()
    pm = PageManager(app)
    pm.goto(Home())
    app.run()

Nothing in the framework is modified — App.add(), App.widgets, App.focus_list
and App.focus_idx are all public and used exactly as the event loop uses them.
"""


class Page:
    """One screen's worth of widgets. Subclass and override build()."""

    title = ""
    #: Page-level help for App.show_help (F1): None | str ("@key" allowed) |
    #: list[str] | callable(widget, app). Consulted after the focused widget's
    #: own help and tooltip, before App.help.
    help = None

    def build(self, app):
        """Return the list of widgets for this page. Called on every mount
        (goto / refresh), so build from a model/state object rather than
        caching widgets — that is what makes conditional fields possible."""
        return []

    def on_enter(self, app):
        """Called after the page's widgets are mounted."""
        pass

    def on_leave(self, app):
        """Return True to allow navigation away, False to veto (e.g. unsaved
        edits). Default allows."""
        return True

    def validate(self, app):
        """Return a list of human-readable error strings (empty = OK).
        PageManager does not call this itself; wizard flows call it before
        advancing."""
        return []

    @classmethod
    def from_spec(cls, source, actions=None, title=None):
        """A page whose widgets come from a JSON spec instead of Python code.

            pm.goto(Page.from_spec("demo/forms_page.json", actions=ACTIONS))

        *source* is a page-spec dict or a path to a ``.json`` file (see
        ``console_ui.spec.load_page``), *actions* the name -> callable mapping
        that ``"action:<name>"`` props resolve through. Returns a
        :class:`SpecPage` — an ordinary ``Page`` that a ``PageManager`` mounts
        with no special-casing — whose ``title`` comes from the spec unless
        *title* overrides it.

        This is a convenience constructor, so it returns a ``SpecPage`` even
        when called on a subclass; to add ``on_enter`` / ``validate`` to a
        spec-driven page, subclass ``SpecPage`` itself.
        """
        return SpecPage(source, actions=actions, title=title)


class SpecPage(Page):
    """A :class:`Page` backed by a page spec (see ``docs/spec-format.md``).

    The document is read once, at construction; ``build()`` rebuilds live
    widgets from it on every mount, which keeps the normal Page contract
    (fresh widgets per mount, no cached instances shared between mounts).

    ``title`` is the constructor's *title* when one was given, otherwise the
    spec's ``title`` resolved on every read, so an ``"@key"`` title follows
    a language switch. Assigning ``page.title`` pins it like the argument."""

    def __init__(self, source, actions=None, title=None):
        from . import spec as _spec       # local: pages.py stays import-free
        self.spec = _spec.read_page(source)
        self.actions = actions
        self.source = source
        self._title_override = title      # None: resolve from the spec

    @property
    def title(self):
        if self._title_override is not None:
            return self._title_override or ""
        from . import spec as _spec
        return _spec.resolve_title(self.spec) or ""

    @title.setter
    def title(self, value):
        self._title_override = value

    def build(self, app):
        from . import spec as _spec
        return _spec.load_page(self.spec, self.actions)


class PageManager:
    """Owns the current Page and rebuilds the App's flat widget list on every
    navigation. Keeps a history stack so back() works.

    A language change (``App.set_lang``, ``i18n.set``, the ``lang_menu``
    builtin) calls ``refresh()`` on the mounted page, so ``@key`` spec text
    and a spec page's title re-resolve. Because refresh rebuilds the widgets,
    values typed into fields that the page does not keep in its own model are
    dropped on a language switch."""

    def __init__(self, app):
        from . import i18n                # local: pages.py stays import-free
        self.app = app
        self._page = None
        self._history = []
        i18n.on_change(self._on_lang_change)   # held weakly by i18n

    def _on_lang_change(self, code):
        if self._page is not None:
            self.refresh()

    @property
    def current(self):
        return self._page

    def goto(self, page, remember=True):
        """Navigate to *page*. Honors the current page's on_leave() veto.
        Returns True if navigation happened, False if vetoed."""
        cur = self._page
        if cur is not None:
            if not cur.on_leave(self.app):
                return False
            if remember:
                self._history.append(cur)
        self._mount(page)
        return True

    def refresh(self):
        """Rebuild the current page in place (e.g. after a controlling toggle
        changed which fields should appear). No history change, no on_leave."""
        if self._page is not None:
            self._mount(self._page, transition=False)   # rebuild in place: no effect

    def back(self):
        """Pop the history stack and mount the previous page. Returns True if
        there was somewhere to go back to."""
        if not self._history:
            return False
        prev = self._history.pop()
        self._mount(prev)
        return True

    def _mount(self, page, transition=True):
        app = self.app
        # Page transition (App.page_transition): remember where the old
        # panels were so App.reveal can dissolve the vacated cells first.
        old_rects = None
        if transition and getattr(app, "page_transition", None) and hasattr(app, "reveal"):
            from . import intro
            old_rects = intro.window_rects(app)
        app.widgets = []
        app.focus_list = []
        app.focus_idx = 0
        # App.add indexes named widgets here and App.find reads it; without
        # a reset, find() keeps returning widgets of a page already gone.
        if isinstance(getattr(app, "by_name", None), dict):
            app.by_name.clear()
        # A handler may navigate from inside MOUSE_DOWN: the App's drag
        # capture and double-click seed would then point at a widget of the
        # old page. Those live in app.py; resetting them here is the page
        # layer's half of the contract.
        if hasattr(app, "_drag"):
            app._drag = None
        if hasattr(app, "_last_click"):
            app._last_click = None
        self._page = page
        app.page_help = getattr(page, "help", None)
        for w in page.build(app):
            app.add(w)
        page.on_enter(app)       # after build, as the Page docstring promises
        if old_rects is not None:
            app.reveal(old_rects=old_rects)
