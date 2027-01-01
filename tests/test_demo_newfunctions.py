"""
The functions the framework gained since 1.0.1, and where the demo shows them.

``NEW`` lists every public function, class, keyword or theme key that is new
since 1.0.1 (the "Unreleased" part of CHANGELOG.md and the commit that added
cell edges, the edge window frame and the shell window). Each one is shown on
a demo page (``SHOWN``: the file and the token it uses, read with ``ast`` so a
word in a comment or a docstring does not count) or is in ``NOT_SHOWN`` with
the reason. A new name in neither fails here.

The rest checks what the added demo pieces do: "Save as my theme" on the theme
parts page writes one file into the user's theme folder and nothing else, the
custom modal ends through ``finished``, the cell edges sample marks its cells,
and the file viewer of the file commander takes line numbers and visible
spaces. Headless: nothing reaches a terminal.
"""
import ast
import importlib
import os
import shutil
import sys
import tempfile
import types
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "tests"))

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

import demo  # noqa: E402
import demo_pagecheck as check  # noqa: E402
from console_ui import i18n, themes  # noqa: E402
from console_ui.screen import EDGE_BOTTOM, EDGE_LEFT, EDGE_RIGHT, EDGE_TOP  # noqa: E402
from demo.features import dialogs, themeparts  # noqa: E402

DEMO = os.path.join(REPO, "demo")


def _has(module, dotted):
    """Is ``module.dotted`` there?"""
    obj = importlib.import_module(module)
    for name in dotted.split("."):
        if not hasattr(obj, name):
            return False
        obj = getattr(obj, name)
    return True


def _kwarg(module, dotted, kw):
    """Does the function ``module.dotted`` take the keyword ``kw``?"""
    import inspect
    obj = importlib.import_module(module)
    for name in dotted.split("."):
        obj = getattr(obj, name)
    return kw in inspect.signature(obj).parameters


def _list_option(name):
    """Does a ``FileList`` have the option ``name``? Set per instance."""
    from console_ui.widgets_files import FileList
    return hasattr(FileList(0, 0, 10, 3), name)


def _frame_kind(kind):
    from console_ui.widgets_window import Window
    return kind in Window.FRAMES


