"""
themeparts.py: theme parts, the same widgets twice.

Both columns hold the same table, list, input, button and progress bar. The
left column is drawn with the palette of the current theme stripped of its
``"parts"``: every slot falls back to the role in the catalogue. The right
column is drawn with the same palette plus a small ``"parts"`` object (the
theme's own parts, then the ones set here), and its second list is a widget
whose ``part`` is ``"demoSide"``, a part registered with
``themes.register_part("demoSide", like="list")``. Switch the theme in the
menu: both columns follow it, and only the right one has parts.

Under the columns:

* the origin line: the part of the focused widget and, for each of its
  slots, where the value comes from (``themes.part_origin``): the palette's
  own parts, the part it is registered like, or the catalogue. Each column
  answers with its own palette.
* "Save as my theme": the right column's palette, written with
  ``themes.save_theme`` into the user's theme folder (``themes.user_dir()``)
  as ``demo-parts.json``; ``themes.refresh()`` then lists it in the theme
  menu. With no folder (``user_dir()`` is ``""``) nothing is written. The
  page never writes into the bundled theme folder.
* the theme builder's command, ``contheme``. The page does not start it.
"""
import os

from console_ui import i18n, themes
from console_ui.widgets import Button, ListBox, ProgressBar, Table, TextInput, Widget
from console_ui.widgets_layout import Flex

from demo.kit.page import DemoPage
from demo.kit.widgets import Backdrop, Line
from demo.registry import PageInfo

__all__ = ["ThemePartsPage", "PAGE", "DEMO_PARTS", "DEMO_THEME_KEY", "BUILDER_COMMAND",
           "PartsFlex", "origin_text", "save_mine"]

#: The slots the right column sets. A value is a role of the current theme.
DEMO_PARTS = {
    "tableHead": {"bg": "accent", "fg": "accentFg", "sort": "accentFg"},
    "table": {"selBg": "accent", "selFg": "accentFg"},
    # borderFocus is set for "list" only: "demoSide" takes it from there ("like").
    "list": {"selBg": "accent", "selFg": "accentFg", "borderFocus": "success"},
    "input": {"bg": "winBg2", "focus": "success"},
    "button": {"bg": "accent", "fg": "accentFg"},
    "progress": {"fill": "success", "trough": "winBg2"},
    # Only the widgets whose ``part`` is "demoSide"; the other lists keep "list".
    "demoSide": {"bg": "selBg", "fg": "selFg", "selBg": "accent", "selFg": "accentFg"},
}

#: The parts this page registers, and the part each one is like.
LIKES = {"demoSide": "list"}

#: The file name (without ``.json``) that "Save as my theme" writes.
DEMO_THEME_KEY = "demo-parts"
#: The command of the theme builder, named on the page and never started.
BUILDER_COMMAND = "contheme"

for _name, _like in LIKES.items():
    themes.register_part(_name, like=_like)
# The same check a theme file's "parts" gets: a typing mistake fails here.
themes.check_parts(__name__, DEMO_PARTS)

#: origin of ``themes.part_origin`` -> its i18n key, in the order shown.
ORIGINS = (("theme", "own"), ("like", "like"), ("default", "catalogue"))


def bare(t):
    """``t`` without parts: what a theme file without ``"parts"`` gives."""
    return themes.Palette(t)


def with_parts(t):
    """``t`` with its own parts and ``DEMO_PARTS`` on top."""
    p = themes.Palette(t)
    merged = {name: dict(slots) for name, slots in (getattr(t, "parts", None) or {}).items()}
    for name, slots in DEMO_PARTS.items():
        merged.setdefault(name, {}).update(slots)
    p.parts = merged
    return p


def same(t):
    """``t`` as it is: the palette of everything outside the two columns."""
    return t


class PartsFlex(Flex):
    """A ``Flex`` that draws its children with another palette."""

    def __init__(self, *args, palette=bare, **kw):
        super().__init__(*args, **kw)
        self.palette = palette

    def draw(self, scr, t, app, focused):
        super().draw(scr, self.palette(t), app, focused)


def origin_text(widget, palette):
    """One line: the part ``widget`` paints with and where each of its slots
    comes from under ``palette``."""
    t = i18n.t
    # A widget's own ``part`` wins over its class's ``PART``.
    name = (widget.part or widget.PART) if isinstance(widget, Widget) else None
    if not name or name not in themes.part_names():
        return t("demo.themeparts.origin.none")
    groups = {origin: [] for origin, _key in ORIGINS}
    for slot in themes.slots_of(name):
        _value, origin = themes.part_origin(palette, name, slot)
        groups[origin].append(slot)
    if name in themes.PARTS:
        label = name
    else:
        label = t("demo.themeparts.origin.registered", name=name, like=LIKES.get(name, "?"))
    shown = [t("demo.themeparts.origin." + key, slots=" ".join(groups[origin]),
               like=LIKES.get(name, ""))
             for origin, key in ORIGINS if groups[origin]]
    return t("demo.themeparts.origin.line", part=label, groups=" · ".join(shown))


