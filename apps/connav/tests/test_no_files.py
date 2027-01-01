"""What a module of ConNAV may use of the system. Files are read and changed by
the engine, which knows which links lead away; a call of ``os`` or of ConVU
with a path would go round it. So everything a module takes from the system is
in a list, and what is in no list fails, however it is named."""
import ast
import builtins
import os
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

#: Modules that touch no file by themselves; every module may have them.
PLAIN = {"argparse", "collections", "contextlib", "datetime", "functools", "json", "queue", "re",
         "secrets", "shlex", "threading", "time", "unicodedata", "weakref"}
#: Builtins that call nothing by a text and open nothing.
BUILTINS = set("""
    __name__ __package__ abs all any bool bytes callable chr classmethod dict enumerate filter
    float format frozenset getattr hasattr id int isinstance len list map max memoryview min
    next object ord property range reversed round set setattr sorted staticmethod str sum
    super tuple type zip
""".split())

#: {module: what it takes from the system}: "x.y()" is called, "x.y" is a
#: value, and only such a use passes; a function that is given on or gets
#: another name does not.
SYSTEM = {name: set(said.split()) for name, said in {
    "__main__.py": """
        os.getcwd() sys.exit() sys.path.insert() sys.stderr sys.stdin.isatty() sys.stdout
        sys.stdout.isatty()""",
    "app.py": """
        config.load() os.getcwd() signal.SIGHUP signal.SIGTERM signal.SIG_DFL signal.signal()
        sys.platform""",
    "core/engine.py": """
        importlib.import_module() os.environ.get() os.path.dirname() os.path.join()
        sys.platform""",
    "core/places.py": """
        os.name os.sep""",
    "core/programs.py": """
        os.defpath os.environ os.environ.get() os.killpg() os.path.basename()
        os.path.dirname() os.path.join() os.path.normpath() os.path.split() os.path.splitext()
        os.startfile() signal.SIGKILL subprocess.CREATE_NEW_CONSOLE
        subprocess.CREATE_NO_WINDOW subprocess.DEVNULL subprocess.PIPE subprocess.Popen()
        subprocess.TimeoutExpired subprocess.run() sys.platform""",
    "core/shells.py": """
        os.environ os.name os.path.basename() os.path.expanduser() os.path.isabs()
        os.path.join() os.pathsep os.pathsep.join() sys.platform.startswith()""",
    "core/state.py": """
        config.load() config.path() config.save() fcntl.LOCK_EX fcntl.LOCK_NB fcntl.flock()
        msvcrt.LK_NBLCK msvcrt.locking() os os.O_CREAT os.O_EXCL os.O_RDONLY os.O_RDWR
        os.O_WRONLY os.SEEK_SET os.close() os.fdopen() os.fstat() os.fsync() os.getuid() os.listdir()
        os.lseek() os.lstat() os.makedirs() os.mkdir() os.open() os.path.abspath()
        os.path.basename() os.path.dirname() os.path.join() os.read() os.replace() os.unlink()
        os.write() stat.S_ISDIR() stat.S_ISLNK() stat.S_ISREG() sys.platform""",
    "features/__init__.py": """
        importlib.import_module() pkgutil.iter_modules()""",
    "features/_console.py": """
        os.WNOHANG os.environ os.kill() os.name os.path.expanduser() os.tcgetpgrp()
        os.waitpid() signal.SIGKILL termios.ICANON termios.error termios.tcgetattr()""",
    "features/_outside.py": """
        os.name signal.SIGINT signal.SIG_DFL signal.signal()""",
    "features/_save.py": """
        os.name""",
    "features/archive.py": """
        os.name""",
    "features/deskmode.py": """
        os.name os.path.expanduser()""",
    "features/dnd.py": """
        os.name""",
    "features/duplicates.py": """
        sys.platform""",
    "features/fileops.py": """
        os.name os.path.expanduser()""",
    "features/properties.py": """
        os.name""",
    "features/remoteshell.py": """
        os.name""",
    "features/_import.py": """
        os.path.expanduser()""",
    "features/_netbox.py": """
        xml.etree.ElementTree.TreeBuilder xml.etree.ElementTree.XMLParser()
        xml.etree.ElementTree.ParseError""",
    "features/_session_form.py": """
        os.path.expanduser()""",
    "features/shell.py": """
        os.path.expanduser()""",
    "features/temp.py": """
        os.fsdecode() os.name""",
    "text.py": """
        pkgutil.get_data()""",
    "ui/facts.py": """
        os.name""",
}.items()}
#: {name of ConVU's ``embed``: the modules that use it}
CONVU = {
    "embed.DocumentHost": {"ui/viewer.py"},
    "embed.DocumentHost()": {"ui/quickview.py"},
    "embed.DocumentPane()": {"ui/quickview.py"},
    "embed.DocumentSession.from_source()": {"ui/pair_view.py", "ui/quickview.py"},
    "embed.DocumentWorkspace": {"ui/viewer.py"},
    "embed.compare()": {"ui/pair_view.py"},
    "embed.PropertiesBox()": {"features/properties.py"},
    "embed.describe()": {"features/view_edit.py"},
    "embed.document_rows()": {"features/properties.py"},
    "embed.picture_mode()": {"features/options.py"},
    "embed.picture_modes()": {"features/options.py"},
    "embed.settings.set_picture_mode()": {"features/options.py"},
}
#: What is taken from the library: windows, drawing, and the kinds of rows.
LIBRARY = {name: set(said.split()) for name, said in {
    "console_ui": """
        config i18n""",
    "console_ui.app": """
        App""",
    "console_ui.bytesource": """
        BlockSource BytesSource PENDING PENDING=PENDING_BYTES""",
    "console_ui.calendar_model": """
        read_date""",
    "console_ui.dialogs": """
        HotkeyBar ICONS LIST_KEY ProgressDialog _Win buttons_box form_dialog list_id
        progress_dialog""",
    "console_ui.help_window": """
        HelpBook help_rect help_window""",
    "console_ui.keyboard": """
        MOD_ALT MOD_CTRL MOD_SHIFT""",
    "console_ui.menus": """
        popup_menu""",
    "console_ui.screen": """
        BOLD UNDERLINE display_width segments""",
    "console_ui.themes": """
        THEMES ordered part""",
    "console_ui.vt": """
        MAX_COLS""",
    "console_ui.widgets": """
        DatePicker TextInput Widget draw_field draw_hot paint parse_hotkey place""",
    "console_ui.widgets_data": """
        Tree""",
    "console_ui.widgets_files": """
        BROKEN DIR FILELIST_KEYS FileList FilePanels GROUPS HIDDEN LINK PARENT PENDING ROLES
        SPECIAL VIEWS=LIST_VIEWS file_group safe_name""",
    "console_ui.widgets_localterm": """
        LocalTerminal""",
    "console_ui.widgets_shell": """
        ShellTerminal""",
    "console_ui.widgets_window": """
        Desk Window""",
}.items()}
#: Calls of something called ``open``: {module: receivers}.
OPENS = {
    "core/state.py": {"os"},
    "features/deskmode.py": {"self"},
    "features/find.py": {"searches"},
    "features/shell.py": {"console"},
    "features/view_edit.py": {"self", "win"},
}
#: What each module takes of ``core/state.py``, the one that writes and removes
#: files itself.
STATE = {name: set(said.split()) for name, said in {
    "app.py": "load save",
    "core/layouts.py": "load save",
    "core/secret_store.py": "path",
    "features/_console.py": "StateError drop shell_file",
    "features/_ftp.py": "load save",
    "features/_outside.py": "StateError claim state_dir unclaimed",
    "features/filters.py": "load save",
    "features/find.py": "load",
    "features/history.py": "load",
    "features/hotlist.py": "load save",
    "features/jobs.py": "load save",
    "features/options.py": "LOCK change_settings load save settings",
    "features/_session_list.py": "exists load save",
    "features/sessions.py": "StateError save",
    "features/shell.py": "load",
    "features/sizes.py": "change_settings settings",
    "features/temp.py": "MAX_BYTES load new_file remove",
    "features/usermenu.py": "StateError load path save",
    "features/view_edit.py": "change_settings load settings",
}.items()}
#: Names behind which are the files, or everything.
DOORS = {"os", "io", "sys", "nt", "posix", "shutil", "subprocess", "pathlib", "tempfile", "glob",
         "ctypes", "mmap", "builtins", "modules", "__builtins__", "__globals__", "__import__",
         "__loader__", "__subclasses__"}


