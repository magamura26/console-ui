"""
designer.py: the library's page designer, running inside the demo.

``console_ui.designer`` is a complete application: a page as a tree, the
widget kinds that can be added, a live preview and a property grid, over a
``Design`` that is a page document. This page puts that application in one
``AppView`` (cells mode, the whole page area less a hint row) and hands it
the keys while the view has the focus: Tab, Esc, F10 and the Alt and Ctrl
keys the designer lists are the designer's, not the demo's. Ctrl+G leaves
the view; Ctrl+Q still quits the demo; F1 is this page's help; F2 goes Home.

What is on the page
-------------------
* The designer in the outer theme, over a small sign-up form that was built
  with ``Design.add`` and ``Design.set_prop`` and has an empty undo history.
  The palette has the focus, so Enter adds a widget at once.
* A hint row under the view that says who gets the keys, and ``Start over``,
  which brings the form back (a new ``Design``). It is also the second place
  the focus can go, so Ctrl+G has somewhere to leave to.

On the first entry of a live or recorded run the form builds itself: its
widgets arrive one by one, 0.2 s apart, in the tree and in the preview. A
key, a click or leaving the page ends that at once with the whole form in
place. A static run shows the finished form.

What is kept
------------
The ``Design`` lives in ``self.state``: leaving the page and coming back and
a theme change build the view again over the same document, with its
selection and its undo history. A resize reaches the designer as a terminal
resize (``rebuild=False``), so it keeps its focus and what it was doing;
only a resize across ``min_size`` mounts the page again. Nothing is saved
when the page is left.

Files
-----
The page opens no file dialog and touches no disk of its own. The
designer's Save and Open (menu, Ctrl+S, Ctrl+O) work in a live run only,
through the designer's own dialogs. In a static or recorded run they are
off: the key is spent and the designer says so in its status row. The
designer's Quit leaves the demo as Ctrl+Q does.
"""
from console_ui import i18n
from console_ui.designer import Design, build_app
from console_ui.widgets import Button
from console_ui.widgets_layout import Flex

from .. import nav
from ..kit.appview import AppView
from ..kit.page import DemoPage
from ..kit.widgets import Backdrop, Line, focus
from ..registry import PageInfo

__all__ = ["DesignerPage", "DesignerView", "HintLine", "starter", "PAGE", "BUILD_STEP"]

#: Seconds between two widgets of the form arriving on the first entry.
BUILD_STEP = 0.2


def _t(key, **kw):
    return i18n.t("demo.designer." + key, **kw)


def starter():
    """The page the designer starts with: a sign-up form in the language in
    force, made with the designer's own model (``add`` and ``set_prop``)
    and handed over as a fresh ``Design`` (nothing to undo, nothing
    unsaved). The page root is selected, so what is added goes to the end
    of the form. A document: a later language switch does not change it."""
    made = Design()
    root = ("widgets", 0)
    for name, value in (("orientation", "v"), ("fill", True), ("pad", "[1, 2]")):
        made.set_prop(root, name, value)
    made.select(root)
    for kind, props in (("label", {"text": _t("form.title")}),
                        ("input", {"placeholder": _t("form.name"), "frame": "none"}),
                        ("input", {"placeholder": _t("form.email"), "frame": "none"}),
                        ("checkbox", {"label": _t("form.news")}),
                        ("button", {"label": _t("form.signup"), "variant": "primary"})):
        path = made.add(kind)
        for name, value in props.items():
            made.set_prop(path, name, value)
    design = Design(made.doc)
    design.select(root)
    return design


class DesignerView(AppView):
    """The designer's view. It keeps its frames (the designer is composed
    when it changed, not on every frame of the page) and follows the outer
    theme when that changes."""

    keep_frames = True

    def on_key(self, key, app):
        """F1 is the page's help, not the designer's own (which has little
        to say): the app's help key then finds a widget that did not take it."""
        if key == "F1":
            return False
        return super().on_key(key, app)

    def draw(self, scr, t, app, focused):
        if app.theme_key != self.theme:
            self.set_theme(app.theme_key)
        super().draw(scr, t, app, focused)


class HintLine(Line):
    """A ``Line`` with two texts: ``inside`` while ``view`` has the focus
    (on the accent colour, so it is plain who gets the keys), ``outside``
    otherwise."""

    def __init__(self, view, inside, outside):
        super().__init__(outside)
        self.view = view
        self._out = self.spans
        self.set_text(inside)
        self._in = self.spans

    def draw(self, scr, t, app, focused):
        if app.focused() is self.view:
            self.spans, self.role, self.bg = self._in, "accentFg", "accent"
        else:
            self.spans, self.role, self.bg = self._out, "textDim", "winBg"
        super().draw(scr, t, app, focused)