#: name -> (is it in the framework?, the token a demo file uses for it).
#: A token is an identifier or attribute name, ``a.b`` for an attribute of a
#: name, ``kw:name`` for a keyword argument, ``str:text`` for a string.
NEW = {
    "themes.PARTS": (lambda: _has("console_ui.themes", "PARTS"), "themes.PARTS"),
    "themes.part()": (lambda: _has("console_ui.themes", "part"), "themes.part"),
    "themes.part_names()": (lambda: _has("console_ui.themes", "part_names"),
                            "themes.part_names"),
    "themes.slots_of()": (lambda: _has("console_ui.themes", "slots_of"), "themes.slots_of"),
    "themes.register_part()": (lambda: _has("console_ui.themes", "register_part"),
                               "themes.register_part"),
    "themes.part_origin()": (lambda: _has("console_ui.themes", "part_origin"),
                             "themes.part_origin"),
    "themes.check_parts()": (lambda: _has("console_ui.themes", "check_parts"),
                             "themes.check_parts"),
    "themes.like_of()": (lambda: _has("console_ui.themes", "like_of"), "themes.like_of"),
    "themes.kind_part()": (lambda: _has("console_ui.themes", "kind_part"), "themes.kind_part"),
    "dialogs.draw_message_box()": (lambda: _has("console_ui.dialogs", "draw_message_box"),
                                   "draw_message_box"),
    "dialogs.message_box_size()": (lambda: _has("console_ui.dialogs", "message_box_size"),
                                   "message_box_size"),
    "dialogs.draw_toast()": (lambda: _has("console_ui.dialogs", "draw_toast"), "draw_toast"),
    "dialogs.toast_width()": (lambda: _has("console_ui.dialogs", "toast_width"), "toast_width"),
    "themes.user_dir()": (lambda: _has("console_ui.themes", "user_dir"), "themes.user_dir"),
    "themes.refresh()": (lambda: _has("console_ui.themes", "refresh"), "themes.refresh"),
    "themes.dump_theme()": (lambda: _has("console_ui.themes", "dump_theme"),
                            "themes.dump_theme"),
    "themes.save_theme()": (lambda: _has("console_ui.themes", "save_theme"),
                            "themes.save_theme"),
    "THEMES.rescan()": (lambda: _has("console_ui.themes", "ThemeMap.rescan"), "rescan"),
    "Palette.parts": (lambda: "parts" in themes.Palette.__slots__, "parts"),
    'theme file key "parts"': (lambda: _has("console_ui.themes", "check_parts"),
                               "str:demoSide"),
    "Widget.PART": (lambda: _has("console_ui.widgets", "Widget.PART"), "PART"),
    "Widget.part": (lambda: _has("console_ui.widgets", "Widget.part"), "part"),
    "Screen.edges()": (lambda: _has("console_ui.screen", "Screen.edges"), "edges"),
    "Screen.edge_cells()": (lambda: _has("console_ui.screen", "Screen.edge_cells"),
                            "edge_cells"),
    "EDGE_TOP": (lambda: _has("console_ui", "EDGE_TOP"), "EDGE_TOP"),
    "EDGE_BOTTOM": (lambda: _has("console_ui", "EDGE_BOTTOM"), "EDGE_BOTTOM"),
    "EDGE_LEFT": (lambda: _has("console_ui", "EDGE_LEFT"), "EDGE_LEFT"),
    "EDGE_RIGHT": (lambda: _has("console_ui", "EDGE_RIGHT"), "EDGE_RIGHT"),
    'Window frame="edge"': (lambda: _frame_kind("edge"), "str:edge"),
    'Window frame="none"': (lambda: _frame_kind("none"), "str:none"),
    'Window frame="rule"': (lambda: _frame_kind("rule"), "str:rule"),
    'Window frame="box"': (lambda: _frame_kind("box"), "str:box"),
    "Window.FRAMES": (lambda: _has("console_ui.widgets_window", "Window.FRAMES"), "FRAMES"),
    "Window.content_rect()": (lambda: _has("console_ui.widgets_window", "Window.content_rect"),
                              "content_rect"),
    "App.shell_window()": (lambda: _has("console_ui.app", "App.shell_window"), "shell_window"),
    "App.set_hover()": (lambda: _has("console_ui.app", "App.set_hover"), "set_hover"),
    "App.modal(finished=)": (lambda: _kwarg("console_ui.app", "App.modal", "finished"),
                             "kw:finished"),
    "FileViewer.line_numbers": (lambda: _has("console_ui.widgets_view",
                                             "FileViewer.line_numbers"), "line_numbers"),
    "FileViewer.show_whitespace": (lambda: _has("console_ui.widgets_view",
                                                "FileViewer.show_whitespace"),
                                   "show_whitespace"),
    "FileViewer.selection": (lambda: _has("console_ui.widgets_view", "FileViewer.selection"),
                             "selection"),
    "folder_tree.FolderTree": (lambda: _has("console_ui.folder_tree", "FolderTree"),
                               "FolderTree"),
    "contheme (the theme builder)": (lambda: os.path.isdir(os.path.join(REPO, "apps",
                                                                        "contheme")),
                                     "str:contheme"),
    "logo.names()": (lambda: _has("console_ui.logo", "names"), "logo.names"),
    "logo.sizes()": (lambda: _has("console_ui.logo", "sizes"), "logo.sizes"),
    "logo.cells()": (lambda: _has("console_ui.logo", "cells"), "logo.cells"),
    "logo.fit()": (lambda: _has("console_ui.logo", "fit"), "logo.fit"),
    "logo.Logo": (lambda: _has("console_ui.logo", "Logo"), "logo.Logo"),
    "App.LOGO": (lambda: _has("console_ui.app", "App.LOGO"), "LOGO"),
    "App.about_lines()": (lambda: _has("console_ui.app", "App.about_lines"), "about_lines"),
    "buttons_box(logo=)": (lambda: _kwarg("console_ui.dialogs", "buttons_box", "logo"),
                           "kw:logo"),
    "pathfield.PathField": (lambda: _has("console_ui.pathfield", "PathField"), "PathField"),
    "pathfield.resolve()": (lambda: _has("console_ui.pathfield", "resolve"), "resolve"),
    "pathfield.probe()": (lambda: _has("console_ui.pathfield", "probe"), "probe"),
    "pathfield.matches()": (lambda: _has("console_ui.pathfield", "matches"), "matches"),
    "places (module)": (lambda: _has("console_ui.places", "known_folders"), "places"),
    "App.file_dialog(name=)": (lambda: _kwarg("console_ui.app", "App.file_dialog", "name"),
                               "kw:name"),
    "App.file_dialog(ask_overwrite=)": (lambda: _kwarg("console_ui.app", "App.file_dialog",
                                                       "ask_overwrite"), "kw:ask_overwrite"),
    "App.recent_folders": (lambda: _has("console_ui.app", "App.recent_folders"),
                           "recent_folders"),
    "FolderTree(roots=)": (lambda: _kwarg("console_ui.folder_tree", "FolderTree", "roots"),
                           "kw:roots"),
    "FolderTree(hidden=)": (lambda: _kwarg("console_ui.folder_tree", "FolderTree", "hidden"),
                            "kw:hidden"),
    "FileList.border": (lambda: _list_option("border"), "border"),
    "FileList.short_sizes": (lambda: _list_option("short_sizes"),
                             "short_sizes"),
    "FileList.dir_slash": (lambda: _list_option("dir_slash"),
                           "dir_slash"),
    "LocalDirSource(dot_hidden=)": (lambda: _kwarg("console_ui.filesource", "LocalDirSource",
                                                   "dot_hidden"), "kw:dot_hidden"),
    "LocalDirSource.wait()": (lambda: _has("console_ui.filesource", "LocalDirSource.wait"),
                              "wait"),
}