def modules():
    """``(name, tree)`` of every module of ConNAV but the tests."""
    for folder, folders, files in os.walk(HERE):
        folders[:] = [name for name in folders if name not in ("tests", "__pycache__")]
        for name in files:
            if name.endswith(".py"):
                path = os.path.join(folder, name)
                with open(path, encoding="utf-8") as f:
                    yield os.path.relpath(path, HERE).replace(os.sep, "/"), ast.parse(f.read())


def nodes(tree, within=""):
    """``(function, node)`` of every node; the name of the function has those
    around it in front."""
    for node in ast.iter_child_nodes(tree):
        yield within, node
        inner = within
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            inner = (within + "." if within else "") + node.name
        yield from nodes(node, inner)


def taken_of(tree, name):
    """``(what is taken of the module ``name``, how it is given on)``: the x of
    every ``name.x``, and the functions in which it is used otherwise, under
    another name or in ``getattr``. Where a function has a variable of its own
    that is called like that, it is not looked at."""
    names = [node for node in ast.walk(tree) if isinstance(node, ast.alias) and node.name == name]
    others = {within for within, node in nodes(tree)
              if isinstance(node, ast.alias) and node.name == name and node.asname is not None
              or isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[-1] == name
              and node.level}
    if not names:
        return set(), others
    own, taken = set(), set()
    for within, node in nodes(tree):
        if isinstance(node, ast.arg) and node.arg == name or \
                isinstance(node, ast.Name) and node.id == name and \
                not isinstance(node.ctx, ast.Load):
            own.add(within)

    def mine(within):
        return not any((within + ".").startswith(one + ".") for one in own if one)
    whole = {}
    for within, node in nodes(tree):
        if mine(within) and isinstance(node, ast.Name) and node.id == name:
            whole[id(node)] = within
    for within, node in nodes(tree):
        if isinstance(node, ast.Attribute) and whole.pop(id(node.value), None) is not None:
            taken.add(node.attr)
    return taken, others | set(whole.values())


