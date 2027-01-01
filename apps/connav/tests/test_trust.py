"""Who may say that the user chose a place. ``places.PICKED`` lets a place on
another machine be looked at without a question, and so do ``places.NAMED`` and
what ``places.typed`` and ``fileops.start_of`` give. Every use of them is in the
table below, counted, with the reason why the place is one the user chose. A
row of a temp panel is not one by itself: ``TempList.trust`` answers for it."""
import ast
import unittest

from test_no_files import modules, nodes, taken_of

#: What lets a place be looked at without a question.
TRUSTS = ("PICKED", "NAMED", "typed", "start_of")
#: {module: {function: why the place is a chosen one}}. A use of anything else
#: than one ``PICKED`` is said in front of the reason, in brackets.
CHOSEN = {
    "app.py": {
        "ConnavApp.open_first": "[PICKED NAMED] the folder the program was started in, and "
                                "the ones its command line names"},
    "core/places.py": {
        "": "[PICKED NAMED] the definition",
        "typed": "[PICKED NAMED NAMED] a text that was typed; it may have no root",
        "way.look": "[NAMED] only compared with what the caller says"},
    "features/_import.py": {
        "_read.read": "the file picked in the file dialog"},
    "features/_outside.py": {
        "Outside._mode": "the private folder, or what its caller says",
        "Outside.begin.look": "the state folder",
        "Outside._made_it": "the private copy",
        "Outside._look": "the private copy; None without one"},
    "features/_save.py": {
        "Saver.save_as": "the open file, whose question came when it was opened"},
    "features/archive.py": {
        "extract.ask": "[start_of] what the field of the destination begins with",
        "pack": "[PICKED start_of] the folder of the panel; a temp panel has none and gets an "
                "error"},
    "features/attributes.py": {
        "_Dialog.follow.following": "what is no row; a row by TempList.trust"},
    "features/checksum.py": {
        "_verified.show": "picked in the list of the results, of files the job has read"},
    "features/compare.py": {
        "Places.meant": "[typed] the text of the field",
        "sides_of": "the open folders of the panels; None while one waits",
        "send_to_panel.placed": "a temp panel itself"},
    "features/deskmode.py": {
        "Layouts._folders": "[NAMED NAMED] the folders the command line names"},
    "features/dnd.py": {
        "DragAndDrop.on_pane": "the open folder; a row, which has a name, gets None",
        "DragAndDrop._offer": "the open folder of the panel"},
    "features/fileops.py": {
        "start_of": "[PICKED PICKED] the open folder of the other panel; None while that waits",
        "ask_destination": "picked in the list of the destinations",
        "ask_destination.place": "[typed] the text of the field",
        "Known.took": "picked in the file dialog",
        "folder_field.place": "[typed] the text of the field",
        "make_folder": "[typed] the text of the field",
        "transfer": "[start_of] what the field of the destination begins with",
        "link": "[start_of] what the field of the destination begins with"},
    "features/find.py": {
        "Searches.go": "[PICKED PICKED] a result, whose folder the search has read",
        "Searches.open": "a result, whose folder the search has read",
        "Searches.to_panel": "a temp panel itself"},
    "features/history.py": {
        "FolderHistory.show": "picked in the list of the folders that were shown"},
    "features/hotlist.py": {
        "Hotlist.go_bookmark": "a bookmark of the user",
        "Hotlist.show": "picked in the list of the bookmarks"},
    "features/jobs.py": {
        "Leftovers._delete.look": "marked in a list that shows the whole text",
        "Leftovers.put_back": "the row of that list under the cursor"},
    "features/nav.py": {
        "choose_place": "picked in the list of the drives and places"},
    "features/rename.py": {
        "_look": "[PICKED PICKED] the folder of the panel; None when one of the rows waits"},
    "features/sessions.py": {
        "Sessions._arrive": "a folder of a site the user connected himself: picked in a list, "
                            "typed behind the prefix, or Enter on its panel"},
    "features/shell.py": {
        "entered": "[typed NAMED] the folder of a cd that was typed; without one, the home folder",
        "_go_there": "[NAMED typed] the folder of a cd that was typed on a site, of that server; "
                     "without one, its home folder there",
        "_open_archive.go": "[typed] what was typed behind the prefix",
        "_place": "[typed] what was typed behind the prefix"},
    "features/temp.py": {
        "TempList.trust": "a row the user said yes to",
        "TempList.add": "only to tell the rows from the other places",
        "TempList.ask_go": "a temp panel itself",
        "TempList._fill.shown": "a temp panel itself",
        "TempList.prefix": "a temp panel itself",
        "TempList.write": "a name in the open folder of the other panel"},
    "features/usermenu.py": {
        "edit.ready": "the state file with the menu",
        "edit.then": "the state file with the menu"},
    "features/view_edit.py": {
        "FileHistory.show": "picked in the list of the files that were opened"},
}


