"""
menus.py — small helpers for building App.menubar entries from data rather
than hand-duplicating them across every tui app / demo.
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
