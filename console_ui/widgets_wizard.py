"""
widgets_wizard.py — step bar and multi-step wizard.

``Stepper``  a one-row step bar: numbered steps in three states (done /
             current / upcoming). Usable alone; with ``clickable=True`` a click
             on a *done* step selects it.
``Wizard``   a boxed container that shows one step at a time under a
             ``Stepper``, with Back / Next (Finish on the last step) / Cancel
             buttons, per-step validation and a ``data`` dict collected from
             the steps.

Steps
-----
``steps`` is a list of ``(title, content)`` or ``(title, content, validate)``
(a bare string is a step whose content is an empty label)::

    Wizard(0, 0, 60, 16,
           [("Account", build_account),              # callable(wizard) -> widget
            ("Profile", profile_panel, check_profile),
            ("Done",    summary_label)],
           title="Setup", on_finish=lambda data, app: save(data))

* ``content`` is a widget, or a ``callable(wizard) -> widget`` that is called
  the first time the step is shown (so a later step can read ``wizard.data``
  of the earlier ones). The widget is built **once** and kept: going Back and
  forward again shows the same widget with the values the user typed.
* The wizard owns the position of its step widget: it is moved to the body
  rect and, when its ``stretch`` allows, sized to it. Build it anywhere.
* ``validate(wizard) -> None | str``: called when Next / Finish is pressed
  with the step's values already merged into ``wizard.data``. A string refuses
  the step change and is shown (``danger`` colour) on the row above the
  buttons; ``None`` lets it through. Going Back never validates.

Collected data (the rule)
-------------------------
When a step is left (Next, Back, Finish) and just before it is validated,
``Wizard.collect(i)`` merges that step's values into ``wizard.data``:

1. the step widget has a callable ``collect()``: a returned ``dict`` is merged
   key by key; any other non-None value is stored under ``widget.name`` (or
   the step title when it has no name); ``None`` adds nothing;
2. otherwise the step widget and everything below it (through ``children()``)
   is walked and every widget with a non-empty ``name`` contributes
   ``data[name] = widget.value`` (``checked`` for a ``Checkbox``, ``sel`` for
   a ``RadioGroup``-like widget, in that order of preference).

So naming the controls (``TextInput(..., name="email")``) is enough. Values
stay in ``data`` when the user goes Back; they are refreshed when the step is
left again.

Callbacks: ``on_finish(data, app)`` (a copy of ``data``) and
``on_cancel(app)``. ``Wizard.finished`` / ``Wizard.cancelled`` record how it
ended.

Keys
----
The wizard declares ``wizard.next`` (``Ctrl+PgDn`` / ``Alt+N`` / ``Alt+Right``:
next, Finish on the last step), ``wizard.back`` (``Ctrl+PgUp`` / ``Alt+B`` /
``Alt+Left``) and ``wizard.cancel`` (no key) as widget actions. They are reached
through the app's key bubbling: a key the focused control inside the wizard did
not take goes to the actions of its parents, the wizard among them. Rebind them
like any action (``app.keymap.bind("wizard.next", "F8")``).
(``Ctrl+PgUp/PgDn`` are only reported by the Windows console.)

``ChangeTracker`` (group E) is not used; a host may watch ``wizard.data``.
"""
from . import widgets as _widgets
from .actions import widget_action
from .screen import BOLD, Screen, display_width
from .widgets import Button, Label, Widget, paint, place, register
from .widgets_layout import _Container, _can_stretch, _focus, _inside, _shown

__all__ = ["Stepper", "Wizard"]

_COLLECT_ATTRS = ("value", "checked", "sel")