#: name -> the demo file (below demo/) that shows it.
SHOWN = {
    "themes.PARTS": "features/themeparts.py",
    "themes.part_names()": "features/themeparts.py",
    "themes.slots_of()": "features/themeparts.py",
    "themes.register_part()": "features/themeparts.py",
    "themes.part_origin()": "features/themeparts.py",
    "themes.check_parts()": "features/themeparts.py",
    "themes.like_of()": "features/themeparts.py",
    "themes.kind_part()": "features/themeparts.py",
    "dialogs.draw_message_box()": "features/themeparts.py",
    "dialogs.message_box_size()": "features/themeparts.py",
    "dialogs.draw_toast()": "features/themeparts.py",
    "dialogs.toast_width()": "features/themeparts.py",
    "themes.user_dir()": "features/themeparts.py",
    "themes.refresh()": "features/themeparts.py",
    "themes.dump_theme()": "features/themeparts.py",
    "themes.save_theme()": "features/themeparts.py",
    "Palette.parts": "features/themeparts.py",
    'theme file key "parts"': "features/themeparts.py",
    "Widget.PART": "features/themeparts.py",
    "Widget.part": "features/themeparts.py",
    "Screen.edges()": "features/containers.py",
    "EDGE_TOP": "features/containers.py",
    "EDGE_BOTTOM": "features/containers.py",
    "EDGE_LEFT": "features/containers.py",
    "EDGE_RIGHT": "features/containers.py",
    'Window frame="edge"': "lab/desktop.py",
    'Window frame="none"': "lab/desktop.py",
    'Window frame="rule"': "lab/desktop.py",
    'Window frame="box"': "lab/desktop.py",
    "App.shell_window()": "features/system.py",
    "App.set_hover()": "features/dialogs.py",
    "App.modal(finished=)": "features/dialogs.py",
    "FileViewer.line_numbers": "usecases/files.py",
    "FileViewer.show_whitespace": "usecases/files.py",
    "contheme (the theme builder)": "features/themeparts.py",
    "logo.names()": "features/pictures.py",
    "logo.sizes()": "features/pictures.py",
    "logo.Logo": "features/pictures.py",
    "pathfield.PathField": "features/dialogs.py",
    "App.file_dialog(name=)": "features/dialogs.py",
    "App.file_dialog(ask_overwrite=)": "features/dialogs.py",
}