class DesignerPage(DemoPage):
    """See the module text."""

    title = "@demo.designer.title"
    help = "@demo.designer.help"
    min_size = (72, 20)
    tick_interval = 0.1

    app = view = hint = again = root = None
    _capture = None

    # ---- the design ---------------------------------------------------------
    def design(self):
        """The ``Design`` being edited: made once, kept by the page."""
        st = self.state
        if st.get("design") is None:
            st["design"] = starter()
        return st["design"]

    def files_off(self):
        """Save and Open are off in a static or recorded run."""
        app = self.app
        return app is not None and (app.static or app.recording)

    def no_files(self, inner):
        inner.flash(_t("nofiles"))
        return False

    def _make(self, cols, rows):
        """The designer app for the view: over the page's own design, with
        the three commands that reach outside it put right."""
        inner = build_app(self.design(), cols, rows)
        ctl = inner.designer
        save, open_ = ctl.save, ctl.open
        outer = self.app

        def guarded_save(ask=False):
            return self.no_files(inner) if self.files_off() else save(ask)

        def guarded_open():
            return self.no_files(inner) if self.files_off() else open_()

        ctl.save, ctl.open = guarded_save, guarded_open
        ctl.quit = lambda: outer.quit()
        return inner

    # ---- building -----------------------------------------------------------
    def content(self, app):
        self.app = app
        self.settle()
        self.view = DesignerView(0, 0, 40, 12, make=self._make, theme=app.theme_key,
                                 rebuild=False)
        self.view.status_hint = _t("status.view")
        self.again = Button(0, 0, _t("reset"), style="flat", on_activate=self.start_over)
        self.again.status_hint = _t("status.reset")
        self.hint = HintLine(self.view, _t("hint.in"), _t("hint.out"))
        bottom = Flex(orientation="h", gap=1, sizes=["1fr", "auto"],
                      children=[self.hint, self.again])
        self.root = Flex(orientation="v", fill=True, sizes=["1fr", 1],
                         children=[self.view, bottom])
        self.root.x, self.root.y, self.root.w, self.root.h = app.page_rect()
        self.root.layout()
        self._palette_first()
        return [Backdrop(), self.root]

    def _palette_first(self):
        """The kinds list has the designer's focus, so Enter adds a widget at
        once. The designer lays itself out in its first pass."""
        view = self.view
        if view.tick():
            focus(view.inner, view.inner.designer.palette)

    def start_over(self, app=None):
        """Bring the sign-up form back: a new ``Design``, the designer built
        again over it."""
        self.settle()
        self.state["design"] = starter()
        if self.view is not None:
            self.view.reset()
            focus(self.app, self.view)
        return True

    # ---- the form builds itself on the first entry ---------------------------
    def settle(self):
        """End the arrival at once: the whole form is in the document."""
        build = self.state.pop("build", None)
        if build is not None:
            build["kids"][:] = build["held"]
            self._shown()

    def _shown(self):
        """The designer follows the document, which changed from outside."""
        design = self.design()
        design.version += 1
        view = self.view
        inner = view.inner if view is not None else None
        if inner is not None:
            inner.designer.refresh()
            view.refresh()

    def _begin_build(self, app):
        try:
            kids = self.design().doc["widgets"][0]["children"]
        except (KeyError, IndexError, TypeError):
            return
        if not kids:
            return
        self.state["build"] = {"kids": kids, "held": list(kids), "t0": app.clock()}
        del kids[:]
        self._shown()

    def _build_step(self, now):
        build = self.state["build"]
        count = int((now - build["t0"]) / BUILD_STEP + 1e-9)
        held = build["held"]
        if count >= len(held):
            self.settle()
            return
        if len(build["kids"]) != count:
            build["kids"][:] = held[:count]
            self._shown()

    # ---- life cycle ---------------------------------------------------------
    def _keys(self, app, key):
        """The page's place in the key chain: every key goes to the designer
        while its view has the focus, except F1 (this page's help), F2 (Home)
        and, in a run without files, Ctrl+S and Ctrl+O, which are spent with
        a word."""
        view = self.view
        if view is None or key in ("F1", "F2"):
            return key
        if self.state.get("build") is not None and app.focused() is view:
            self.settle()
        if key in ("CTRL_S", "CTRL_O") and self.files_off():
            if view.inner is not None:
                self.no_files(view.inner)
                view.refresh()
            return None
        return view.capture_key(app, key)

    def enter(self, app):
        self._capture = nav.push_capture(app, self._keys)
        focus(app, self.view)
        st = self.state
        if not st.get("arrived") and not app.static:
            st["arrived"] = True
            self._begin_build(app)

    def leave(self, app):
        if self._capture is not None:
            nav.pop_capture(app, self._capture)
            self._capture = None
        self.settle()
        return True

    def tick(self, app, now):
        moved = False
        if self.state.get("build") is not None:
            self._build_step(now)
            moved = True
        view = self.view
        if view is not None and view.inner is not None:
            before = view.changes
            view.tick()
            if view.changes != before:
                moved = True
        return None if moved else False


PAGE = PageInfo("designer", order=90, title="@demo.designer.title",
                blurb="@demo.designer.blurb", factory=DesignerPage,
                tags=("designer", "editor", "builder", "spec", "json", "widgets", "no code",
                      "appview", "embed"))
