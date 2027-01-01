"""A question, about a list of entries or not: text, the list, and buttons."""
from console_ui.dialogs import ICONS
from console_ui.screen import BOLD, display_width
from console_ui.themes import part

from .. import text
from .fit import cut_left, pieces, wrapped

__all__ = ["ask_rows"]


#: Columns of a terminal in which a question can be read.
NARROW = 20


def ask_rows(app, title, said, rows, buttons, whole=False):
    """Show the text ``said``, below it ``rows`` (``(head, path)``; a path is
    cut at its left end) and the ``buttons``; the index of the one that was
    pressed. The last button is the default and what Escape means. Up, Down,
    PgUp, PgDn, Home, End and the wheel move the list, Left, Right and Tab the
    buttons. No letter does anything.

    The text is broken at the width there is. Where it is too high for the
    terminal it is the beginning of the list, and there is no other answer than
    the last button before all of the list was on the screen.

    ``whole``: nothing of ``rows`` is cut. Each is broken into as many rows of
    the list as the dialog needs at its width, and a button that is not the
    last one shows the next part until every row was on the screen. Another
    size of the terminal begins that again. Where the text cannot be shown
    whole there is only the last button.

    Buttons that do not fit beside each other get more rows; where a terminal
    has no room for all of them there is only the last one."""
    rows = [(text.shown(a), text.shown(b)) for a, b in rows]
    last = len(buttons) - 1
    labels = ["  %s  " % button for button in buttons]
    state = {"laid": [], "top": 0, "button": last, "size": None, "rows": rows, "seen": set(),
             "lines": [], "asked": [], "all": whole}

    def press(button, shown):
        if button == last or not state["all"]:
            return button
        if state["rows"] is None:
            app.say(text.t("ask.narrow"), "warning", 6)
            return app._CONTINUE
        unseen = set(range(len(state["rows"]))) - state["seen"]
        if not unseen:
            return button
        state["top"] = min(unseen)
        return app._CONTINUE

    def geometry(scr):
        wide = max(12, scr.cols - 4)
        anew = state["size"] != (scr.cols, scr.rows)
        if anew:
            state["asked"] = wrapped(said, max(1, min(66, wide - 7)))
        widest = max([display_width(a) + display_width(b) for a, b in rows]
                     + [display_width(line) + 3 for line in state["asked"]])
        w = min(max(widest + 4, display_width(title) + 6, 40,
                    sum(display_width(label) + 2 for label in labels) + 2), wide)
        x = max(0, (scr.cols - w) // 2)
        if anew:
            asked, laid = state["asked"], stacked(w - 2)
            # more than one row of them only with one of the text and the frame
            if len(laid) > 1 and scr.rows < len(laid) + 5:
                laid = [[last]]
            more = len(laid) - 1
            high = scr.rows < len(asked) + more + (6 if rows else 4)
            state.update(size=(scr.cols, scr.rows), top=0, seen=set(), laid=laid,
                         lines=[] if high else asked,
                         all=whole or high, rows=[("", line) for line in asked] if high else [])
        if state["laid"] == [[last]]:
            state["button"] = last
        more = len(state["laid"]) - 1
        if anew and not whole:
            state["rows"] += rows
        elif anew:
            for head, path in rows:
                parts = pieces(head + path, min(w - 4, scr.cols - x - 3))
                if parts is None:
                    state["rows"] = None
                    break
                state["rows"] += [("", part) for part in parts]
        if anew and state["all"] and (scr.cols < NARROW or scr.rows < 6):
            state["rows"] = None
        lines, n = state["lines"], len(state["rows"] or ())
        room = scr.rows - len(lines) - 5 - more     # a small screen has no margin
        shown = max(1, min(n, max(room - 3, min(room, 4)), 16)) if n or state["rows"] is None else 0
        h = len(lines) + shown + more + (5 if shown else 4)
        state["top"] = max(0, min(state["top"], n - shown))
        return x, max(0, (scr.rows - h) // 2), w, h, shown

    def stacked(width):
        """The buttons in rows of at most ``width`` columns; only the last
        one when one of them is wider."""
        out, used = [], 0
        for i, label in enumerate(labels):
            columns = display_width(label)
            if columns > width:
                return [[last]]
            if not out or used + 2 + columns > width:
                out.append([])
                used = -2
            out[-1].append(i)
            used += 2 + columns
        return out

    def spots(x, y, w, h):
        """``[(button, row, x0, x1, label), ...]`` of the buttons, down to
        the row y + h - 2."""
        out = []
        for row, line in enumerate(state["laid"], y + h - 1 - len(state["laid"])):
            at = x + max(1, (w - sum(display_width(labels[i]) + 2 for i in line) + 2) // 2)
            for i in line:
                wide = display_width(labels[i])
                out.append((i, row, at, at + wide, "\u25ba %s \u25c4" % buttons[i]
                            if i == state["button"] else labels[i]))
                at += wide + 2
        return out

    def draw(scr):
        pal = app.palette
        x, y, w, h, shown = geometry(scr)
        lines = state["lines"]
        fg, bg = part(pal, "dialog", "fg"), part(pal, "dialog", "bg")
        border = part(pal, "dialog", "border")
        scr.shadow(x, y, w, h)
        scr.box(x, y, w, h, border, bg, "single")
        scr.fill(x + 1, y + 1, w - 2, h - 2, " ", fg, bg)
        scr.text_center(x, y, w, " %s " % title, part(pal, "dialog", "titleFg"),
                        part(pal, "dialog", "titleBg"), BOLD, clip=w - 4, ellipsis=True)
        scr.put(x + 2, y + 1, ICONS["warning"], "warning", bg, BOLD)
        for i, line in enumerate(lines):
            scr.text(x + 5, y + 1 + i, line, fg, bg, clip=w - 7, ellipsis=True)
        first = y + len(lines) + 2
        listed = state["rows"] or ()
        for i, (head, path) in enumerate(listed[state["top"]:state["top"] + shown]):
            row = path if whole else head + cut_left(path, w - 4 - display_width(head))
            scr.text(x + 2, first + i, row, part(pal, "dialog", "dim"), bg, clip=w - 4,
                     ellipsis=True)
            state["seen"].add(state["top"] + i)
        if state["rows"] is None:
            scr.text(x + 2, first, text.t("ask.narrow"), part(pal, "dialog", "dim"), bg,
                     clip=w - 4, ellipsis=True)
        if state["top"] > 0:
            scr.put(x + w - 1, first, "\u25b2", border, bg)
        if state["top"] + shown < len(listed):
            scr.put(x + w - 1, first + shown - 1, "\u25bc", border, bg)
        for i, row, x0, _x1, label in spots(x, y, w, h):
            on = i == state["button"]
            scr.text(x0, row, label, part(pal, "dialog", "selFg") if on else fg,
                     part(pal, "dialog", "selBg") if on else bg, BOLD if on else 0)

    def handle(ev):
        x, y, w, h, shown = geometry(app.screen)
        if isinstance(ev, tuple):
            if ev[0] == "MOUSE_DOWN":
                for i, row, x0, x1, _label in spots(x, y, w, h):
                    if ev[2] == row and x0 <= ev[1] < x1:
                        return press(i, shown)
            elif ev[0] in ("MOUSE_WHEEL_UP", "MOUSE_WHEEL_DOWN"):
                state["top"] += -1 if ev[0] == "MOUSE_WHEEL_UP" else 1
        elif ev in ("ESCAPE", "CTRL_C", "CTRL_Q", "F10"):
            return last
        elif ev == "ENTER":
            return press(state["button"], shown)
        elif ev in ("RIGHT", "TAB"):
            state["button"] = (state["button"] + 1) % len(buttons)
        elif ev in ("LEFT", "BACKTAB", "SHIFT_TAB"):
            state["button"] = (state["button"] - 1) % len(buttons)
        elif ev in ("UP", "DOWN", "PGUP", "PGDN", "HOME", "END"):
            state["top"] = {"UP": state["top"] - 1, "DOWN": state["top"] + 1,
                            "PGUP": state["top"] - shown, "PGDN": state["top"] + shown,
                            "HOME": 0, "END": len(state["rows"] or ())}[ev]
        return app._CONTINUE

    got = app.modal(handle, draw)
    return last if got is None else got
