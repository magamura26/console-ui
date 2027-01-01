"""The help of F1: which pages there are, and which one belongs to the screen.

The pages are Markdown below ``help/<language>`` of this package, read and
shown by ``console_ui.help_window``. ``help/context.json`` says where the help
opens: a name -> ``"page.md#heading"``. The names are those of the texts
``help.page.*`` and ``help.win.*``; ``names`` lists the ones ConNAV asks for.
The first of these that the table has is taken:

1. the dialog in front, by the command that opened it (``DIALOGS``);
2. the window in front, by its class;
3. the screen: the two panels, or a folder window of the desk.

The page ``bindings.md`` is made at run time: every command with the keys the
user has now. Other pages link to it as to a page of the folder.

A package without a page has the help of before: ``ConnavApp.help_rows``.
"""
import re

from console_ui.help_window import HelpBook

from .. import text

__all__ = ["BINDINGS", "DIALOGS", "OWN_KEYS", "WINDOWS", "bindings", "book", "here", "names",
           "of_dialog"]

#: The page that is made at run time.
BINDINGS = "bindings.md"

#: What a dialog is about: the command that opened it, or the group of that
#: command (what stands before the dot), -> the name in the table.
DIALOGS = {
    "file": "help.page.copy", "folder": "help.page.copy",
    "file.delete": "help.page.delete", "file.wipe": "help.page.delete",
    "archive": "help.page.archive",
    "find": "help.page.find", "found": "help.page.find", "folder.find": "help.page.find",
    "file.multi_rename": "help.page.rename",
    "file.attributes": "help.page.attributes", "file.checksum": "help.page.attributes",
    "file.verify": "help.page.attributes",
    "file.properties": "help.page.properties", "doc.info": "help.page.properties",
    "compare": "help.page.compare", "cmp": "help.page.compare",
    "temp": "help.page.temp",
    "shell": "help.page.shell", "line": "help.page.shell", "usermenu": "help.page.shell",
    "file.view": "help.page.viewers", "file.edit": "help.page.viewers",
    "file.view_other": "help.page.viewers", "file.edit_other": "help.page.viewers",
    "file.system": "help.page.viewers", "doc": "help.page.viewers",
    "history.files": "help.page.viewers", "options.programs": "help.page.viewers",
    "options.associations": "help.page.viewers",
    "desk": "help.page.layouts", "layout": "help.page.layouts",
    "sftp": "help.page.sftp", "remote": "help.page.sftp",
    "view": "help.page.around", "select": "help.page.around",
    "pane": "help.page.places", "hotlist": "help.page.places", "bookmark": "help.page.places",
    "history": "help.page.places",
    "options": "help.page.options", "options.preferences": "help.page.preferences",
    "duplicates": "help.win.DuplicatesWindow", "dup": "help.win.DuplicatesWindow",
    "jobs": "help.win.JobsWindow",
}
#: The name to ask for when the table does not have the first one.
_ELSE = {"help.page.properties": "help.page.attributes",
         "help.page.preferences": "help.page.options"}
#: Dialogs in which F1 may be a key of the user's own.
OWN_KEYS = ("usermenu.show",)

#: The class of the widget in front -> the name in the table.
WINDOWS = {name: "help.win." + name for name in (
    "CompareWindow", "PairWindow", "DuplicatesWindow", "ResultsWindow", "JobsWindow",
    "TerminalWindow", "RemoteWindow", "DocumentWindow")}
WINDOWS.update(SessionWindow=WINDOWS["TerminalWindow"], RemoteSession=WINDOWS["RemoteWindow"],
               QuickWindow=WINDOWS["DocumentWindow"])
#: The screens, without and with the desk, and what both are.
PANELS, DESK, PANES = "help.win.CommanderPanels", "help.win.PaneWindow", "help.win.panes"


def names():
    """Every name of the table that ConNAV asks for: those of the dialogs, of
    the windows and of the screens."""
    return list(dict.fromkeys([*DIALOGS.values(), *WINDOWS.values(), PANELS, DESK, PANES]))


def of_dialog(command):
    """The names for a dialog that the command ``command`` opened, the best one
    first; none for a command without a page."""
    name = DIALOGS.get(command) or DIALOGS.get(command.partition(".")[0])
    return () if name is None else (name, _ELSE[name]) if name in _ELSE else (name,)


def here(app):
    """The names to ask for without a dialog, the best one first."""
    window = WINDOWS.get(type(app.front).__name__)
    return (() if window is None else (window,)) + (DESK if app.desk_mode.on else PANELS, PANES)


def book(app):
    """The pages in the language of ConNAV; False when there is none."""
    return HelpBook(app.HELP_SOURCE, lang=text.language, extra={BINDINGS: lambda: bindings(app)})


_MARKS = re.compile(r"([\\`*_~\[\]<>&|!#])")


def _plain(said):
    """``said`` as Markdown that reads as it is."""
    return _MARKS.sub(r"\\\1", said)


def bindings(app):
    """The page with every command and its keys, as Markdown."""
    blocks, bare, others, kinds = app.key_blocks()
    out = ["# " + _plain(text.t("help.bindings")), "", _plain(text.t("help.bindings.about"))]

    def table(heading, ids, level="##"):
        out.extend(["", "%s %s" % (level, _plain(heading)), "",
                    "| %s | %s |" % (_plain(text.t("help.bindings.key")),
                                     _plain(text.t("help.bindings.what"))), "|---|---|"])
        for aid in ids:
            keys, title = app.key_entry(aid)
            out.append("| %s | %s |" % (_plain(keys), _plain(title)))

    for name, ids in blocks.items():
        table(text.t("help." + (name or "keys")), ids)
    if bare:
        table(text.t("help.no_key"), bare)
    for heading, found in ((text.t("help.others"), others), (text.t("help.library"), kinds)):
        if found:
            out.extend(["", "## " + _plain(heading)])
            for name, ids in found:
                table(name, ids, "###")
    unsent = app.unsent_lines()
    if unsent:
        out.extend(["", "## " + _plain(text.t("help.unsent")), ""])
        out.extend("- " + _plain(line) for line in unsent)
    return "\n".join(out) + "\n"
