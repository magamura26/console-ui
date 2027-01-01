"""A modal list with keys of its own: the hotlist, the folder history, the list
of windows."""
from console_ui.dialogs import LIST_KEY, list_id
from console_ui.screen import BOLD, display_width
from console_ui.themes import part

from .. import text
from .fit import bounded, columns, cut_left

__all__ = ["pick"]


def pick(app, title, rows, sel=0, keys=(), hint="", search=False, said="", typed=False,
         under=None, cut=cut_left):
    """Show ``rows`` in a box and wait for a key. A row is a text, a path as
    a rule, that is cut at its left end when it is too long (``cut``: by
    another function of ``ui.fit``, for names); or ``(head,
    text)`` with a head that stays. Returns ``(key,
    index)``: "ENTER" (also for a click on a row and for Space) or the one
    of ``keys`` that was pressed, with the row it was pressed on; None for
    Escape or a click outside. With no rows the index is None, and Enter
    does nothing; ``keys`` still answer. The texts are made safe to draw
    here.

    ``rows`` may be a function that returns them: it is asked for every
    frame, and the box then has the width of the screen, whatever they say.

    ``search``: what is typed leaves the rows that have it, in any case of its
    letters; Backspace takes a character back. The index is still that of the
    row in ``rows``. Then no plain character can be one of ``keys``. ``said`` is
    what was typed already. ``typed``: the text itself can be the answer,
    ``("TYPED", text)``: with F4, and with Enter when no row has it.

    ``under(scr)`` draws what the box stands on."""
    live = rows if callable(rows) else None

    def safe(found):
        return [("", text.shown(bounded(r))) if isinstance(r, str) else
                (text.shown(bounded(r[0])), text.shown(bounded(r[1]))) for r in found]

    rows = safe(live() if live else rows)
    widest = 200 if live else max([columns(a, 200) + columns(b, 200) for a, b in rows] or [0])
    title = text.shown(title)
    state = {"sel": max(0, min(int(sel), len(rows) - 1)), "top": 0, "said": ""}
    every = list(enumerate(rows))           # with ``search`` ``rows`` has a part of them
    left = list(range(len(rows)))           # the index of each row of ``rows``
    boxed = max(1, len(rows))

    def look_for(said):
        """Show the rows that have ``said``, the cursor where it was."""
        was = left[state["sel"]] if left else None
        state["said"] = said
        found = [(i, r) for i, r in every if said.casefold() in (r[0] + r[1]).casefold()]
        left[:] = [i for i, _r in found]
        rows[:] = [r for _i, r in found]
        state["sel"], state["top"] = left.index(was) if was in left else 0, 0

    def fresh():
        if live:
            rows[:] = safe(live())
            state["sel"] = max(0, min(state["sel"], len(rows) - 1))

    if search and said:
        look_for(said)

    def geometry(scr):
        wide = max(display_width(title) + 6, display_width(hint) + 4, 30, widest + 4)
        w = min(wide, max(12, scr.cols - 4))
        # a search does not change the size of the box
        shown = max(1, min(boxed if search else len(rows), scr.rows - 7, 20))
        h = shown + (4 if hint else 2)
        return max(0, (scr.cols - w) // 2), max(0, (scr.rows - h) // 2), w, h, shown

    def top_of(shown):
        top = max(0, min(state["top"], len(rows) - shown))
        top = max(state["sel"] - shown + 1, min(top, state["sel"]))
        state["top"] = max(0, top)
        return state["top"]

    def draw(scr):
        if under is not None:
            under(scr)
        fresh()
        pal = app.palette
        x, y, w, h, shown = geometry(scr)
        fg, bg = part(pal, "dialog", "fg"), part(pal, "dialog", "listBg")
        border = part(pal, "dialog", "border")
        scr.shadow(x, y, w, h)
        scr.box(x, y, w, h, border, bg, "single")
        scr.fill(x + 1, y + 1, w - 2, h - 2, " ", fg, bg)
        scr.text_center(x, y, w, " %s " % title, part(pal, "dialog", "titleFg"),
                        part(pal, "dialog", "titleBg"), BOLD, clip=w - 4, ellipsis=True)
        top = top_of(shown)
        if not rows:
            scr.text(x + 2, y + 1, text.t("pick.nothing" if state["said"] else "pick.empty"),
                     part(pal, "dialog", "muted"), bg, clip=w - 4)
        if state["said"]:
            scr.text(x + 2, y + h - 1, " " + text.t("pick.search", text=cut_left(
                text.shown(state["said"]), w // 2)) + " ", fg, bg, BOLD, clip=w - 4)
        for i in range(top, min(top + shown, len(rows))):
            on = i == state["sel"]
            rfg = part(pal, "dialog", "selFg") if on else fg
            rbg = part(pal, "dialog", "selBg") if on else bg
            at = y + 1 + i - top
            scr.fill(x + 1, at, w - 2, 1, " ", rfg, rbg)
            head, said = rows[i]
            said = head + cut(said, w - 4 - columns(head, w))
            scr.text(x + 2, at, said, rfg, rbg, clip=w - 4, ellipsis=True)
        if top > 0:
            scr.put(x + w - 1, y + 1, "\u25b2", border, bg)
        if top + shown < len(rows):
            scr.put(x + w - 1, y + shown, "\u25bc", border, bg)
        if hint:
            scr.text_center(x, y + h - 2, w, hint, part(pal, "dialog", "muted"), bg, 0,
                            clip=w - 2, ellipsis=True)

    def answer(key):
        if typed and state["said"] and (key == "F4" or not rows):
            return "TYPED", state["said"]
        if key == "F4" and typed:
            return app._CONTINUE
        if rows:
            return key, left[state["sel"]] if search else state["sel"]
        return app._CONTINUE if key == "ENTER" else (key, None)

    def handle(ev):
        x, y, w, h, shown = geometry(app.screen)
        if isinstance(ev, tuple):
            if len(ev) < 3:
                return app._CONTINUE            # ("PASTE", text)
            kind, mx, my = ev[0], ev[1], ev[2]
            if kind == "MOUSE_DOWN":
                if not (x <= mx < x + w and y <= my < y + h):
                    return None
                i = top_of(shown) + my - y - 1
                if y < my <= y + shown and i < len(rows):
                    state["sel"] = i
                    return answer("ENTER")
            elif kind in ("MOUSE_WHEEL_UP", "MOUSE_WHEEL_DOWN") and rows:
                d = -1 if kind == "MOUSE_WHEEL_UP" else 1
                state["sel"] = max(0, min(state["sel"] + d, len(rows) - 1))
            return app._CONTINUE
        if ev in keys or typed and ev == "F4":
            return answer(ev)
        if ev in ("ESCAPE", "CTRL_C", "CTRL_Q", "F10"):
            return None
        if search and (ev == "BACKSPACE" or len(ev) == 1 and ev.isprintable()):
            look_for(state["said"][:-1] if ev == "BACKSPACE" else state["said"] + ev)
            return app._CONTINUE
        name = LIST_KEY.get(list_id(app, ev))
        if name == "ENTER":
            return answer("ENTER")
        if name is not None and rows:
            state["sel"] = {"UP": state["sel"] - 1, "DOWN": state["sel"] + 1,
                            "PGUP": state["sel"] - shown, "PGDN": state["sel"] + shown,
                            "HOME": 0, "END": len(rows) - 1}[name]
            state["sel"] = max(0, min(state["sel"], len(rows) - 1))
        return app._CONTINUE

    return app.modal(handle, draw)
