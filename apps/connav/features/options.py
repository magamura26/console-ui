"""What the user can switch: Options / Preferences, one dialog with pages for
the settings ConNAV has, and Options / Confirmations for the questions before a
delete, an overwrite and a command that was made for several files or comes
from a folder's own menu.

State file ``options``: ``{"version": 1, "confirm_delete": true,
"confirm_overwrite": true, "confirm_commands": true}``; other entries of the
file are left as they are.
``app.options["confirm_delete"]`` reads one. A change is written at once, on a
worker thread; what that could not do is tried again when ConNAV ends.

What the forms of a compare and of a search for doubles begin with is in the
``connav`` block of the config file (``STARTS``); ``app.options.start(name)``
reads one. Preferences writes those, and what else it changes, to the store
each setting has: this file, the ``connav`` block, ConVU's picture mode, and
the theme and the language as the system menu writes them.
"""
from console_ui import i18n
from console_ui.dialogs import form_dialog
from console_ui.themes import THEMES, ordered

from .. import text
from .._convu import embed
from ..core import state
from ..ui import sizes
from . import duplicates
from .compare import LINKS
from .sizes import SETTING as SIZES

__all__ = ["DEFAULTS", "STARTS", "Options", "register"]

STATE = "options"
#: Every option with the value it has when the file says nothing. All of them
#: are true or false.
DEFAULTS = {"confirm_delete": True, "confirm_overwrite": True, "confirm_commands": True}
#: What a form of a job begins with: the name in the ``connav`` block -> the
#: value when the file says nothing.
STARTS = {"sync_links": "leave", "sync_verify": False, "duplicates_enter_mounts": False}


def _themes(now):
    """``[(key, name), ...]`` of the themes, with the one of ``now`` among them:
    a theme file of the user's that cannot be read does not keep the other
    settings shut."""
    try:
        found = [(key, THEMES[key]["name"]) for key in ordered()]
    except (OSError, ValueError, KeyError):
        found = []
    return found if any(key == now for key, _name in found) else [(now, now)] + found