# ---------------------------------------------------------------------------
@register
class Stepper(Widget):
    """One-row step bar.

        ✓ Account › 2 Profile › 3 Done

    ``current`` is highlighted, steps before it show ``✓`` (done), the rest
    are dim. When the row is too narrow the steps other than the current one
    shrink to their marker (``✓`` / the number), then the row is clipped.
    ``clickable=True`` lets a click on a done step call ``select(i)``: that
    sets ``current`` and fires ``on_select(i, app)``. Not a focus stop.
    """

    kind = "stepper"
    PART = "stepper"
    stretch = "w"
    min_wh = (1, 1)

    PROPS = Widget.PROPS + (
        ("steps", "list[str]", (), "Step titles, left to right."),
        ("current", "int", 0, "Index of the current step."),
        ("clickable", "bool", False, "A click on a done step selects it."),
        ("on_select", "callable", None, "on_select(index, app) after a click selected a step."),
    )

    def __init__(self, x, y, w=1, steps=None, current=0, clickable=False,
                 on_select=None):
        super().__init__(x, y, w, 1, focusable=False, frame="none")
        self.steps = [str(s) for s in (steps or ())]
        self.current = max(0, min(int(current), max(0, len(self.steps) - 1)))
        self.clickable = bool(clickable)
        self.on_select = on_select

    # -- geometry ----------------------------------------------------------
    def _marker(self, i):
        return "✓" if i < self.current else str(i + 1)

    def spans(self):
        """``[(x0, x1, index, label, state)]``, ``x1`` exclusive, ``state``
        ``"done"`` / ``"current"`` / ``"todo"``. Labels carry one space of
        padding each side; separators sit in the column between neighbours."""
        n = len(self.steps)
        if not n:
            return []

        def labels(compact):
            out = []
            for i, title in enumerate(self.steps):
                if compact and i != self.current:
                    out.append(" %s " % self._marker(i))
                else:
                    out.append(" %s %s " % (self._marker(i), title))
            return out

        labs = labels(False)
        if sum(display_width(s) for s in labs) + n - 1 > self.w:
            labs = labels(True)
        out, cx, end = [], self.x, self.x + self.w
        for i, lab in enumerate(labs):
            if i:
                cx += 1
            if cx >= end:
                break
            width = min(display_width(lab), end - cx)
            state = "done" if i < self.current else ("current" if i == self.current else "todo")
            out.append((cx, cx + width, i, lab, state))
            cx += width
        return out

    # -- drawing -----------------------------------------------------------
    def draw(self, scr, t, app, focused):
        p = self._part
        row_bg, dim = p(t, "bg"), p(t, "dim")
        scr.fill(self.x, self.y, self.w, 1, " ", "text", row_bg, 0)
        first = True
        for x0, x1, i, lab, state in self.spans():
            if not first:
                scr.put(x0 - 1, self.y, "›", dim, row_bg)
            first = False
            if state == "current":
                fg, bg, at = p(t, "activeFg"), p(t, "activeBg"), BOLD
            elif state == "done":
                fg, bg, at = p(t, "done"), row_bg, 0
            else:
                fg, bg, at = dim, row_bg, 0
            scr.text(x0, self.y, lab, fg, bg, at, clip=x1 - x0, ellipsis=True)

    # -- input -------------------------------------------------------------
    def select(self, i, app=None):
        """Select the done step ``i``. Returns True when ``current`` moved."""
        if not self.clickable or not (0 <= i < self.current):
            return False
        self.current = i
        if self.on_select:
            self.on_select(i, app)
        self.emit("selected", app, value=i)
        return True

    def on_click(self, app, lx, ly, btn=0):
        if not self.clickable or ly != 0:
            return
        ax = self.x + lx
        for x0, x1, i, _lab, state in self.spans():
            if x0 <= ax < x1:
                if state == "done":
                    self.select(i, app)
                return


# ---------------------------------------------------------------------------
class _Step:
    __slots__ = ("title", "content", "validate", "widget")

    def __init__(self, title, content, validate):
        self.title, self.content, self.validate = title, content, validate
        self.widget = content if isinstance(content, Widget) else None


def _norm_step(s):
    if isinstance(s, _Step):
        return s
    if isinstance(s, str):
        return _Step(s, None, None)
    t = tuple(s)
    return _Step(str(t[0]), t[1] if len(t) > 1 else None,
                 t[2] if len(t) > 2 else None)


def _kids(w):
    hook = getattr(type(w), "children", None)
    return tuple(hook(w) or ()) if callable(hook) else ()