class OriginLine(Line):
    """The origin line: follows the focus on every draw."""

    def __init__(self, page):
        super().__init__(role="text")
        self.page = page

    def draw(self, scr, t, app, focused):
        widget = app.focused() if app is not None else None
        self.set_text(origin_text(widget, self.page.palette_of(widget)(app.palette)))
        super().draw(scr, t, app, focused)


def _bundled_dir():
    return os.path.join(os.path.dirname(os.path.abspath(themes.__file__)), "themes")


def save_mine(app):
    """Write the right column's palette into the user's theme folder and list
    it again. Returns the path, or None when nothing was written."""
    t = i18n.t
    folder = themes.user_dir()
    if not folder:
        app.toast(t("demo.themeparts.save.nofolder"), "warning")
        return None
    if os.path.normcase(os.path.abspath(folder)) == os.path.normcase(_bundled_dir()):
        app.toast(t("demo.themeparts.save.bundled"), "warning")
        return None
    base = app.palette
    palette = with_parts(base)
    palette.syntax = getattr(base, "syntax", None)
    name = t("demo.themeparts.save.name", name=base.get("name", app.theme_key))
    path = os.path.join(folder, DEMO_THEME_KEY + ".json")
    try:
        path = themes.save_theme(path, palette, name=name)
    except (OSError, ValueError) as exc:
        app.toast(t("demo.themeparts.save.failed", error=getattr(exc, "strerror", None) or exc),
                  "danger")
        return None
    themes.refresh()
    parts = len(themes.dump_theme(palette).get("parts", {}))
    app.toast(t("demo.themeparts.save.done", path=path, n=parts), "success")
    return path


def _column(palette, title, side):
    t = i18n.t
    cols = [{"title": t("demo.themeparts.col.name"), "w": 14},
            {"title": t("demo.themeparts.col.state"), "w": 10}]
    rows = [["alpha", "ready"], ["beta", "running"], ["gamma", "stopped"], ["delta", "ready"]]
    table = Table(0, 0, cols, rows, w=30, h=7)
    lst = ListBox(0, 0, ["one", "two", "three"], w=30, h=4)
    side_list = ListBox(0, 0, ["one", "two", "three"], w=30, h=4)
    if side:
        side_list.part = "demoSide"
    field = TextInput(0, 0, w=30, value=t("demo.themeparts.field"))
    button = Button(0, 0, t("demo.themeparts.button"))
    bar = ProgressBar(0, 0, value=65, w=30)
    head = Line(title, role="title")
    row = Flex(orientation="h", gap=2, children=[button, bar], sizes=["auto", "1fr"])
    kids = [head, table, lst, side_list, field, row]
    flex = PartsFlex(orientation="v", fill=True, gap=1, children=kids,
                     sizes=[1, 7, 4, 4, 1, 1], palette=palette)
    return flex, (table, lst, side_list, field, button)


class ThemePartsPage(DemoPage):
    """Two columns of the same widgets; see the module text."""

    title = "@demo.themeparts.title"
    help = "@demo.themeparts.help"
    min_size = (70, 27)

    columns = ()
    save_button = None

    def content(self, app):
        t = i18n.t
        left, left_kids = _column(bare, t("demo.themeparts.without"), side=False)
        right, right_kids = _column(with_parts, t("demo.themeparts.with"), side=True)
        self.columns = ((left_kids, bare), (right_kids, with_parts))
        save = self.save_button = Button(0, 0, t("demo.themeparts.save"), on_activate=save_mine)
        save.tooltip = "themes.save_theme(os.path.join(themes.user_dir(), name), palette)"
        builder = Line(t("demo.themeparts.builder", command=BUILDER_COMMAND), role="textMuted")
        bottom = Flex(orientation="h", gap=2, children=[save, builder], sizes=["auto", "1fr"])
        body = Flex(orientation="h", gap=2, children=[left, right], sizes=[None, None])
        return [Backdrop(),
                Flex(orientation="v", fill=True, pad=(1, 0), children=[body, OriginLine(self),
                                                                      bottom],
                     sizes=["1fr", 1, 1])]

    def palette_of(self, widget):
        """The palette function of the column ``widget`` is in (``same``
        outside both columns)."""
        for kids, palette in self.columns:
            if any(widget is kid for kid in kids):
                return palette
        return same


PAGE = PageInfo("themeparts", order=67, title="@demo.themeparts.title",
                blurb="@demo.themeparts.blurb", factory=ThemePartsPage,
                tags=("theme", "parts", "slots", "palette", "register_part", "part_origin",
                      "save_theme", "user_dir", "contheme"))