#: name -> why no demo source names it.
NOT_SHOWN = {
    "themes.part()": "every widget of both columns of the theme parts page calls it when it "
                     "draws; the page shows its result and its origin with part_origin(), "
                     "which returns the same value",
    "THEMES.rescan()": "themes.refresh() is THEMES.rescan(); the theme parts page calls "
                       "refresh() after it saves",
    "Screen.edge_cells()": "read by the transports that paint the side lines; a page has "
                           "nothing to do with it",
    "Window.FRAMES": "the desktop page cycles through the five frames in its own order with F4",
    "Window.content_rect()": "Desk places a window's child with it; F4 on the desktop page "
                             "shows the child size it gives",
    "FileViewer.selection": "a byte range a program sets from outside (a comparison); the "
                            "viewer's own search shows the same highlight in the file "
                            "commander (F3, then /)",
    "folder_tree.FolderTree": "the paged, cancellable tree inside app.file_dialog(mode='dir'), "
                              "which the dialogs page opens with its Folder button; double "
                              "click in Open and Save is there too",
    "logo.cells()": "the packed cells Logo paints and the About box draws; the Logos tab "
                    "of the pictures page shows them through Logo",
    "logo.fit()": "a helper for a program that places a logo in a space of its own; the "
                  "demo's logos have a fixed size and the About box picks its own",
    "App.about_lines()": "demo/app.py overrides it (a definition, which the token walk does "
                         "not count) with its four lines; About in the system menu shows them",
    "App.LOGO": "the demo keeps the default, ConsoleUI, which its About box (F10, the "
                "first menu) shows",
    "buttons_box(logo=)": "App.about passes LOGO through it; the demo opens About from the "
                          "system menu",
    "pathfield.resolve()": "PathField.path is its result; the dialogs page's field and the "
                           "path fields of its form use it",
    "pathfield.probe()": "PathField and the file dialogs call it on a worker; the mark of "
                         "the dialogs page's field shows its answer",
    "pathfield.matches()": "PathField calls it for its completion, which typing into the "
                           "dialogs page's field shows",
    "places (module)": "the file dialogs read it: the places column of the Open dialog, "
                       "which the dialogs page opens with its Open button",
    "App.recent_folders": "the demo leaves it None, so that it writes no record of the "
                          "folders a visitor chose from",
    "FolderTree(roots=)": "the folder picker passes the drives; the dialogs page opens it "
                          "with its Folder button",
    "FolderTree(hidden=)": "the folder picker sets it on its tree, and Alt+. there switches "
                           "what shows",
    "FileList.border": "the Open and Save dialogs turn the frame of their list off",
    "FileList.short_sizes": "the Size column of the Open and Save dialogs shows it",
    "FileList.dir_slash": "the folder names in the Open and Save dialogs show it",
    "LocalDirSource(dot_hidden=)": "the Open and Save dialogs set it, so that their hidden "
                                   "switch covers dot names on Windows too",
    "LocalDirSource.wait()": "the Open and Save dialogs call it, so that a local folder "
                             "appears at once",
}


def demo_tokens(path):
    """Every token of one demo file (see ``NEW``)."""
    with open(path, encoding="utf-8") as fh:
        tree = ast.parse(fh.read(), path)
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.alias):
            out.add(node.name.rsplit(".", 1)[-1])
            if node.asname:
                out.add(node.asname)
        elif isinstance(node, ast.Name):
            out.add(node.id)
        elif isinstance(node, ast.Attribute):
            out.add(node.attr)
            if isinstance(node.value, ast.Name):
                out.add(node.value.id + "." + node.attr)
        elif isinstance(node, ast.keyword) and node.arg:
            out.add("kw:" + node.arg)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            out.add("str:" + node.value)
    return out


class ListTests(unittest.TestCase):
    def test_every_name_is_shown_or_has_a_reason(self):
        for name in NEW:
            with self.subTest(name=name):
                self.assertTrue((name in SHOWN) != (name in NOT_SHOWN),
                                "%s must be in exactly one of SHOWN and NOT_SHOWN" % name)
        self.assertEqual(sorted(set(SHOWN) | set(NOT_SHOWN)), sorted(NEW))

    def test_every_name_is_in_the_framework(self):
        for name, (exists, _token) in NEW.items():
            with self.subTest(name=name):
                self.assertTrue(exists(), name)

    def test_every_shown_name_is_in_its_demo_file(self):
        for name, rel in SHOWN.items():
            with self.subTest(name=name):
                tokens = demo_tokens(os.path.join(DEMO, *rel.split("/")))
                self.assertIn(NEW[name][1], tokens, "%s not in demo/%s" % (name, rel))

    def test_every_reason_is_a_sentence(self):
        for name, reason in NOT_SHOWN.items():
            with self.subTest(name=name):
                self.assertGreater(len(reason.split()), 4)


# --------------------------------------------------------------------------- #
def _tree(folder):
    """``{relative path: (size, mtime_ns)}`` of every file below ``folder``."""
    out = {}
    for base, _dirs, files in os.walk(folder):
        for fname in files:
            path = os.path.join(base, fname)
            st = os.stat(path)
            out[os.path.relpath(path, folder)] = (st.st_size, st.st_mtime_ns)
    return out


BUNDLED = os.path.join(os.path.dirname(os.path.abspath(themes.__file__)), "themes")


