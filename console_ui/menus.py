"""
menus.py — small helpers for building App.menubar entries from data rather
than hand-duplicating them across every tui app / demo, and ``popup_menu``, the
popup (context) menu with check marks, hints and one level of submenu.
"""
from . import i18n
from .themes import THEMES, is_light, ordered


def _accel_items(names_and_keys, make_action):
    """[(display name, key)] -> menu items with unique '&' accelerators.

    A display name's own '&' is dropped (parse_hotkey has no escape); a
    name whose letters are all taken, or that is blank, gets no marker.
    """
    items, used = [], set()
    for name, key in names_and_keys:
        name = name.replace("&", "")
        label = name
        for i, ch in enumerate(name):
            if ch.strip() and ch.lower() not in used:
                used.add(ch.lower())
                label = name[:i] + "&" + name[i:]
                break
        items.append({"label": label, "action": make_action(key)})
    return items


def theme_menu():
    """Theme dropdown from THEMES in ``themes.ordered()`` order, with a
    divider between the dark and the light group."""
    keys = ordered()
    items = _accel_items([(THEMES[k]["name"], k) for k in keys], _make_action)
    for item, key in zip(items, keys):
        item["theme"] = key             # previewed while highlighted
    dark = sum(not is_light(THEMES[k]) for k in keys)
    if 0 < dark < len(keys):
        items.insert(dark, {"sep": True})
    return items


def lang_menu():
    """Language dropdown from ``i18n.available()`` (en first, then by code).
    Each item calls ``app.set_lang(code)``."""
    return _accel_items([(name, code) for code, name in i18n.available()], _make_lang_action)


def _make_action(key):
    return lambda app: app.set_theme(key)


def _make_lang_action(code):
    return lambda app: app.set_lang(code)


# ---- items generated from actions (console_ui.actions) ---------------------
def action_item(app, action_id, base=None):
    """One menu item for the action ``action_id`` of ``app``: its label
    (with the key that runs it now after two spaces, as ``"&Quit  Ctrl+Q"``),
    ``disabled`` when its ``enabled`` says no (or when it is a widget action
    nothing in the focus path has), an on / off ``hint`` when it has a
    ``checked`` state, and an ``action`` callable that runs it. Entries of
    ``base`` (the item dict that named the action) win: an explicit
    ``label``, ``hint`` or ``disabled`` is kept."""
    base = dict(base or {})
    base.pop("action", None)
    a, target = app.find_action(action_id)
    if a is None:
        item = {"label": action_id, "disabled": True, "action": None}
        item.update(base)
        return item
    label = a.menu_label()
    keys = app.action_keys(action_id, target)
    if keys:
        label = "%s  %s" % (label, app.key_text(keys[0]))
    item = {"label": label, "action_id": action_id,
            "action": lambda app_, _id=action_id, _t=target: app_.run_action(_id, _t)}
    if target is None or not a.is_enabled(target, app):
        item["disabled"] = True
    checked = a.is_checked(target, app) if target is not None else None
    if checked is not None:
        item["checked"] = checked
        item["hint"] = i18n.t("menu.fps.on" if checked else "menu.fps.off")
    item.update(base)
    return item


def action_items(app, ids):
    """Menu items for a list of action ids. ``None`` or ``"-"`` is a
    divider; a dict is taken as an item (one naming an action is filled in,
    see ``action_item``)."""
    items = []
    for entry in ids:
        if entry is None or entry == "-":
            items.append({"sep": True})
        elif isinstance(entry, dict):
            act = entry.get("action")
            items.append(action_item(app, act, entry) if isinstance(act, str) else entry)
        else:
            items.append(action_item(app, entry))
    return items


