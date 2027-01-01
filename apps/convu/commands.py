"""One command registry for keyboard, menu and palette."""

from dataclasses import dataclass
from typing import Callable

from console_ui.menus import action_items
from .renderers import navigation as nav, hex_view, image_view, markdown, syntax, edit_navigation


@dataclass(frozen=True)
class Command:
    group: str
    id: str
    label: str
    keys: tuple
    handler: Callable
    enabled: Callable
    checked: Callable = None
    state: Callable = None

    def run(self):
        return self.enabled() and self.handler() is not False

    def text(self):
        """The label with the state the command has now, if it has one."""
        state = self.state() if self.state else ""
        return f"{self.label}: {state}" if state else self.label


class _Text:
    """The label of an action, asked for each time it is drawn."""

    def __init__(self, cmd):
        self.cmd = cmd

    def __str__(self):
        return self.cmd.text()


def invoke(items, name):
    for cmd in items:
        if cmd.id == name:
            return cmd.run()
    return False


def register(app, workspace):
    app.actions.add("app.quit", lambda *_: app.request_quit(), label="&Quit", priority=20)
    app.keymap.bind("app.menu", "F9")
    app.keymap.bind("app.quit", ["F10", "CTRL_Q", "CTRL_C"])
    groups = {}
    for cmd in workspace.commands():
        aid = "convu." + cmd.id
        groups.setdefault(cmd.group, []).append(aid)
        app.actions.add(
            aid,
            lambda *_, cmd=cmd: workspace.invoke(cmd.id),
            keys=cmd.keys,
            label=_Text(cmd) if cmd.state else cmd.label,
            priority=35,
            enabled=lambda *_, cmd=cmd: cmd.enabled(),
            checked=(lambda *_, cmd=cmd: cmd.checked()) if cmd.checked else None,
        )
    app.actions.add(
        "convu.zen",
        lambda *_: app.toggle_zen(),
        label="&Zen mode",
        keys=("F11",),
        enabled=lambda *_: workspace.zen or bool(workspace.active_pane and not workspace.diff),
        checked=lambda *_: workspace.zen,
    )
    groups.setdefault("&View", []).append("convu.zen")
    for group, aid in [("&File", "app.quit"), ("&View", "app.theme"), ("&Help", "app.about")]:
        groups.setdefault(group, []).append(aid)
    return {
        name: groups[name]
        for name in ("&File", "&Edit", "&View", "&Search", "&Compare", "&Tabs", "&Help")
        if name in groups
    }