class SaveTests(unittest.TestCase):
    """"Save as my theme" writes only into a temporary CONUI_THEMES_DIR."""

    def setUp(self):
        i18n.reset()
        self.saved_env = os.environ.get("CONUI_THEMES_DIR")
        self.folder = tempfile.mkdtemp(prefix="conui-demo-save-")
        self.bundled = _tree(BUNDLED)

    def tearDown(self):
        if self.saved_env is None:
            os.environ.pop("CONUI_THEMES_DIR", None)
        else:
            os.environ["CONUI_THEMES_DIR"] = self.saved_env
        themes.refresh()                       # the saved theme leaves THEMES again
        shutil.rmtree(self.folder, ignore_errors=True)
        i18n.reset()
        self.assertEqual(_tree(BUNDLED), self.bundled, "the bundled folder changed")

    def build(self):
        app = demo.build(100, 30, static=True, page="themeparts")
        check.frame(app)
        return app

    def test_save_writes_one_file_that_loads(self):
        os.environ["CONUI_THEMES_DIR"] = self.folder
        app = self.build()
        with mock.patch.object(app, "toast") as toast:
            path = themeparts.save_mine(app)
        self.assertEqual(os.listdir(self.folder), [themeparts.DEMO_THEME_KEY + ".json"])
        self.assertEqual(path, os.path.join(self.folder, themeparts.DEMO_THEME_KEY + ".json"))
        loaded = themes.load_theme(path)
        self.assertEqual(loaded.parts["demoSide"], themeparts.DEMO_PARTS["demoSide"])
        self.assertEqual(loaded.parts["button"]["bg"], "accent")
        self.assertIn(themeparts.DEMO_THEME_KEY, themes.THEMES)       # refresh() listed it
        self.assertEqual(toast.call_args[0][1], "success")
        self.assertIn(path, toast.call_args[0][0])
        themeparts.save_mine(app)                                     # again: the same file
        self.assertEqual(os.listdir(self.folder), [themeparts.DEMO_THEME_KEY + ".json"])

    def test_the_button_saves(self):
        os.environ["CONUI_THEMES_DIR"] = self.folder
        app = self.build()
        button = app.pm.current.save_button
        self.assertIsNotNone(check.frame(app).find(i18n.t("demo.themeparts.save")))
        with mock.patch.object(app, "toast"):
            button.on_activate(app)
        self.assertEqual(os.listdir(self.folder), [themeparts.DEMO_THEME_KEY + ".json"])

    def test_no_folder_writes_nothing(self):
        os.environ["CONUI_THEMES_DIR"] = ""
        app = self.build()
        with mock.patch.object(app, "toast") as toast:
            self.assertIsNone(themeparts.save_mine(app))
        self.assertEqual(toast.call_args[0], (i18n.t("demo.themeparts.save.nofolder"), "warning"))
        self.assertEqual(os.listdir(self.folder), [])
        self.assertNotIn(themeparts.DEMO_THEME_KEY, themes.THEMES)

    def test_the_bundled_folder_is_refused(self):
        os.environ["CONUI_THEMES_DIR"] = BUNDLED
        app = self.build()
        with mock.patch.object(app, "toast") as toast, \
                mock.patch.object(themes, "save_theme") as save:
            self.assertIsNone(themeparts.save_mine(app))
        save.assert_not_called()
        self.assertEqual(toast.call_args[0][1], "warning")

    def test_the_builder_is_named_and_not_started(self):
        app = self.build()
        frame = check.frame(app)
        self.assertIsNotNone(frame.find(themeparts.BUILDER_COMMAND))
        with open(themeparts.__file__, encoding="utf-8") as fh:
            source = fh.read()
        for word in ("subprocess", "os.system", "Popen", "run_external", "shell_window"):
            self.assertNotIn(word, source)


