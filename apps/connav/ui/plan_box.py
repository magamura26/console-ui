"""What a synchronise would do, before anything is done: the numbers of the plan,
its steps, what it leaves out and why, and the options of the run. Nothing is run
without a yes in this box, and Cancel is the default."""
from console_ui.screen import BOLD, display_width
from console_ui.themes import part

from .. import text
from . import sizes
from .compare_view import reason
from .fit import cut_left, wrapped

__all__ = ["plan_box"]

#: Columns of the text.
_WIDE = 84


def _warning(info, trash):
    """What goes for ever or into the trash: ``[line, ...]``, [] when the
    plan neither replaces nor deletes."""
    out = []
    if info.relinks:
        out.append(text.t("plan.relinks", count=info.relinks))
    if info.replaces:
        out.append(text.t("plan.replaces", count=info.replaces))
    if info.deletes:
        out.append(text.t("plan.deletes." + trash, count=info.deletes, files=info.delete_files,
                          bytes=sizes.said(info.delete_bytes)))
    return out


def _step(step):
    """``(head, path, tail)`` of a step. The path has both names where the
    sides spell the last one in two ways."""
    if step.link is not None:
        return (text.t("plan.step.%s.%s" % (step.what, "right" if step.side else "left")) + "  ",
                text.shown(step.path), "  -> " + text.shown(step.link))
    side = "right" if step.side else "left"
    head = text.t("plan.step.%s.%s" % (step.what, side))
    tail = ""
    if step.what == "delete" and step.files > 1:
        tail = text.t("plan.step.files", files=step.files, bytes=sizes.said(step.bytes))
    elif step.what in ("copy", "replace", "delete"):
        tail = sizes.said(step.bytes)
    return head + "  ", text.shown(step.path), "  " + tail if tail else ""