# ---- popup menu -------------------------------------------------------------
def popup_menu(app, x, y, items):
    """Modal popup menu at ``x, y`` (a context menu). Returns the chosen item
    (the dict), or None when it was dismissed.

    Items are menu item dicts, as in ``App.menubar``:

    ``label``     text; ``&`` marks the letter that picks the row
    ``action``    ``fn(app)``, run after the menu has closed; or an action id
    ``hint``      text at the right edge (a key name)
    ``disabled``  shown muted, never highlighted or chosen
    ``checked``   True draws a check mark (the mark column exists in a menu
                  that has a ``checked`` key on any item)
    ``sep``       True: a divider line (``None`` and ``"-"`` work too)
    ``submenu``   a list of items: one level, opened with Right, Enter or a
                  click; a submenu inside a submenu is a ValueError; a row
                  with an empty submenu is shown disabled, without the arrow

    Any other key is kept and comes back with the item. Up / Down move, Right /
    Enter open a submenu, Left / Esc close it, Esc or a click outside closes
    the menu. A menu that would leave the screen is moved back onto it. An
    overlay that is already up (a dialog) stays painted underneath."""
    pick = _PopupMenu(app, x, y, items).run()
    if pick is not None and callable(pick.get("action")):
        pick["action"](app)
    return pick


class _Panel:
    """One open box of a popup menu: its items, highlight and scroll."""

    def __init__(self, items, hot):
        self.items = items
        self.hot = hot                  # '&' marks a letter (False: text as is)
        self.sel = next((i for i in range(len(items)) if self.pickable(i)), -1)
        self.top = 0
        self.rect = (0, 0, 0, 0)

    def pickable(self, i):
        it = self.items[i]
        return not it.get("sep") and not it.get("disabled")

    def parts(self, it):
        """``(text, marked index, letter)`` of an item's label."""
        from .widgets import parse_hotkey
        label = str(it.get("label", ""))
        return parse_hotkey(label) if self.hot else (label, -1, None)

    def marks(self):
        return any("checked" in it for it in self.items)

    def width(self, min_w):
        from .screen import display_width
        need = min_w
        for it in self.items:
            if it.get("sep"):
                continue
            n = display_width(self.parts(it)[0]) + 4
            if it.get("hint"):
                n += display_width(str(it["hint"])) + 3
            if it.get("submenu") is not None:
                n += 2
            need = max(need, n + (2 if self.marks() else 0))
        return need

    def step(self, d):
        n = len(self.items)
        i = self.sel
        for _ in range(n):
            i = (i + d) % n
            if self.pickable(i):
                self.sel = i
                return

    def row_at(self, mx, my):
        """``(inside the box, item index or None)`` of a screen cell."""
        x, y, w, h = self.rect
        if not (x <= mx < x + w and y <= my < y + h):
            return False, None
        i = self.top + my - y - 1
        if x < mx < x + w - 1 and 0 < my - y < h - 1 and 0 <= i < len(self.items):
            return True, i
        return True, None

    def place(self, scr, x, y, min_w, flip_x=None, max_rows=None, above=None):
        """Set ``rect`` for a box wanted at ``x, y``; ``flip_x`` is the column
        it ends before when it does not fit to the right. ``max_rows`` caps the
        rows shown; ``above`` is the row the box ends before when there is no
        room for it below ``y``."""
        w = max(4, min(self.width(min_w), scr.cols))
        n = len(self.items) if max_rows is None else min(len(self.items), max_rows)
        h = max(3, min(n + 2, scr.rows))
        if above is not None and y + h > scr.rows:
            below = scr.rows - y
            if above >= h or above > below:
                h = max(3, min(h, above))
                y = above - h
            else:
                h = max(3, below)
        if x + w > scr.cols:
            x = flip_x - w if flip_x is not None and flip_x - w >= 0 else scr.cols - w
        x, y = max(0, x), max(0, min(y, scr.rows - h))
        rows = h - 2
        if self.sel >= 0:
            self.top = max(min(self.top, self.sel), self.sel - rows + 1)
        self.top = max(0, min(self.top, len(self.items) - rows))
        self.rect = (x, y, w, h)

    def draw(self, scr, pal, active):
        from .screen import BOLD, display_width
        from .themes import part
        from .widgets import draw_hot
        x, y, w, h = self.rect
        bg0, fg0 = part(pal, "menu", "bg"), part(pal, "menu", "fg")
        s_bg, s_fg = part(pal, "menu", "selBg"), part(pal, "menu", "selFg")
        border, off = part(pal, "menu", "border"), part(pal, "menu", "disabled")
        muted = part(pal, "menu", "muted")
        scr.shadow(x, y, w, h)
        scr.box(x, y, w, h, border, bg0, "single")
        scr.fill(x + 1, y + 1, w - 2, h - 2, " ", fg0, bg0)
        tx = x + 4 if self.marks() else x + 2
        for i, it in enumerate(self.items[self.top:self.top + h - 2], self.top):
            yy = y + 1 + i - self.top
            if it.get("sep"):
                scr.box_divider(x, yy, w, part(pal, "menu", "divider"), bg0, "single")
                continue
            on = i == self.sel
            dis = it.get("disabled")
            fg = off if dis else (s_fg if on else fg0)
            bg = s_bg if on else bg0
            at = BOLD if on and active else 0
            scr.fill(x + 1, yy, w - 2, 1, " ", fg, bg)
            if it.get("checked"):
                scr.put(x + 2, yy, "✓", fg, bg, at)
            text, hi, _ = self.parts(it)
            right = x + w - 2
            if it.get("submenu") is not None:
                scr.put(right - 1, yy, "►", fg, bg, at)
                right -= 2
            if it.get("hint"):
                hint = str(it["hint"])
                scr.text(max(tx, right + 1 - display_width(hint)), yy, hint,
                         off if dis else (s_fg if on else muted), bg,
                         clip=max(0, right + 1 - tx))
                right -= display_width(hint) + 1
            room = max(0, right + 1 - tx)
            if display_width(text) <= room:
                draw_hot(scr, tx, yy, text, hi, fg, bg, at)
            else:
                scr.text(tx, yy, text, fg, bg, at, clip=room, ellipsis=True)
        if self.top > 0:
            scr.put(x + w - 2, y, "▲", border, bg0)
        if self.top + h - 2 < len(self.items):
            scr.put(x + w - 2, y + h - 1, "▼", border, bg0)