# --------------------------------------------------------------------------- #
class ModalTests(unittest.TestCase):
    def setUp(self):
        i18n.reset()

    def tearDown(self):
        i18n.reset()

    def test_the_custom_modal_ends_through_finished(self):
        app = demo.build(100, 30, static=True, page="dialogs")
        check.frame(app)
        times = iter([0.0, 100.0, 100.0, 100.0, 100.0])
        app.clock = lambda: next(times)
        calls = []
        real = app.modal

        def spy(handle, draw, **kw):
            calls.append(kw)
            return real(handle, draw, **kw)
        app.modal = spy
        self.assertIsNone(dialogs.role_picker(app, 0, seconds=dialogs.MODAL_SECONDS))
        self.assertTrue(callable(calls[0]["finished"]))
        self.assertIsNone(app.overlay)

    def test_without_seconds_there_is_no_finished(self):
        app = demo.build(100, 30, static=True, page="dialogs")
        calls = []
        app.modal = lambda handle, draw, **kw: calls.append(kw) or "info"
        self.assertEqual(dialogs.role_picker(app, 0), "info")
        self.assertIsNone(calls[0]["finished"])

    def test_the_timed_hint_is_in_every_language(self):
        demo.build(100, 30, static=True, page="dialogs")     # loads the demo's tables
        for code in ("en", "hu", "de", "es", "fr"):
            with self.subTest(lang=code):
                i18n.set(code)
                text = i18n.t("demo.dialogs.modal.hint.timed", n=20)
                self.assertIn("20", text)
                self.assertNotEqual(text, "demo.dialogs.modal.hint.timed")


# --------------------------------------------------------------------------- #
class EdgeTests(unittest.TestCase):
    def setUp(self):
        i18n.reset()

    def tearDown(self):
        i18n.reset()

    def test_the_sample_marks_its_perimeter_and_its_words(self):
        app = demo.build(100, 30, static=True, page="containers")
        page = app.pm.current
        page.state["tab"] = 2
        app.pm.refresh()
        frame = check.frame(app)
        s = page.edge_sample
        self.assertGreater(s.w, 4)
        self.assertGreater(s.h, 2)
        for x in range(s.x, s.x + s.w):
            self.assertTrue(frame.cell(x, s.y)[3] & EDGE_TOP)
            self.assertTrue(frame.cell(x, s.y + s.h - 1)[3] & EDGE_BOTTOM)
        for y in range(s.y, s.y + s.h):
            self.assertTrue(frame.cell(s.x, y)[3] & EDGE_LEFT)
            self.assertTrue(frame.cell(s.x + s.w - 1, y)[3] & EDGE_RIGHT)
        at = frame.find("top  bottom  left  right")
        self.assertIsNotNone(at)
        x, y = at
        self.assertTrue(frame.cell(x, y)[3] & EDGE_TOP)
        self.assertTrue(frame.cell(x + 5, y)[3] & EDGE_BOTTOM)
        self.assertTrue(frame.cell(x + 13, y)[3] & EDGE_LEFT)
        self.assertFalse(frame.cell(x + 14, y)[3] & EDGE_LEFT)
        self.assertTrue(frame.cell(x + 23, y)[3] & EDGE_RIGHT)
        # the edges take no cell: the text is still there
        self.assertIsNotNone(frame.find("scr.edges(x, y, w, h)"))


# --------------------------------------------------------------------------- #
class ViewerTests(unittest.TestCase):
    FIXTURE = os.path.join(DEMO, "assets", "files")

    def setUp(self):
        from demo.usecases import files as fp
        i18n.reset()
        self.fp = fp
        self._patches = [mock.patch.object(fp.FilesPage, "root", self.FIXTURE),
                         mock.patch.object(fp.FilesPage, "first", "notes.md")]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in self._patches:
            p.stop()
        i18n.reset()

    def test_line_numbers_and_visible_spaces(self):
        from console_ui.widgets_view import FileViewer
        app = demo.build(100, 30, static=True, page="files")
        check.frame(app)
        page = app.pm.current
        page.select(os.path.join(self.FIXTURE, "plain.txt"))
        app._dispatch("F3")
        viewer = page.preview
        self.assertIsInstance(viewer, FileViewer)
        self.assertTrue(viewer.line_numbers)
        self.assertFalse(viewer.show_whitespace)
        frame = check.frame(app)
        x, y = frame.find("Line 1 of a plain")
        self.assertEqual(frame.row(y)[x - 2], "1")             # the gutter
        app._dispatch("s")
        self.assertTrue(viewer.show_whitespace)
        self.assertIsNotNone(check.frame(app).find("Line·1·of·a·plain"))
        app._dispatch("l")
        self.assertFalse(viewer.line_numbers)
        self.assertEqual((page.state["numbers"], page.state["spaces"]), (False, True))
        app._dispatch("F3")                                      # back to the preview
        app._dispatch("s")                                       # not the viewer's: no change
        self.assertTrue(page.state["spaces"])


if __name__ == "__main__":
    unittest.main()