def plan_box(app, cmp, plan, title, notes=(), trash="yes"):
    """Show the plan ``plan`` of ``cmp`` (a ``Comparer``); the options of
    ``Comparer.run`` after a yes, else None. ``notes``: more sentences.

    ``trash``: "yes" when what goes can go to the trash, "maybe" when that is
    not known (the job asks then), "none" where there is none: it is for good
    then, and there is nothing to choose."""
    info = cmp.plan_info(plan)
    state = {"trash": trash != "none", "times": True, "errors": "ask", "list": "steps",
             "at": "cancel", "top": 0}
    if not info.steps:
        state["list"] = "left"

    def controls():
        """The fields and the buttons that can be reached, in order."""
        out = []
        if info.steps:
            if info.deletes and trash != "none":
                out.append("trash")
            if info.copies or info.replaces or info.folders:
                out.append("times")
            out.append("errors")
        if info.left_out and info.steps:
            out.append("list")
        return out + ["run"] * bool(info.steps) + ["cancel"]

    def label(name):
        if name in ("trash", "times"):
            return "[%s] %s" % ("x" if state[name] else " ", text.t("plan.option." + name))
        if name == "errors":
            return text.t("plan.option.errors." + state["errors"])
        if name == "list":
            return text.t("plan.list." + ("left" if state["list"] == "steps" else "steps"))
        return text.t("plan.run" if name == "run" else "dest.cancel")

    def lines(wide):
        """``[(text, role), ...]`` above the options."""
        goes = "good" if trash == "none" or not state["trash"] else trash
        out = [(line, "danger" if goes == "good" or info.replaces else "warning")
               for said in _warning(info, goes) for line in wrapped(said, wide)]
        numbers = []
        if info.folders:
            numbers.append(text.t("plan.folders", count=info.folders))
        if info.links:
            numbers.append(text.t("plan.links", count=info.links))
        if info.copies:
            numbers.append(text.t("plan.copies", count=info.copies))
        if info.copies or info.replaces:
            numbers.append(text.t("plan.bytes", bytes=sizes.said(info.copy_bytes)))
        if info.left_out:
            numbers.append(text.t("plan.left_out", count=info.left_out))
        if not info.steps:
            numbers.insert(0, text.t("plan.nothing"))
        out += [(line, None) for line in wrapped(" ".join(numbers), wide)] if numbers else []
        more = [] if not info.steps else [text.t("plan.verify")] if info.verify else \
            [text.t("plan.unnumbered." + side)
             for side, bare in zip(("left", "right"), info.unnumbered) if bare]
        for said in list(notes) + more:
            out += [(line, None) for line in wrapped(said, wide)]
        return out

    def geometry(scr):
        w = min(_WIDE + 4, max(12, scr.cols - 2))
        above = lines(w - 4)
        fields = [name for name in controls() if name in ("trash", "times", "errors")]
        # frame, the list's title, a rule, the buttons
        fixed = len(above) + len(fields) + 5
        total = info.steps if state["list"] == "steps" else info.left_out
        listed = max(1, min(max(total, 3), scr.rows - fixed, 16))
        h = min(scr.rows, fixed + listed)
        return (max(0, (scr.cols - w) // 2), max(0, (scr.rows - h) // 2), w, h, above, fields,
                listed, total)

    def spots(x, y, w, h, fields, first):
        """``{name: (x, y, label)}`` of what can be pressed."""
        out = {name: (x + 2, first + n, label(name)) for n, name in enumerate(fields)}
        at = x + 2
        for name in controls():
            if name not in fields:
                said = "  %s  " % label(name)
                if name == state["at"]:
                    said = "\u25ba %s \u25c4" % label(name)
                out[name] = (at, y + h - 2, said)
                at += display_width(said) + 2
        return out

    def draw(scr):
        pal = app.palette
        x, y, w, h, above, fields, listed, total = geometry(scr)
        fg, bg = part(pal, "dialog", "fg"), part(pal, "dialog", "bg")
        border, dim = part(pal, "dialog", "border"), part(pal, "dialog", "dim")
        scr.shadow(x, y, w, h)
        scr.box(x, y, w, h, border, bg, "single")
        scr.fill(x + 1, y + 1, w - 2, h - 2, " ", fg, bg)
        scr.text_center(x, y, w, " %s " % title, part(pal, "dialog", "titleFg"),
                        part(pal, "dialog", "titleBg"), BOLD, clip=w - 4, ellipsis=True)
        at = y + 1
        for said, role in above:
            scr.text(x + 2, at, said, role or fg, bg, BOLD if role else 0, clip=w - 4)
            at += 1
        for name, (cx, cy, said) in spots(x, y, w, h, fields, at).items():
            on = name == state["at"]
            scr.text(cx, cy, said, part(pal, "dialog", "selFg") if on else fg,
                     part(pal, "dialog", "selBg") if on else bg, BOLD if on else 0,
                     clip=max(0, x + w - 2 - cx))
        at += len(fields)
        state["top"] = max(0, min(state["top"], total - listed))
        low = state["top"]
        head = text.t("plan.title." + state["list"], first=low + 1 if total else 0,
                      last=min(total, low + listed), count=total)
        scr.text(x + 2, at, head, dim, bg, clip=w - 4, ellipsis=True)
        try:
            found = (cmp.steps if state["list"] == "steps" else cmp.left_out)(
                plan, low, low + listed)
        except app.core.EngineError:
            found = ()                  # the plan is void: ``until`` closes the box
        for n, step in enumerate(found):
            if state["list"] == "steps":
                first, path, tail = _step(step)
            else:
                first, path, tail = "", text.shown(step.path), "  " + reason(step.what)
            wide = w - 6 - display_width(first) - display_width(tail)
            scr.text(x + 3, at + 1 + n, first + cut_left(path, max(8, wide)) + tail, fg, bg,
                     clip=w - 6, ellipsis=True)
        if low > 0:
            scr.put(x + w - 1, at + 1, "\u25b2", border, bg)
        if low + listed < total:
            scr.put(x + w - 1, at + listed, "\u25bc", border, bg)

    def press(name):
        if name == "run":
            return "run"
        if name == "cancel":
            return "cancel"
        if name == "errors":
            state["errors"] = "skip" if state["errors"] == "ask" else "ask"
        elif name == "list":
            state["list"] = "left" if state["list"] == "steps" else "steps"
            state["top"] = 0
        else:
            state[name] = not state[name]
        return app._CONTINUE

    def handle(ev):
        x, y, w, h, above, fields, listed, total = geometry(app.screen)
        if isinstance(ev, tuple):
            if ev[0] == "MOUSE_DOWN":
                for name, (cx, cy, said) in spots(x, y, w, h, fields,
                                                  y + 1 + len(above)).items():
                    if ev[2] == cy and cx <= ev[1] < cx + display_width(said):
                        state["at"] = name
                        return press(name)
            elif ev[0] in ("MOUSE_WHEEL_UP", "MOUSE_WHEEL_DOWN"):
                state["top"] += -1 if ev[0] == "MOUSE_WHEEL_UP" else 1
            return app._CONTINUE
        if ev in ("ESCAPE", "CTRL_C", "CTRL_Q", "F10"):
            return "cancel"
        order = controls()
        if ev in ("ENTER", " ", "SPACE"):
            return press(state["at"])
        if ev in ("RIGHT", "TAB", "LEFT", "BACKTAB", "SHIFT_TAB"):
            step = 1 if ev in ("RIGHT", "TAB") else -1
            state["at"] = order[(order.index(state["at"]) + step) % len(order)]
        elif ev in ("UP", "DOWN", "PGUP", "PGDN", "HOME", "END"):
            state["top"] = {"UP": state["top"] - 1, "DOWN": state["top"] + 1,
                            "PGUP": state["top"] - listed, "PGDN": state["top"] + listed,
                            "HOME": 0, "END": total}[ev]
        return app._CONTINUE

    if app.modal(handle, draw) != "run":
        return None
    out = {"errors": state["errors"], "keep_times": state["times"]}
    if info.deletes:
        out["trash"] = state["trash"]
    return out