def collect(component):
    app = component.host.app
    ws = getattr(component, "ws", None)

    def active():
        return ws.active if ws is not None else component.session

    def pane():
        return component.active_pane if ws is not None else component

    def editing():
        return reading() and active().state.mode == "editor"

    def available():
        if ws is None:
            return component.attached and not component.session.closed
        return not component.disposed and not component.closing

    items = []

    def add(group, name, label, fn, keys=(), enabled=None, checked=None, state=None):
        feature = {"&Tabs": "tabs", "&Compare": "compare"}.get(group, "viewer")
        if group == "&Search" and "viewer" not in component.features:
            feature = "editor"
        if group == "&Edit" or name in ("new", "editor", "live", "narrow"):
            feature = "editor"
        if name in ("open", "archive", "folder"):
            feature = "open"
        if name == "editor" and "viewer" not in component.features:
            return
        if feature not in component.features:
            return
        items.append(
            Command(
                group,
                name,
                label,
                (keys,) if isinstance(keys, str) else tuple(keys),
                lambda: fn(active()),
                lambda: available()
                and not (
                    ws is not None and component.zen and (group == "&Compare" or name == "live")
                )
                and (not active() or not active().saving or name == "back")
                and (enabled() if enabled else bool(active())),
                (lambda: bool(active() and checked(active()))) if checked else None,
                (lambda: state(active()) if active() else "") if state else None,
            )
        )

    def reading():
        return bool(active() and (ws is None or not component.diff))

    def source():
        return reading() and not editing() and active().widget is active().view

    def alone():
        return bool(active() and not ws.pair)

    def mode(doc, fn):
        error = fn(doc)
        if isinstance(error, str):
            app.toast(error, "warning")
        if ws is None:
            component.refresh_view()
        else:
            component.refresh()

    def language(doc):
        names = ["Automatic", "Plain text"] + list(syntax.languages())
        i = app.popup_list(2, 1, None, names)
        if i is not None:
            lang = ["auto", None, *names[2:]][i]
            doc.auto_language = lang == "auto"
            if pane().editor:
                pane().edit_renderer.set_syntax(doc, lang)
                if doc.state.mode == "markdown" and not markdown.recognized(doc):
                    component.set_mode("source")
                if pane().live and not markdown.recognized(doc):
                    component.set_mode("editor")
            else:
                mode(doc, lambda d: syntax.configure(d, lang))

    def edit_mode(doc):
        if not editing() and not doc.can_edit:
            from .renderers.editor import read_only_reason

            app.toast(read_only_reason(doc), "warning")
            return False
        return component.set_mode("source" if editing() else "editor")

    def hex_mode(doc):
        if editing():
            pane().return_editor = True
            return component.set_mode("hex")
        if doc.state.mode == "image":
            # The bytes of an SVG are a text: the next step is hex.
            return component.set_mode("source" if image_view.has_source(doc) else "hex")
        if doc.view.hex and getattr(pane(), "return_editor", False):
            pane().return_editor = False
            doc.view.set_hex(False)
            return component.set_mode("editor")
        if doc.state.mode == "hex" and doc.picture is not None and image_view.recognized(doc):
            return component.set_mode("image")
        mode(doc, hex_view.toggle)

    def toggle_live(doc):
        return component.set_mode("editor" if pane().live else "live")

    def search_action(name, fn, doc):
        if editing():
            edit_navigation.invoke(name, app, doc, pane().editor)
        else:
            fn(app, doc)
        return True

    def toggle(d, field):
        setattr(d.view, field, not getattr(d.view, field))

    def select_bytes(doc):
        answer = app.input_box("Highlight bytes", "Start and end (exclusive), blank clears")
        if answer is None:
            return
        if not answer.strip():
            doc.view.selection = None
            return
        try:
            start, end = (int(x, 0) for x in answer.split())
            if not 0 <= start < end <= doc.view.size:
                raise ValueError
        except ValueError:
            app.toast("Enter two positions inside the file", "warning")
            return
        doc.view.selection = (start, end)
        doc.view.goto_offset(start)

    def help_view(_):
        app.help_popup(
            [
                "Ctrl+O   Open a file          Ctrl+W   Close tab",
                "F9       Menu                 F10      Quit",
                "Ctrl+N   New buffer           F6       Edit / View",
                "F2       Save in editor, wrap in viewer",
                "Ctrl+S   Save                 Ctrl+Shift+S   Save As",
                "F4       Inspect bytes        Ctrl+H   Replace",
                "         of an SVG first its text, then its bytes",
                "p        Next picture mode    (blocks, braille, and sixel or",
                "         kitty where the terminal has it)",
                "+ - 0    Zoom a picture in, out, 100 % (it fits the window)",
                "Arrows   Move over a large picture, PgUp PgDn Home End by a window",
                "View     Live Markdown Preview, F8 switches narrow panes",
                "Editor   Tab indents, Ctrl+Tab changes tile",
                "Esc      Stop work or clear selection in the editor",
                "F7       Find text, re:pattern or hex:DE AD",
                "Shift+F7 / Alt+F7   Next / previous match",
                "Alt+F8   Go to line, 50%, @8000 or 0x1F00",
                "F11      Zen mode             Esc      Leave Zen",
                "View     Markdown preview, source or language",
                "Tabs     Switch files by name or click a tab",
                "Tile     Tab changes focus. Drag the divider.",
                "Diff     n/N jump hunks, m switches layout",
                "Esc      Cancel, leave comparison or close tab",
            ],
            title="Convu help",
        )

    f, v, s, c, t = "&File", "&View", "&Search", "&Compare", "&Tabs"
    if ws is not None:
        add(f, "new", "&New", lambda _: component.new(), "CTRL_N", lambda: True)
        add(
            f,
            "save",
            "&Save",
            lambda d: component.save(d),
            "CTRL_S",
            lambda: reading() and active().buffer is not None,
        )
        add(
            f,
            "save_as",
            "Save &As…",
            lambda d: component.save(d, save_as=True),
            "CTRL_SHIFT_S",
            lambda: reading() and active().buffer is not None,
        )
        add(
            c,
            "saved",
            "Compare with &saved",
            lambda d: component.compare_saved(),
            enabled=lambda: reading()
            and active().identity is not None
            and active().buffer is not None,
        )
        add(
            c,
            "refresh_diff",
            "&Refresh comparison",
            lambda d: component.refresh_compare(),
            enabled=lambda: bool(component.diff),
        )
        add(f, "open", "&Open…", lambda _: component.pick(), "CTRL_O", lambda: True)
        add(
            f, "folder", "Open in &folder…", lambda _: component.pick_folder(), enabled=lambda: True
        )
        add(f, "archive", "Open &archive…", lambda _: component.pick(True), enabled=lambda: True)
        add(
            f,
            "reload",
            "&Reload",
            component.reload,
            "F5",
            lambda: alone() and active().identity is not None,
        )
        add(f, "close", "&Close tab", lambda _: component.close_tab(), "CTRL_W")
        add(f, "back", "&Back", lambda _: component.back(), "F3")

        for name, label in [("tile", "&Tile"), ("diff", "&Difference")]:
            add(
                c,
                name,
                label,
                lambda _, name=name: component.choose_pair(name == "diff"),
                enabled=lambda: len(ws.docs) > 1,
            )
        add(
            c,
            "swap",
            "&Swap sides",
            lambda _: component.swap(),
            enabled=lambda: bool(ws.pair and ws.pair[0] is not ws.pair[1]),
        )
        add(
            c,
            "switch",
            "&Unified / split",
            lambda _: component.diff.switch(),
            "m",
            lambda: bool(component.diff),
        )
        add(
            c,
            "forward",
            "&Next hunk",
            lambda _: component.diff.jump(1),
            "n",
            lambda: bool(component.diff),
        )
        add(
            c,
            "reverse",
            "&Previous hunk",
            lambda _: component.diff.jump(-1),
            "N",
            lambda: bool(component.diff),
        )
        add(
            c,
            "unpair",
            "&Return to tabs",
            lambda _: component.unpair(),
            enabled=lambda: bool(ws.pair),
        )
        add(t, "tabs", "&Switch to…", lambda _: component.switcher(), "CTRL_T")
        add(
            t,
            "left",
            "&Previous tab",
            lambda d: component.select(ws.docs.index(d) - 1),
            "CTRL_PGUP",
        )
        add(t, "right", "&Next tab", lambda d: component.select(ws.docs.index(d) + 1), "CTRL_PGDN")
        add("&Help", "help", "&Keyboard guide", help_view, "F1", lambda: True)
    add(v, "editor", "&Edit / View", edit_mode, "F6", reading, lambda d: editing())
    add(
        v,
        "live",
        "&Live Markdown Preview",
        toggle_live,
        enabled=lambda: reading() and active().can_edit and markdown.recognized(active()),
        checked=lambda d: bool(pane().live),
    )
    add(
        v,
        "narrow",
        "Switch preview &pane",
        lambda d: pane().live.toggle_narrow(),
        "F8",
        lambda: editing() and pane().live is not None and pane().live.split.narrow,
    )
    for name, label in [
        ("undo", "&Undo"),
        ("redo", "&Redo"),
        ("cut", "Cu&t"),
        ("copy", "&Copy"),
        ("paste", "&Paste"),
        ("select_all", "Select &all"),
    ]:
        add(
            "&Edit",
            name,
            label,
            lambda d, name=name: getattr(pane().editor, name)(),
            enabled=editing,
        )
    for name, label, key in [
        ("replace", "&Replace…", "CTRL_H"),
        ("replace_all", "Replace a&ll…", ()),
    ]:
        add("&Edit", name, label, lambda d, name=name: search_action(name, None, d), key, editing)
    add(f, "info", "&Properties", component.host.properties)
    add(
        v,
        "preview",
        "&Markdown preview",
        lambda d: component.set_mode("markdown"),
        enabled=lambda: reading() and markdown.recognized(active()),
        checked=lambda d: d.state.mode == "markdown",
    )
    add(
        v,
        "image",
        "Pic&ture",
        lambda d: component.set_mode("image"),
        enabled=lambda: reading() and image_view.recognized(active()),
        checked=lambda d: d.state.mode == "image",
    )

    def picture():
        return (
            reading()
            and active().state.mode == "image"
            and active().picture is not None
            and pane().images.mode is None
        )

    add(
        v,
        "picture_mode",
        "Picture m&ode",
        lambda d: pane().next_picture_mode(),
        "p",
        picture,
        state=lambda d: image_view.MODES[d.picture.choice] if d.picture is not None else "",
    )
    for name, label in [("sixel", "Picture in si&xel"), ("kitty", "Picture in &kitty")]:
        add(
            v,
            "picture_" + name,
            label,
            lambda d, name=name: pane().set_picture_mode(name),
            enabled=lambda name=name: picture() and name in image_view.offered(app),
            checked=lambda d, name=name: d.picture is not None and d.picture.choice == name,
        )
    for name, label, step, keys in [
        ("zoom_in", "Zoom &in", 1, ("+", "=")),
        ("zoom_out", "Zoom o&ut", -1, "-"),
        ("zoom_fit", "Zoom &100 %", 0, "0"),
    ]:
        add(v, name, label, lambda d, step=step: pane().zoom_picture(step), keys, picture)
    # No menu has these: a group that register() does not name.
    for name, label, key in [
        ("pan_up", "Picture: up", "UP"),
        ("pan_down", "Picture: down", "DOWN"),
        ("pan_left", "Picture: left", "LEFT"),
        ("pan_right", "Picture: right", "RIGHT"),
        ("pan_page_up", "Picture: a window up", "PGUP"),
        ("pan_page_down", "Picture: a window down", "PGDN"),
        ("pan_page_left", "Picture: a window to the left", "HOME"),
        ("pan_page_right", "Picture: a window to the right", "END"),
    ]:
        add(
            "Picture",
            name,
            label,
            lambda d, key=key: pane().pan_picture(*image_view.PAN_KEYS[key]),
            key,
            lambda: picture() and active().picture.can_pan(),
        )
    add(v, "source", "&Source", lambda d: component.set_mode("source"), enabled=reading)
    add(v, "language", "&Language…", language, enabled=reading)
    add(
        v,
        "hex",
        "&Hex",
        hex_mode,
        ["F4", "h"],
        reading,
        lambda d: d.view.hex and d.state.mode != "image",
    )
    add(
        v,
        "wrap",
        "&Wrap",
        lambda d: d.view.set_wrap(not d.view.wrap),
        ["F2", "w"],
        source,
        lambda d: d.view.wrap,
    )
    add(v, "encoding", "&Encoding", lambda d: d.view.cycle_encoding(), "F8", source)
    add(
        v,
        "follow",
        "&Follow end",
        lambda d: d.view.set_follow(not d.view.follow),
        "f",
        lambda: source() and active().buffer is None,
        lambda d: d.view.follow,
    )
    add(
        v,
        "numbers",
        "Line &numbers",
        lambda d: toggle(d, "line_numbers"),
        enabled=source,
        checked=lambda d: d.view.line_numbers,
    )
    add(
        v,
        "spaces",
        "Show s&paces",
        lambda d: toggle(d, "show_whitespace"),
        enabled=source,
        checked=lambda d: d.view.show_whitespace,
    )
    add(v, "range", "Highlight &bytes…", select_bytes, enabled=source)

    for name, label, fn, keys in [
        ("find", "&Find…", nav.find, ["F7", "/", "CTRL_F"]),
        ("next", "&Next", nav.repeat, ["SHIFT_F7", "n"]),
        ("previous", "&Previous", lambda a, d: nav.repeat(a, d, True), ["ALT_F7", "N"]),
        ("case", "&Ignore case", nav.toggle_case, ()),
        ("goto", "&Go to…", nav.goto, ["ALT_F8", "g"]),
        ("mark", "Set &bookmark", nav.bookmark, "CTRL_B"),
        ("marks", "B&ookmarks…", nav.bookmarks, ()),
        ("outline", "O&utline…", nav.outline, ()),
    ]:
        add(
            s,
            name,
            label,
            lambda d, fn=fn, name=name: search_action(name, fn, d),
            keys,
            reading,
            (lambda d: d.state.ignore_case) if name == "case" else None,
        )
    return tuple(items)


def menus(app):
    result = [(app.SYSTEM_MENU_LABEL, app.system_menu_items())]
    for title, ids in app.groups.items():
        result.append((title if app.cols >= 58 else title[:2], action_items(app, ids)))
    return result
