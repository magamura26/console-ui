"""
forms.py — form-building widgets layered on the base control set: a typed,
labelled field row one row tall, a help pane that follows focus, and a
scrolling status log.

None of the base framework files are modified — these are ordinary Widget
subclasses composed from TextInput / Checkbox / Select and the Screen drawing
API.

Design note — "help follows focus" with no focus events: the framework has no
on_focus hook, but every widget's draw() runs on every repaint. HelpPane simply
calls app.focused() at draw time and renders help for whatever is focused now.
Add the HelpPane after the form rows so it always sees the settled focus.
"""

from . import _lazy
from . import i18n
from .actions import widget_action
from .screen import BOLD, Screen, display_width, segments
from .themes import PARTS, kind_part, part_origin
from .widgets import Widget, Checkbox, Select, TextInput, _nav, paint, register


@register
class FieldRow(Widget):
    """A labelled, typed input row: label on the left, a control on the right.

    spec keys:
        kind         "text" | "secret" | "int" | "path" | "bool" | "enum"
        choices      tuple of options (enum only)
        placeholder  placeholder text (text-like kinds)

    Reads back as a normalized string via the .value property regardless of the
    underlying control type.

    Errors (density rule 8: no fixed error rows)
    --------------------------------------------
    ``h`` is **1**, valid or not: no row is reserved for an error that is
    usually absent. ``set_error(msg)`` instead

    * draws a ``✗`` marker in the control's right-edge cell,
    * publishes the message through ``status_hint`` / ``status_role``, which
      ``App._draw_status`` shows in the status bar while this row is focused,
    * and stores it on ``tooltip`` (restoring whatever tooltip the row had
      when the error clears) for the hover/tooltip display.
    """

    kind = "field"
    stretch = "w"
    ERROR_MARK = "✗"
    # the validation state moves nothing (see ``Widget._layout_ignore``)
    _layout_ignore = frozenset(("error", "status_hint", "status_role", "tooltip",
                                "_saved_tooltip", "help", "name"))

    PROPS = Widget.PROPS + (
        ("field_id", "str", "", "Key this row reads/writes in the page's data."),
        ("label", "str", "", "Caption drawn on the left."),
        ("spec", "dict", None, "kind / choices / placeholder — see the class doc."),
        ("value", "str", "", "Initial value, normalised through the control."),
        ("label_w", "int", 26, "Columns reserved for the label."),
        ("control_w", "int", 32, "Columns reserved for the control."),
    )

    def __init__(self, x, y, field_id, label, spec, value="",
                 label_w=26, control_w=32):
        super().__init__(x, y, label_w + control_w, 1)
        self.field_id = field_id
        self.label = label
        self.spec = dict(spec or {})
        self.label_w = label_w
        self.control_w = control_w
        self.error = ""
        # Read by App._draw_status: per-widget status-bar text that wins over
        # the per-kind HINTS entry. None while the row is valid.
        self.status_hint = None
        self.status_role = "danger"
        self._saved_tooltip = None
        self.control = self._make_control(value)

    def _make_control(self, value):
        cx, cy = self.x + self.label_w, self.y
        ckind = self.spec.get("kind", "text")
        if ckind == "bool":
            checked = str(value).strip().lower() in ("1", "true", "yes", "on")
            return Checkbox(cx, cy, "", checked=checked)
        if ckind == "enum":
            choices = list(self.spec.get("choices") or [""])
            sel = choices.index(value) if value in choices else 0
            return Select(cx, cy, choices, sel=sel, w=self.control_w)
        masked = ckind == "secret"
        return TextInput(cx, cy, w=self.control_w, value=str(value),
                         placeholder=self.spec.get("placeholder", ""),
                         masked=masked)

    # ---- value access -------------------------------------------------------
    @property
    def value(self):
        c = self.control
        if isinstance(c, Checkbox):
            return "true" if c.checked else "false"
        if isinstance(c, Select):
            return c.options[c.sel]
        return c.value

    @value.setter
    def value(self, v):
        c = self.control
        if isinstance(c, Checkbox):
            c.checked = str(v).strip().lower() in ("1", "true", "yes", "on")
        elif isinstance(c, Select):
            if v in c.options:
                c.sel = c.options.index(v)
        else:
            c.value = str(v)
            c.caret = len(c.value)

    def set_error(self, msg):
        """Flag (or, with a falsy ``msg``, clear) a validation error. Costs no
        rows: marker in place, text in the status bar and the tooltip."""
        msg = msg or ""
        if msg and not self.error:
            self._saved_tooltip = self.tooltip
        self.error = msg
        if msg:
            self.status_hint = self.ERROR_MARK + " " + msg
            self.tooltip = msg
        else:
            self.status_hint = None
            self.tooltip = self._saved_tooltip
            self._saved_tooltip = None

    def clear_error(self):
        self.set_error("")

    # ---- widget protocol ----------------------------------------------------
    @property
    def min_wh(self):
        """The label column and the two edge cells of a text control."""
        return self.label_w + 2, 1

    def _sync(self):
        """Keep the control where the row is: right of the label column, on
        the row's line, and as wide as the row leaves it when it is a
        control that can be widened (a text field, a dropdown; not a
        checkbox). ``control_w`` follows."""
        c = self.control
        c.x, c.y = self.x + self.label_w, self.y
        if getattr(c, "stretch", "none") in ("w", "both"):
            self.control_w = c.w = max(1, self.w - self.label_w)

    def placed(self, dx, dy):
        """Moved or resized by a layout (``widgets.place``)."""
        self._sync()

    def draw(self, scr, t, app, focused):
        self._sync()
        lf = "accent" if focused else "label"
        marker = "▸ " if focused else "  "
        scr.text(self.x, self.y, marker, "accent" if focused else "winBg", "winBg")
        scr.text(self.x + 2, self.y, self.label, lf, "winBg",
                 BOLD if focused else 0, clip=self.label_w - 3, ellipsis=True)
        paint(self.control, scr, t, app, focused)
        if self.error:
            # bg=None keeps whatever the control painted in that cell, so the
            # marker sits on the field's own background in every control kind.
            scr.put(self.control.x + self.control.w - 1, self.y,
                    self.ERROR_MARK, "danger", None, BOLD)

    def on_key(self, key, app):
        return self.control.on_key(key, app)

    def on_click(self, app, lx, ly, btn=0):
        # Forward clicks that land on the control region to the control.
        self.control.on_click(app, lx - self.label_w, ly)

    def on_drag(self, app, lx, ly):
        self.control.on_drag(app, lx - self.label_w, ly)