def called(node):
    """The last name of what ``node`` calls, else None."""
    func = node.func if isinstance(node, ast.Call) else None
    return getattr(func, "attr", getattr(func, "id", None))


def named(node, name):
    """Does ``node`` name ``name``: alone, of a module, or in an import?"""
    return isinstance(node, ast.Attribute) and node.attr == name or \
        isinstance(node, ast.Name) and node.id == name or \
        isinstance(node, ast.alias) and node.name == name


def uses(module, tree):
    """``(function, one of TRUSTS)`` of every use. ``typed`` is also the name
    of other things, so it counts where it is taken from ``places``."""
    for within, node in nodes(tree):
        for name in TRUSTS:
            if named(node, name) and not (
                    name == "typed" and module != "core/places.py" and not (
                        isinstance(node, ast.alias) or isinstance(node, ast.Attribute)
                        and ast.unparse(node.value) == "places")):
                yield within, name, node


class Trust(unittest.TestCase):
    def test_who_says_that_the_user_chose(self):
        found, want = {}, {}
        for module, tree in modules():
            for within, name, _node in uses(module, tree):
                if not (module == "features/fileops.py" and (within, name) == ("", "start_of")):
                    found.setdefault((module, within), []).append(name)
        for module, who in CHOSEN.items():
            for within, why in who.items():
                want[module, within] = sorted(why[1:].split("]")[0].split()) \
                    if why.startswith("[") else ["PICKED"]
        self.assertEqual({key: sorted(names) for key, names in found.items()}, want)

    def test_places_has_no_other_name(self):
        """So that nothing of it is taken under a name nobody looks for."""
        for module, tree in modules():
            self.assertEqual(taken_of(tree, "places")[1], set(), module)
        for line in ("p = places", "getattr(places, 'PIC' + 'KED')", "vars(places)",
                     "from ..core import places as p", "def f(p=places): p"):
            before = "" if " as " in line else "from ..core import places\n"
            self.assertTrue(taken_of(ast.parse(before + line), "places")[1], line)

    def test_nobody_goes_round_the_name(self):
        """The value is written once, and nothing is asked for by a text."""
        for module, tree in modules():
            for within, node in nodes(tree):
                if module != "core/places.py" and isinstance(node, ast.Constant):
                    self.assertNotIn(node.value, ("picked", "PICKED"),
                                     "%s: %s" % (module, within))

    def test_a_row_is_not_picked_by_itself(self):
        """Where the place of a row is asked for, ``PICKED`` is only what
        ``trust`` gives back for what is no row."""
        for module, tree in modules():
            rows = {within for within, node in nodes(tree) if called(node) == "real"}
            asked = {id(arg) for _within, node in nodes(tree) if called(node) == "trust"
                     for arg in node.args}
            for within, name, node in uses(module, tree):
                if within in rows and id(node) not in asked:
                    self.assertEqual((module, within, name),
                                     ("features/dnd.py", "DragAndDrop.on_pane", "PICKED"))

    def test_who_tells_the_engine_of_a_yes(self):
        """The yes to a row is written down where the question was, and what the
        engine is told goes through ``TempPanels``."""
        found = {}
        for module, tree in modules():
            for within, node in nodes(tree):
                name = called(node)
                if name == "confirm" and ast.unparse(node.func).endswith("panels.confirm") or \
                        name in ("temp_add", "temp_set", "temp_confirm"):
                    found.setdefault((module, within), []).append(name)
        self.assertEqual(found, {
            ("features/temp.py", "TempList.confirm.looked"): ["confirm"],
            ("core/temp.py", "TempPanels.confirm"): ["temp_confirm"],
            ("core/temp.py", "TempPanels.set"): ["temp_set"],
            ("core/temp.py", "TempPanels.add"): ["temp_add"]})

    def test_a_yes_is_said_in_plain_words(self):
        """``*`` and ``**`` would hide it."""
        for module, tree in modules():
            for within, node in nodes(tree):
                if called(node) in ("temp_add", "temp_set", "temp_confirm", "confirm") or \
                        called(node) == "add" and isinstance(node.func, ast.Attribute) \
                        and ast.unparse(node.func) != "self.actions.add":
                    self.assertFalse([arg for arg in node.args if isinstance(arg, ast.Starred)]
                                     + [arg for arg in node.keywords if arg.arg is None],
                                     "%s: %s: %s" % (module, within, ast.unparse(node)))

    def test_one_place_puts_rows_into_a_temp_panel(self):
        found = {(module, within) for module, tree in modules() for within, node in nodes(tree)
                 if called(node) == "add" and isinstance(node.func, ast.Attribute)
                 and named(node.func.value, "panels")}
        self.assertEqual(found, {("features/temp.py", "TempList.add"),
                                 # with no yes
                                 ("features/temp.py", "TempList._fill.put"),
                                 ("features/temp.py", "TempList._read_one")})

    #: {function that adds with a yes: the locations}. A waiting row that comes
    #: as the place it stands for would be confirmed by it, so they are what a
    #: panel shows (``tmp:<n>/<name>`` for a row), or what a search has read.
    SAID_YES = {
        ("features/compare.py", "send_to_panel.placed"): "found",
        ("features/dnd.py", "DragAndDrop.on_pane"): "load.sources",
        ("features/fileops.py", "_send"): "sources",
        ("features/find.py", "Searches.to_panel"): "found",
        ("features/temp.py", "TempList.send"): "sources"}

    #: Where those functions ask for the place of a row all the same, called or
    #: handed on; none of it is added.
    LOOKED_AT = {
        ("features/dnd.py", "DragAndDrop.on_pane"): ["app.temp.real"],     # what it was dropped on
        ("features/fileops.py", "_send"): ["app.temp.real"]}            # to unmark it afterwards

    def test_no_place_of_a_row_is_added_with_a_yes(self):
        found, read = {}, set()
        for module, tree in modules():
            for within, node in nodes(tree):
                if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                    continue
                if (called(node) == "add" and named(node.func.value, "temp")
                        or ast.unparse(node.func) == "self.add" and module == "features/temp.py") \
                        and (len(node.args) > 2 or any(k.arg == "confirmed" for k in node.keywords)):
                    found[module, within] = ast.unparse(node.args[1])
                if called(node) in ("rows", "saved") and named(node.func.value, "panels"):
                    read.add(module)
        self.assertEqual(found, self.SAID_YES)
        # who reads the rows themselves is the list of the panels, and adds none of them
        self.assertEqual(read, {"features/temp.py"})
        places_of_rows = {}
        for module, tree in modules():
            for within, node in nodes(tree):
                for key in found:
                    if key[0] == module and (within + ".").startswith(key[1] + ".") and any(
                            named(node, name) for name in ("real", "saved", "rows", "path")):
                        places_of_rows.setdefault(key, []).append(ast.unparse(node))
        self.assertEqual(places_of_rows, self.LOOKED_AT)


if __name__ == "__main__":
    unittest.main()