def dotted(node):
    """"a.b.c" of names and attributes, else None."""
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    return ".".join([node.id] + parts[::-1]) if isinstance(node, ast.Name) else None


def uses(tree):
    """What a module takes from elsewhere: a set of ``(kind, name)``.

    "import"   a whole module, "x as y" with another name
    "library"  "module:name" of the library
    "own"      "module:name" of ConNAV
    "from"     "module:name" of anything else
    "system"   "os.path.join()" for a call, "os.name" for a value; "os" when
               the module itself is given on, for example to ``getattr``
    "convu"    the same of ``embed``
    "builtin"  a builtin function
    "door"     a module of the system as a part of something else
    "open"     the receiver of a call of something called ``open``"""
    out, whole, taken = set(), set(), set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                out.add(("import", alias.name + (" as " + alias.asname if alias.asname else "")))
                whole.add((alias.asname or alias.name).split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            source = "." * node.level + (node.module or "")
            for alias in node.names:
                said = "%s:%s" % (source, alias.name) + \
                    (" as " + alias.asname if alias.asname else "")
                root = source.split(".")[0]
                kind = "own" if node.level or source.startswith("apps.connav") else \
                    "library" if root == "console_ui" else "from"
                if alias.name in ("embed", "config"):
                    whole.add(alias.asname or alias.name)
                out.add((kind, said))
                taken.add(alias.asname or alias.name)

    def walk(node, called=False):
        name = dotted(node)
        first = None if name is None else name.split(".")[0]
        if first in whole and first not in PLAIN:
            kind = "convu" if first == "embed" else "system"
            out.add((kind, name + "()" * called))
            return
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Attribute) and node.func.attr == "open":
                out.add(("open", dotted(node.func.value) or "?"))
            walk(node.func, True)
            for child in node.args + node.keywords:
                walk(child)
            return
        if isinstance(node, ast.Attribute) and node.attr in DOORS:
            out.add(("door", name or "?." + node.attr))
        if isinstance(node, ast.Name) and (hasattr(builtins, node.id) or node.id in DOORS) \
                and node.id not in taken:
            out.add(("builtin", node.id))
        for child in ast.iter_child_nodes(node):
            walk(child)
    walk(tree)
    return out