class Options:
    def __init__(self, app):
        self.app = app
        data = state.load(STATE)
        self._data = data if isinstance(data, dict) else {}
        self._unsaved = False
        self._starts = state.settings()
        self._pending = None            # what Preferences has not written yet

    def __getitem__(self, name):
        value = self._data.get(name)
        return value if isinstance(value, bool) else DEFAULTS[name]

    def start(self, name):
        """What the form begins with: ``name`` is one of ``STARTS``."""
        value, usual = self._starts.get(name), STARTS[name]
        if isinstance(usual, bool):
            return value if isinstance(value, bool) else usual
        return value if value in LINKS else usual

    def change(self, values):
        """Set the options in ``values`` and write the file."""
        self._data = data = dict(self._data, version=1, **values)
        self._unsaved = True

        def written(why):
            if why is not None:
                self.app.say(text.t("state.not_saved", why=why), "danger", 6)
            elif self._data is data:
                self._unsaved = False

        self.app.work(state.save, STATE, data, done=written)

    def finish(self, app):
        if self._unsaved:
            self._unsaved = not app.save(STATE, self._data)
        if self._pending is not None:
            why, self._pending = self._store(*self._pending), None
            if why is not None:
                app.save_errors.append(why)

    def ask(self, app, _pane):
        """Options > Confirmations."""
        got = form_dialog(app, text.t("options.confirm.title"), [
            {"id": name, "kind": "check", "label": text.t("options." + name),
             "value": self[name]} for name in DEFAULTS])
        if got is not None:
            self.change({name: got[name] for name in DEFAULTS})

    # ---- Preferences --------------------------------------------------------------------
    def _pages(self, app):
        def note(key):
            return {"kind": "label", "label": text.t(key)}

        panels = [
            {"id": "size", "kind": "radio", "label": text.t("prefs.sizes"), "value": sizes.mode,
             "choices": [(mode, text.t("prefs.size." + mode)) for mode in sizes.MODES]},
            note("prefs.colours")]
        confirm = [note("prefs.ask")] + [
            {"id": name, "kind": "check", "label": text.t("prefs." + name), "value": self[name]}
            for name in DEFAULTS]
        view = app.programs.fields(app) + [
            {"id": "picture", "kind": "select", "label": text.t("prefs.picture"),
             "value": embed.picture_mode(app),
             "choices": [(mode, text.t("prefs.picture." + mode))
                         for mode in embed.picture_modes(app)]},
            note("prefs.associations")]
        operations = [
            {"kind": "label", "label": ""},
            {"kind": "group", "label": text.t("prefs.compare")},
            {"id": "sync_links", "kind": "radio", "label": text.t("cmp.links"),
             "value": self.start("sync_links"),
             "choices": [(value, text.t("cmp.links." + value)) for value in LINKS]},
            {"id": "sync_verify", "kind": "check", "label": text.t("cmp.verify"),
             "value": self.start("sync_verify")}]
        # as the form of the search: no box where there is no choice, a dim one
        # where nobody can tell which mounts are of another machine
        if duplicates._MOUNTS is not None:
            operations += [
                {"kind": "group", "label": text.t("dup.title")},
                {"id": "duplicates_enter_mounts", "kind": "check",
                 "label": text.t("dup.enter_mounts"), "enabled": duplicates._MOUNTS,
                 "value": duplicates._MOUNTS and self.start("duplicates_enter_mounts")}]
        operations.append(note("prefs.begin"))
        screen = [
            {"id": "lang", "kind": "select", "label": i18n.t("menu.language.title"),
             "value": i18n.lang, "choices": app.languages()},
            {"id": "theme", "kind": "select", "label": i18n.t("menu.theme.title"),
             "value": app.theme_key, "choices": _themes(app.theme_key)},
            note("prefs.keys")]
        return [{"title": text.t(title), "fields": fields} for title, fields in (
            ("prefs.page.panels", panels), ("options.confirm.title", confirm),
            ("programs.title", view), ("prefs.page.operations", operations),
            ("prefs.page.screen", screen))]

    def preferences(self, app, _pane):
        """Options > Preferences. OK writes what was changed, Cancel nothing."""
        pages = self._pages(app)
        shown = {f["id"]: f["value"] for page in pages for f in page["fields"] if "id" in f}
        got = form_dialog(app, text.t("prefs.title"), pages=pages, validate=app.programs.wrong)
        if got is None:
            return
        changed = {name for name in shown if got[name] != shown[name]}
        confirm = {name: got[name] for name in DEFAULTS if name in changed}
        if confirm:
            self.change(confirm)
        block = {}
        if "size" in changed:
            app.size_mode.use(got["size"])
            block[SIZES] = got["size"]
        for which in ("viewer", "editor"):
            if changed & {which, which + "_command", which + "_window"}:
                values = app.programs.values(which, got)
                app.programs.hold(values)
                block.update(values)
        starts = {name: got[name] for name in STARTS if name in changed}
        self._starts.update(starts)
        block.update(starts)
        # a form that was open before has its own last values; the new ones count
        app.compares.forget_form(*[name[len("sync_"):] for name in starts
                                   if name.startswith("sync_")])
        if "duplicates_enter_mounts" in starts:
            app.duplicates.forget_form("enter_mounts")
        prefs = []
        if "theme" in changed:
            app.set_theme(got["theme"])
            prefs.append(("theme", got["theme"]))
        if "lang" in changed:
            app.set_lang(got["lang"])
            prefs.append(("lang", got["lang"]))
        picture = got["picture"] if "picture" in changed else None
        if block or picture or prefs:
            self._write((block, picture, prefs))

    def _write(self, what):
        """Write ``(connav block, picture mode, [(key, value)])`` on a worker."""
        if self._pending is not None:       # both in one, the new values last
            block, picture, prefs = self._pending
            what = (dict(block, **what[0]), what[1] or picture, prefs + what[2])
        self._pending = what

        def written(why):
            if why is not None:
                self.app.say(text.t("state.not_saved", why=why), "danger", 6)
                return
            if SIZES in what[0]:
                self.app.size_mode.written(what[0][SIZES])
            if self._pending is what:
                self._pending = None

        self.app.work(self._store, *what, done=written)

    def _store(self, block, picture, prefs):
        """None, or why a part was not written."""
        with state.LOCK:
            why = state.change_settings(block) if block else None
            if picture is not None:
                why = embed.settings.set_picture_mode(picture) or why
            # after the block: a config file that it made takes these too
            for key, value in prefs:
                self.app._save_pref(key, value)
        return why


def register(app):
    app.options = Options(app)
    app.save_hooks.append(app.options.finish)
    app.add_command("options.preferences", app.options.preferences, menu="options/05",
                    scope="panels")
    app.add_command("options.confirm", app.options.ask, menu="options/30", scope="panels")