@register
class HelpPane(Widget):
    """Non-focusable boxed pane that renders help for the currently focused
    widget. `provider(focused_widget) -> list[str]` is called every draw."""

    kind = "help"
    stretch = "both"
    min_wh = (3, 3)

    PROPS = Widget.PROPS + (
        ("provider", "callable", None, "provider(focused_widget) -> list[str], every draw."),
        ("title", "str", None, "Caption on the top border; None = the i18n help.title."),
    )

    def __init__(self, x, y, w, h, provider, title=None):
        super().__init__(x, y, w, h, focusable=False)
        self.provider = provider
        self.title = i18n.t("help.title") if title is None else title

    def draw(self, scr, t, app, focused):
        self.draw_frame(scr, self.title, "border", "winBg", "single")
        dx, dy, cw, ch = self.frame_inset()
        # One padding column inside the frame in every mode (the box mode's
        # historical text column is x + 2 = border + pad).
        tx, ty = self.x + dx + 1, self.y + dy
        inner_w, inner_h = max(0, cw - 2), ch
        foc = app.focused() if app is not None else None
        try:
            lines = self.provider(foc) or []
        except Exception:  # noqa: BLE001  — help must never crash the paint loop
            lines = []
        row = 0
        for ln in lines:
            if row >= inner_h:
                break
            for chunk in _wrap(str(ln), inner_w):
                if row >= inner_h:
                    break
                scr.text(tx, ty + row, chunk, "textDim", "winBg",
                         clip=inner_w, ellipsis=True)
                row += 1


def _is_focusable(w, app):
    return bool(w.focusable)