class NoFiles(unittest.TestCase):
    """Everything a module takes is in a list, and the lists hold no more."""

    def used(self, *kinds):
        """``{module: names}`` of these kinds."""
        out = {}
        for module, tree in modules():
            names = {name for kind, name in uses(tree) if kind in kinds}
            if names:
                out[module] = names
        return out

    def test_what_is_taken_from_the_system(self):
        self.assertEqual(self.used("system"), SYSTEM)

    def test_what_is_taken_from_state(self):
        """The functions of ``core/state.py`` write and remove files, so who may
        call which is a list as well."""
        found = {}
        for module, tree in modules():
            taken, others = taken_of(tree, "state")
            self.assertEqual(others, set(), module)
            if taken:
                found[module] = taken
        self.assertEqual(found, STATE)

    def test_the_ways_round_state(self):
        before = "from ..core import state\n"
        for line in ("state.new_file(p, b'x')", "f = state.new_file", "getattr(state, 'drop')(p)",
                     "s = state", "f(state)", "def f(s=state): s", "vars(state)"):
            with self.subTest(line):
                taken, others = taken_of(ast.parse(before + line), "state")
                self.assertTrue(others or taken - set().union(*(
                    said for name, said in STATE.items() if name != "features/temp.py")))
        for line in ("from ..core import state as s", "from ..core.state import drop",
                     "from .state import *"):
            with self.subTest(line):
                self.assertTrue(taken_of(ast.parse(line), "state")[1])

    def test_what_is_imported(self):
        """A module of the system by its own name, and only where it is used;
        a single name of one nowhere but in ``__main__.py``."""
        for module, names in self.used("import").items():
            of_system = {name.split(".")[0].split("(")[0] for name in SYSTEM.get(module, ())}
            names = {name if " as " in name else name.split(".")[0] for name in names}
            self.assertEqual(names - PLAIN - of_system, set(), module)
        self.assertEqual(self.used("from"), {
            "__main__.py": {"pathlib:Path"},            # the folder of the program itself
            "_convu.py": {"apps.convu:embed", "convu:embed"}})
        for module, names in self.used("own").items():
            for name in names:
                source, _colon, what = name.partition(":")
                self.assertNotIn(what.split(" ")[0], DOORS | {"*"}, module)
                self.assertNotIn("convu", source.replace("_convu", ""), module)

    def test_what_is_taken_from_the_library(self):
        found = {}
        for names in self.used("library").values():
            for name in names:
                source, _colon, what = name.partition(":")
                found.setdefault(source, set()).add(what.replace(" as ", "="))
        self.assertEqual(found, LIBRARY)

    def test_what_is_taken_from_convu(self):
        found = {}
        for module, names in self.used("convu").items():
            for name in names:
                found.setdefault(name, set()).add(module)
        self.assertEqual(found, CONVU)

    def test_what_is_built_in(self):
        for module, names in self.used("builtin").items():
            left = {name for name in names - BUILTINS
                    if not (isinstance(getattr(builtins, name, None), type)
                            and issubclass(getattr(builtins, name), BaseException))}
            self.assertEqual(left, {"open"} if module == "core/state.py" else set(), module)

    def test_what_is_opened(self):
        self.assertEqual(self.used("open"), OPENS)
        self.assertEqual(self.used("door"), {})

    def test_the_ways_round(self):
        """Each line takes a file and is seen."""
        for line in ("from os import stat as look", "import os as system", "import io",
                     "read = open", "open(p)", "read = os.stat", "os.stat(p)", "x = [os.stat]",
                     "getattr(os, 'stat')(p)", "look = os", "vars(os)", "os.startfile(p)",
                     "for f in (os.listdir,): f(p)", "exec(p)", "__import__('os')",
                     "DocumentSession.open(p)", "embed.DocumentSession.open(p)", "s = embed",
                     "from ..convu.session import DocumentSession", "from pathlib import Path",
                     "from ..core.state import os", "state.os.stat(p)", "from ..core.state import *",
                     "text.__loader__.get_data(p)", "from console_ui.dialogs import file_dialog",
                     "def f(open): open(p)", "def f(read=open): read(p)", "importlib.import_module(p)"):
            before = "import os\nfrom ._convu import embed\n" + "import importlib\n" * ("lib" in line)
            seen = uses(ast.parse(before + line)) - uses(ast.parse("import os\nfrom ._convu import embed"))
            with self.subTest(line):
                bad = [(kind, name) for kind, name in seen if not (
                    kind == "builtin" and name in BUILTINS
                    or kind == "library" and name.partition(":")[2] in LIBRARY.get(
                        name.partition(":")[0], ())
                    or kind == "own" and "convu" not in name
                    and name.partition(":")[2] not in DOORS | {"*"})]
                self.assertTrue(bad, seen)


if __name__ == "__main__":
    unittest.main()