@register
class Wizard(_Container):
    """Multi-step container, see the module docstring.

    Layout inside the box (``h`` >= 7): border + title, the step bar, a
    divider, the body (``h - 6`` rows), an error row, the button row, border.
    Cancel sits at the left of the button row, Back and Next / Finish at the
    right.
    """

    kind = "wizard"
    PART = "panel"
    stretch = "both"
    min_wh = (24, 7)
    focus_self = False

    PROPS = Widget.PROPS + (
        ("steps", "widgets", (), "[(title, widget | callable, validate), …]"),
        ("title", "str", "", "Caption on the frame line."),
        ("on_finish", "callable", None, "on_finish(data, app) when Finish passes validation."),
        ("on_cancel", "callable", None, "on_cancel(app) when Cancel is pressed."),
    )

    _layout_ignore = _Container._layout_ignore | frozenset(
        ("error", "data", "finished", "cancelled"))

    def __init__(self, x, y, w, h, steps=None, title=None, on_finish=None,
                 on_cancel=None):
        super().__init__(x, y, max(2, w), max(2, h))
        self._steps = [_norm_step(s) for s in (steps or ())]
        self.title = title
        self.on_finish, self.on_cancel = on_finish, on_cancel
        self.index = 0
        self.data = {}
        self.error = ""
        self.finished = False
        self.cancelled = False
        self.stepper = Stepper(x + 1, y + 1, max(1, w - 2),
                               [s.title for s in self._steps], 0, clickable=True,
                               on_select=self._stepper_pick)
        self.back_btn = Button(0, 0, "&Back", on_activate=self.back, style="brackets")
        self.next_btn = Button(0, 0, "&Next", "primary", on_activate=self.next,
                               style="brackets")
        self.finish_btn = Button(0, 0, "&Finish", "primary", on_activate=self.next,
                                 style="brackets")
        self.cancel_btn = Button(0, 0, "Cancel", on_activate=self.cancel,
                                 style="brackets")
        self._relayout()
        self._build(self.index)

    # -- spec ----------------------------------------------------------------
    @property
    def steps(self):
        """``[(title, content, validate)]``: ``content`` is the built widget
        once a step was shown, else what was passed in."""
        return [(s.title, s.widget if s.widget is not None else s.content, s.validate)
                for s in self._steps]

    def _spec_value(self, pname, ptype, value):
        if pname == "steps":
            return True, [{"title": t, "widget": c.to_spec() if isinstance(c, Widget) else None}
                          for t, c, _v in value]
        return super()._spec_value(pname, ptype, value)

    @classmethod
    def _from_spec_value(cls, pname, ptype, value, actions):
        if pname == "steps":
            return [(s["title"], Widget.from_spec(s["widget"], actions)
                     if s.get("widget") else None) for s in (value or ())]
        return super()._from_spec_value(pname, ptype, value, actions)

    # -- geometry ------------------------------------------------------------
    def body_rect(self):
        """``(x, y, w, h)`` the step widget is given."""
        return self.x + 1, self.y + 3, max(0, self.w - 2), max(0, self.h - 6)

    def _set(self, wd, **kw):
        for k, v in kw.items():
            if getattr(wd, k) != v:
                setattr(wd, k, v)

    def _relayout(self):
        """Put the step bar and the buttons where they belong. Cheap and
        idempotent: it only writes what changed."""
        st = self.stepper
        self._set(st, x=self.x + 1, y=self.y + 1, w=max(1, self.w - 2))
        by = self.y + self.h - 2
        right = self.x + self.w - 2
        last = self.index >= len(self._steps) - 1
        self._set(self.next_btn, hidden=last)
        self._set(self.finish_btn, hidden=not last)
        go = self.finish_btn if last else self.next_btn
        self._set(go, x=right - go.w + 1, y=by)
        self._set(self.back_btn, x=go.x - 1 - self.back_btn.w, y=by,
                  disabled=self.index <= 0)
        self._set(self.cancel_btn, x=self.x + 2, y=by)
        wd = self.step_widget()
        if wd is not None:
            bx, byy, bw, bh = self.body_rect()
            nw = bw if _can_stretch(wd, "w") else wd.w
            nh = bh if _can_stretch(wd, "h") else wd.h
            if (wd.x, wd.y, wd.w, wd.h) != (bx, byy, nw, nh):
                place(wd, bx, byy, nw, nh)

    def placed(self, dx, dy):
        self._relayout()

    # -- steps ---------------------------------------------------------------
    def step_widget(self, i=None):
        """The built widget of step ``i`` (default: the current one), or None
        when that step was never shown."""
        i = self.index if i is None else i
        return self._steps[i].widget if 0 <= i < len(self._steps) else None

    def _build(self, i):
        if not (0 <= i < len(self._steps)):
            return None
        s = self._steps[i]
        if s.widget is None:
            c = s.content
            if callable(c) and not isinstance(c, Widget):
                c = c(self)
            s.widget = c if isinstance(c, Widget) else Label(0, 0, "")
        return s.widget

    def children(self):
        if not self._steps:
            return (self.stepper, self.back_btn, self.finish_btn, self.cancel_btn)
        go = self.finish_btn if self.index >= len(self._steps) - 1 else self.next_btn
        wd = self.step_widget()
        kids = [self.stepper]
        if wd is not None:
            kids.append(wd)
        kids += [self.cancel_btn, self.back_btn, go]
        return tuple(kids)

    # -- data ----------------------------------------------------------------
    def collect(self, i=None):
        """Merge step ``i``'s values (default: the current step) into
        ``data`` by the rule in the module docstring; returns ``data``."""
        i = self.index if i is None else i
        wd = self.step_widget(i)
        if wd is None:
            return self.data
        fn = getattr(wd, "collect", None)
        if callable(fn):
            r = fn()
            if isinstance(r, dict):
                self.data.update(r)
            elif r is not None:
                self.data[wd.name or self._steps[i].title] = r
            return self.data
        self._gather(wd, 0)
        return self.data

    def _gather(self, w, depth):
        if w.name:
            for a in _COLLECT_ATTRS:
                if hasattr(w, a):
                    self.data[w.name] = getattr(w, a)
                    break
        if depth < 16:
            for c in _kids(w):
                self._gather(c, depth + 1)

    # -- navigation ----------------------------------------------------------
    def _goto(self, i, app):
        self.index = i
        self.error = ""
        self.focus_i = 0
        self._mouse_child = None
        self._build(i)
        self.stepper.current = i
        self._relayout()
        self._refocus(app)

    def _refocus(self, app):
        """Focus the first control of the new step (else its primary button)."""
        wd = self.step_widget()
        ring = getattr(app, "_focus_ring", None)
        if callable(ring) and wd is not None:
            for cand in ring():
                if cand is not self.back_btn and cand is not self.cancel_btn \
                        and _inside((wd,), cand):
                    _focus(app, cand)
                    return
        _focus(app, self.finish_btn if self.index >= len(self._steps) - 1
               else self.next_btn)

    def next(self, app=None):
        """Validate the current step; go on, or Finish on the last step.
        Returns False (with ``error`` set) when the step refuses."""
        if not self._steps or self.finished:
            return False
        self.collect()
        v = self._steps[self.index].validate
        err = v(self) if v is not None else None
        if err:
            self.error = str(err)
            return False
        self.error = ""
        if self.index >= len(self._steps) - 1:
            self.finished = True
            if self.on_finish:
                self.on_finish(dict(self.data), app)
            return True
        self._goto(self.index + 1, app)
        return True

    def back(self, app=None):
        """Previous step, without validation; its widget keeps its values."""
        if self.index <= 0 or self.finished:
            return False
        self.collect()
        self._goto(self.index - 1, app)
        return True

    def goto(self, i, app=None):
        """Jump to the *done* step ``i`` (< current). No validation."""
        if self.finished or not (0 <= i < self.index):
            return False
        self.collect()
        self._goto(i, app)
        return True

    def cancel(self, app=None):
        self.cancelled = True
        if self.on_cancel:
            self.on_cancel(app)
        return True

    def _stepper_pick(self, i, app):
        # The stepper already moved its own marker; ``goto`` is the authority.
        self.stepper.current = self.index
        self.goto(i, app)

    # -- drawing -------------------------------------------------------------
    def draw(self, scr, t, app, focused):
        self._relayout()
        border, bg = self._frame_part(t, "border"), self._frame_part(t, "bg")
        self.draw_frame(scr, self.title, border, bg, t=t)
        scr.box_divider(self.x, self.y + 2, self.w, border, bg)
        if self.error:
            scr.text(self.x + 2, self.y + self.h - 3, self.error, "danger", bg,
                     BOLD, clip=max(0, self.w - 4), ellipsis=True)
        self.draw_children(scr, t, app, focused)

    # -- input ---------------------------------------------------------------
    @widget_action("wizard.next", keys=("CTRL_PGDN", "ALT_n", "ALT_RIGHT"),
                   label="@act.wizard.next")
    def act_next(self, app):
        self.next(app)

    @widget_action("wizard.back", keys=("CTRL_PGUP", "ALT_b", "ALT_LEFT"),
                   label="@act.wizard.back")
    def act_back(self, app):
        self.back(app)

    @widget_action("wizard.cancel", keys=(), label="@act.wizard.cancel")
    def act_cancel(self, app):
        self.cancel(app)

    def handle_key(self, key, app):
        """True when ``key`` ran one of the wizard's actions."""
        return self.run_key_action(key, app)

    def on_key(self, key, app):
        if self.run_key_action(key, app):
            return True
        return self.forward_key(key, app)
