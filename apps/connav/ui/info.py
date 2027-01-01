"""The info panel (Ctrl+L): the drive, the folder and the selection of the
active panel, in the place of the passive one."""
from console_ui import i18n
from console_ui.screen import BOLD, display_width
from console_ui.widgets import Widget
from console_ui.widgets_files import ROLES

from .. import text
from ..core import places
from . import sizes
from .fit import cut_left

__all__ = ["InfoPanel"]


class InfoPanel(Widget):
    """Describes ``app.pane``. The values are what the engine knows without
    waiting: the sizes of the drives come with its "roots" event, the counts
    with the listing."""

    kind = "connav_info"
    stretch = "both"

    def __init__(self, app):
        super().__init__(0, 0, 20, 8, focusable=False, frame="none")
        self.app = app

    def rows(self):
        """``[(label, value) or None, ...]``: the lines, None for a rule."""
        t = text.t
        app, pane = self.app, self.app.pane
        if pane is None:
            return []
        out = [(t("info.folder"), pane.path_text())]
        root = places.root_of(app.core, pane.location, app.drives())
        if root is not None:
            _at, label, kind, fstype, total, free = root
            out.append((t("info.drive"), text.shown(root[0])))
            if label:
                out.append((t("info.label"), text.shown(label)))
            out.append((t("info.kind"), t("root." + kind) + (
                "  " + text.shown(fstype) if fstype else "")))
            out.append((t("info.total"), self._size(total)))
            out.append((t("info.free"), self._size(free)))
        out.append(None)
        if not pane.held:
            files, folders, size = pane.source.totals()
            out.append((t("info.files"), i18n.fmt_number(files)))
            out.append((t("info.folders"), i18n.fmt_number(folders)))
            out.append((t("info.size"), self._size(size)))
        out.append(None)
        count = pane.list.selected_count()
        out.append((t("info.selected"), i18n.fmt_number(count)))
        if count:
            size, left = pane.list.selected_size()
            said = self._size(size if size or not left else None)
            out.append((t("info.selected_size"),
                        t("size.part", size=said) if size and left else said))
        return out

    @staticmethod
    def _size(n):
        return text.t("info.unknown") if n is None else sizes.said(n)

    def draw(self, scr, t, app, focused):
        x, y, w, h = self.x, self.y, self.w, self.h
        if w < 4 or h < 3:
            return
        bg, frame = ROLES["bg"], ROLES["frame"]
        scr.box(x, y, w, h, frame, bg, "double")
        scr.text_center(x, y, w, " %s " % text.t("info.title"), ROLES["title"], bg, BOLD, clip=w - 2)
        rows = self.rows()
        room = max([display_width(r[0]) for r in rows if r] or [0]) + 2
        for i, row in enumerate(rows[:h - 2]):
            at = y + 1 + i
            if row is None:
                scr.text(x, at, "\u255f" + "\u2500" * (w - 2) + "\u2562", frame, bg)
                continue
            scr.text(x + 1, at, row[0], ROLES["header"], bg, clip=w - 2)
            value = max(0, w - 2 - room)
            scr.text(x + 1 + room, at, cut_left(row[1], value), "text", bg, clip=value)