@register
class StatusLog(Widget):
    """Scrolling, color-coded activity log. append(role, text) adds lines;
    the view auto-scrolls to the tail. Roles: info / ok / success / warn /
    warning / error / danger. The theme parts ``log.info``, ``log.success``,
    ``log.warning`` and ``log.danger`` colour the lines of a level: ``fg`` the
    text, ``bg`` the whole row. A line of another role has the part ``log``."""

    kind = "statuslog"
    PART = "log"
    stretch = "both"
    min_wh = (3, 3)

    PROPS = Widget.PROPS + (
        ("title", "str", "Activity", "Caption on the top border."),
    )

    # The role of a line -> its kind (``themes.KINDS``).
    _KIND = {
        "info": "info", "ok": "success", "success": "success",
        "warn": "warning", "warning": "warning", "error": "danger",
        "danger": "danger",
    }

    def __init__(self, x, y, w, h, title="Activity", focusable=False):
        super().__init__(x, y, w, h, focusable=focusable)
        self.title = title
        self.lines = []          # list of (role, text)
        self.top = 0
        # Wrapped-row cache: (rows, source list, lines wrapped, width).
        self._rows_cache = ([], self.lines, 0, None)

    def _vis(self):
        return self.frame_inset()[3]

    def _inner_w(self):
        return self.frame_inset()[2]

    def _rows(self):
        """Flatten self.lines into visual (role, segment) rows, word-wrapping
        each stored message to the widget's current inner width. *top* and
        on_key() scrolling both operate on this visual-row list — not on
        self.lines directly — so a long message that wraps to N rows counts
        as N rows of scroll, never collapsing to one.

        Incremental: rows are cached per source line, so a draw costs nothing
        and an append wraps only the new lines. The cache is rebuilt when the
        inner width changes or ``self.lines`` was replaced or shortened
        (edits in place that keep the length are not detected)."""
        iw = self._inner_w()
        rows, src, done, w = self._rows_cache
        lines = self.lines
        if src is not lines or w != iw or done > len(lines):
            rows, done = [], 0
        for role, text in lines[done:]:
            for seg in _wrap(text, iw):
                rows.append((role, seg))
        self._rows_cache = (rows, lines, len(lines), iw)
        return rows

    def append(self, role, text):
        parts = str(text).splitlines() or [""]
        for ln in parts:
            self.lines.append((role, ln))
        self.invalidate()               # ``lines`` changed in place
        self.top = max(0, len(self._rows()) - self._vis())

    def clear(self):
        self.lines = []
        self.top = 0

    def _line_colours(self, t, role):
        """``(fg, bg)`` of a line of ``role`` under the palette ``t``."""
        name = self.part or self.PART
        (fg, origin), (bg, _origin) = (part_origin(t, name, slot) for slot in ("fg", "bg"))
        if role not in self._KIND:
            return fg, bg
        # What the theme sets for the level, then what it sets for this log's
        # part, then the level's role on the background of the log around it.
        # (For a log with a part of its own, that part is the template.)
        level = kind_part("log", self._KIND[role])
        if origin == "default":
            fg = PARTS[level]["fg"]
        mine, whence = part_origin(t, level, "fg")
        if whence == "theme":
            fg = mine
        mine, whence = part_origin(t, level, "bg")
        if whence == "theme":
            bg = mine
        return fg, bg

    def draw(self, scr, t, app, focused):
        p = self._part
        bg = p(t, "bg")
        br = p(t, "borderFocus" if focused else "border")
        self.draw_frame(scr, self.title, br, bg, "single", p(t, "title"))
        dx, dy, cw, _ = self.frame_inset()
        vis, iw = self._vis(), max(cw, 0)
        rows = self._rows()
        colours = {}
        for r in range(vis):
            idx = self.top + r
            if idx < 0:
                continue
            if idx >= len(rows):
                break
            role, text = rows[idx]
            if role not in colours:
                colours[role] = self._line_colours(t, role)
            fg, line_bg = colours[role]
            if line_bg != bg:
                scr.fill(self.x + dx, self.y + dy + r, iw, 1, " ", fg, line_bg)
            scr.text(self.x + dx, self.y + dy + r, text, fg, line_bg,
                     clip=iw, ellipsis=True)

    def _scroll(self, key):
        vis, n = self._vis(), len(self._rows())
        self.top = _nav(key, self.top, max(0, n - vis) + 1, vis)
        return True

    @widget_action("list.down", keys=("DOWN",), label="@act.list.down",
                   enabled=_is_focusable)
    def act_down(self, app):
        return self._scroll("DOWN")

    @widget_action("list.up", keys=("UP",), label="@act.list.up",
                   enabled=_is_focusable)
    def act_up(self, app):
        return self._scroll("UP")

    @widget_action("list.home", keys=("HOME",), label="@act.list.home",
                   enabled=_is_focusable)
    def act_home(self, app):
        return self._scroll("HOME")

    @widget_action("list.end", keys=("END",), label="@act.list.end",
                   enabled=_is_focusable)
    def act_end(self, app):
        return self._scroll("END")

    def on_key(self, key, app):
        if not self.focusable:
            return False
        return self.run_key_action(key, app)