class _PopupMenu:
    """The modal behind ``popup_menu``. ``hot=False`` takes labels as plain
    text and ``min_w`` widens the box: what a form's drop-down list needs.

    ``typed(ev)`` (off by default) is for a list that belongs to a text field:
    it gets every key that is no list key, every printable character and every
    paste, and returns what ``handle`` returns. It may change the rows with
    ``set_items``; a list without rows stays open until ``over`` is set."""

    def __init__(self, app, x, y, items, hot=True, min_w=14, max_rows=None, above=None,
                 typed=None):
        self.app, self.x, self.y = app, x, y
        self.min_w = min_w
        self.max_rows, self.above = max_rows, above
        self.hot = hot
        self.typed, self.over = typed, False
        self.main = _Panel(self._items(items, 0), hot)
        self.sub = None

    def set_items(self, items):
        """Other rows. The highlight stays on its item, if that is still one
        of them."""
        old = self.main
        item = old.items[old.sel] if old.sel >= 0 else None
        self.main, self.sub = _Panel(self._items(items, 0), self.hot), None
        for i, it in enumerate(self.main.items):
            if it == item and self.main.pickable(i):
                self.main.sel = i
                break

    def _items(self, items, depth):
        items = [{"sep": True} if it is None or it == "-" else it for it in items]
        items = self.app.menu_items(items) if self.hot else items
        out = []
        for it in items:
            if it.get("submenu") is not None:
                if depth:
                    raise ValueError("popup_menu takes one level of submenu")
                sub = self._items(it["submenu"], 1)
                it = dict(it, submenu=sub)
                if not sub:
                    del it["submenu"]
                    it["disabled"] = True
            out.append(it)
        return out

    def place(self, scr):
        self.main.place(scr, self.x, self.y, self.min_w, max_rows=self.max_rows,
                        above=self.above)
        if self.sub is not None:
            x, y, w, _h = self.main.rect
            self.sub.place(scr, x + w - 1, y + self.main.sel - self.main.top, 14,
                           flip_x=x + 1)

    def open_sub(self):
        it = self.main.items[self.main.sel]
        if it.get("submenu"):
            self.sub = _Panel(it["submenu"], self.hot)
            self.place(self.app.screen)

    def choose(self, panel, i):
        """What picking row ``i`` of ``panel`` does: a submenu opens, any
        other row ends the menu with the item."""
        panel.sel = i
        if panel is self.main:
            self.sub = None
            if panel.items[i].get("submenu") is not None:
                self.open_sub()
                return self.app._CONTINUE
        return panel.items[i]

    def run(self):
        if not self.main.items:
            return None
        under = self.app.overlay

        def draw(scr):
            if under is not None:
                under(scr)
            self.place(scr)
            pal = self.app.palette
            self.main.draw(scr, pal, self.sub is None)
            if self.sub is not None:
                self.sub.draw(scr, pal, True)

        if self.typed is not None:
            return self.app.modal(self.handle, draw, finished=lambda: self.over)
        return self.app.modal(self.handle, draw)

    def handle(self, ev):
        app = self.app
        cont = app._CONTINUE
        self.place(app.screen)
        if isinstance(ev, tuple) and (self.typed is None or ev[0] != "PASTE"):
            return self.mouse(ev)
        from .dialogs import list_id
        panel = self.sub if self.sub is not None else self.main
        aid = list_id(app, ev)
        if self.typed is not None:
            if isinstance(ev, tuple) or len(ev) == 1 or (
                    aid is None and ev not in ("HOME", "END", "ESCAPE", "CTRL_Q", "CTRL_C")):
                return self.typed(ev)
            if not panel.items and ev not in ("ESCAPE", "CTRL_Q", "CTRL_C"):
                return cont
        if aid == "list.down":
            panel.step(1)
        elif aid == "list.up":
            panel.step(-1)
        elif ev == "HOME" or ev == "END":
            panel.sel = -1 if ev == "HOME" else 0
            panel.step(1 if ev == "HOME" else -1)
            if panel.sel >= 0 and not panel.pickable(panel.sel):
                panel.sel = -1          # no row of this menu can be chosen
        elif ev == "RIGHT":
            if self.sub is None and self.main.sel >= 0:
                self.open_sub()
        elif ev == "LEFT":
            self.sub = None
        elif aid == "list.activate":
            if panel.sel >= 0 and panel.pickable(panel.sel):
                return self.choose(panel, panel.sel)
        elif ev == "ESCAPE" and self.sub is not None:
            self.sub = None
        elif ev in ("ESCAPE", "CTRL_Q", "CTRL_C"):
            return None
        elif isinstance(ev, str):
            ch = ev[4:] if ev.startswith("ALT_") else ev
            for i in range(len(panel.items)):
                if len(ch) == 1 and panel.pickable(i) and panel.parts(panel.items[i])[2] == ch.lower():
                    return self.choose(panel, i)
        return cont

    def mouse(self, ev):
        cont = self.app._CONTINUE
        if len(ev) < 3:
            return cont                 # ("PASTE", text)
        kind, mx, my = ev[0], ev[1], ev[2]
        if kind in ("MOUSE_WHEEL_UP", "MOUSE_WHEEL_DOWN"):
            panel = self.sub if self.sub is not None else self.main
            panel.step(-1 if kind == "MOUSE_WHEEL_UP" else 1)
            return cont
        if kind not in ("MOUSE_DOWN", "MOUSE_MOVE"):
            return cont
        for panel in (self.sub, self.main):
            if panel is None:
                continue
            inside, i = panel.row_at(mx, my)
            if not inside:
                continue
            if i is None or not panel.pickable(i):
                return cont
            if kind == "MOUSE_DOWN":
                return self.choose(panel, i)
            # pointer motion: the highlight follows, a submenu follows its row
            if panel is self.main and i != panel.sel:
                panel.sel = i
                self.sub = None
                self.open_sub()
            panel.sel = i
            return cont
        return None if kind == "MOUSE_DOWN" else cont