@register
class LogPanel(StatusLog):
    """A ``StatusLog`` for live logs: bounded, follows the tail only while
    the view is at the tail, and fed by a ``logging.Handler``.

    ``max_lines`` bounds the stored messages; the oldest are dropped in
    batches (once a quarter over the cap) so a busy logger does not re-wrap
    the history on every record. Scrolling up with UP / HOME freezes the view;
    END (or scrolling back to the bottom) resumes following.

    ``handler(app)`` returns a ``logging.Handler`` that hands each record to
    ``app.post(panel.append, ...)``, so any thread may log into the panel.
    Without ``app`` the record is appended directly (loop thread only)."""

    kind = "logpanel"

    PROPS = StatusLog.PROPS + (
        ("max_lines", "int", 1000, "Stored messages before the oldest are dropped."),
    )

    # logging.CRITICAL, ERROR, WARNING (the ``logging`` module loads on demand)
    LEVEL_ROLE = ((50, "danger"), (40, "error"), (30, "warn"))

    def __init__(self, x, y, w, h, title="Log", max_lines=1000, focusable=True):
        super().__init__(x, y, w, h, title=title, focusable=focusable)
        self.max_lines = max(1, int(max_lines))

    def append(self, role, text):
        vis = self._vis()
        at_tail = self.top >= max(0, len(self._rows()) - vis)
        for ln in str(text).splitlines() or [""]:
            self.lines.append((role, ln))
        self.invalidate()               # ``lines`` changed in place
        if len(self.lines) > self.max_lines + self.max_lines // 4:
            self.lines = self.lines[-self.max_lines:]
        if at_tail:
            self.top = max(0, len(self._rows()) - vis)
        else:
            self.top = min(self.top, max(0, len(self._rows()) - vis))

    def handler(self, app=None, level=0, fmt=None):
        """A ``logging.Handler`` that feeds this panel (see class docs)."""
        return _panel_handler_class()(self, app, level, fmt)

    @classmethod
    def role_for(cls, levelno):
        """``StatusLog`` role for a ``logging`` level number."""
        for lv, role in cls.LEVEL_ROLE:
            if levelno >= lv:
                return role
        return "info"


def _panel_handler_class():
    """Build ``PanelHandler`` (a ``logging.Handler`` subclass) on first use, so
    that importing this module does not import ``logging``."""
    g = globals()
    cls = g.get("PanelHandler")
    if cls is not None:
        return cls
    import logging

    class PanelHandler(logging.Handler):
        """``logging.Handler`` that appends formatted records to a ``LogPanel``,
        through ``app.post`` when an app is given."""

        def __init__(self, panel, app=None, level=logging.NOTSET, fmt=None):
            super().__init__(level)
            self.panel, self.app = panel, app
            self.setFormatter(logging.Formatter(
                fmt or "%(asctime)s %(levelname)-7s %(name)s: %(message)s", "%H:%M:%S"))

        def emit(self, record):
            try:
                role = LogPanel.role_for(record.levelno)
                text = self.format(record)
                if self.app is not None:
                    self.app.post(self.panel.append, role, text)
                else:
                    self.panel.append(role, text)
            except Exception:  # noqa: BLE001
                self.handleError(record)

    PanelHandler.__module__ = __name__
    g["PanelHandler"] = PanelHandler
    return PanelHandler


def _wrap(s, width):
    """Greedy word wrap to *width* display columns; always yields at least one
    (possibly empty) line so blank help lines are preserved.

    Measured with ``Screen.display_width`` and broken with ``Screen.fit``, so a
    wide (CJK / fullwidth) glyph counts as the two cells it occupies and is
    never split across the limit. Identical to the old ``len()`` arithmetic for
    single-width text."""
    if width <= 0:
        return [s]
    words = s.split(" ")
    lines, cur, cur_w = [], "", 0     # cur_w tracks display_width(cur)
    for w in words:
        ww = display_width(w)
        if not cur:
            cur, cur_w = w, ww
        elif cur_w + 1 + ww <= width:
            cur += " " + w
            cur_w += 1 + ww
        else:
            lines.append(cur)
            cur, cur_w = w, ww
    lines.append(cur)
    # Hard-break any single tokens longer than width, in one pass over the
    # token: measuring what is left after every cut made a long word
    # quadratic.
    out = []
    for ln in lines:
        if ln.isascii():
            out.extend(ln[k:k + width] for k in range(0, len(ln), width) or (0,))
            continue
        if display_width(ln) <= width:
            out.append(ln)
            continue
        pos = start = used = 0                # character offsets, columns used
        for text, cw in segments(ln):
            if used + cw > width:
                if pos > start:
                    out.append(ln[start:pos])
                    start, used = pos, 0
                if cw > width:                # pathological: 1-cell width, wide glyph
                    break
            used += cw
            pos += len(text)
        out.append(ln[start:])
    return out


# ``PanelHandler`` and ``logging`` resolve on first access.
_lazy.install(globals(), {"logging": ("logging", None),
                          "PanelHandler": lambda: _panel_handler_class()})
