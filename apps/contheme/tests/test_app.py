"""ConTheme on screen, through the harness. Every folder is a temporary one:
the user's themes (CONUI_THEMES_DIR), the config file (CONUI_CONFIG) and the
bundled folder (``app.bundled_dir``); nothing is written into the real
``console_ui/themes``."""
import json
import os

import pytest

from console_ui import themes
from console_ui.testing import Harness
from console_ui.widgets import ListBox, Table

from apps.contheme import app as app_mod
from apps.contheme import model, samples
from apps.contheme.app import DRAFT_KEY, ThemeBuilder
from apps.contheme.samples import RoleLabel

SIZE = (120, 36)
REAL_BUNDLED = themes._THEME_DIR_PATH


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    """Temporary folders for the user's themes, the config file and the
    bundled themes; THEMES as it was after the test."""
    user = tmp_path / "user"
    bundled = tmp_path / "bundled"
    user.mkdir()
    bundled.mkdir()
    monkeypatch.setenv("CONUI_THEMES_DIR", str(user))
    monkeypatch.setenv("CONUI_CONFIG", str(tmp_path / "cfg" / "config.json"))
    monkeypatch.setattr(app_mod, "bundled_dir", lambda: str(bundled))
    kept = dict(themes.THEMES._slots())
    read = dict(themes.THEMES._read)
    stamp = {n: os.stat(os.path.join(REAL_BUNDLED, n)).st_mtime_ns
             for n in os.listdir(REAL_BUNDLED)}
    yield {"user": user, "bundled": bundled, "config": tmp_path / "cfg" / "config.json",
           "tmp": tmp_path}
    themes.THEMES._d = kept
    themes.THEMES._read = read
    assert DRAFT_KEY not in themes.THEMES
    # the real bundled folder is untouched
    assert {n: os.stat(os.path.join(REAL_BUNDLED, n)).st_mtime_ns
            for n in os.listdir(REAL_BUNDLED)} == stamp


def make(theme="dracula", size=SIZE, draft=None, **kw):
    d = draft if draft is not None else model.Draft.from_theme(theme)
    return ThemeBuilder(d, cols=size[0], rows=size[1], **kw)


def colour(app, frame, x, y, which="bg"):
    """The colour a cell paints with, resolved against the app's palette."""
    ch, fg, bg, at = frame.cell(x, y)
    v = bg if which == "bg" else fg
    return app.palette.get(v, v)


def find(app, cls, pred=lambda w: True):
    for w in samples.walk([app.tabs]):
        if isinstance(w, cls) and pred(w):
            return w
    raise AssertionError("no %s" % cls.__name__)


class Script:
    """Answers for the dialogs, in order, and what was asked."""

    def __init__(self, app, **answers):
        self.asked = []
        self.answers = {k: list(v) for k, v in answers.items()}
        for name in ("message_box", "confirm", "input_box", "choose", "file_dialog"):
            setattr(app, name, self._make(name))

    def _make(self, name):
        def ask(*args, **kw):
            self.asked.append((name, args, kw))
            queue = self.answers.get(name)
            if not queue:
                raise AssertionError("unexpected %s%r" % (name, args))
            return queue.pop(0)
        return ask

    def names(self):
        return [a[0] for a in self.asked]


@pytest.fixture
def builder():
    made = []

    def build(*a, **kw):
        b = make(*a, **kw)
        made.append(b)
        return b
    yield build
    for b in made:
        b.close()


# ---- the first frame --------------------------------------------------------
def test_first_frame_holds_the_list_the_tabs_and_the_bars(builder):
    app = builder()
    f = Harness(app, size=SIZE).frame()
    text = f.text()
    assert "Main theme" in text
    for title in ("Page", "Form", "Windows", "Text", "Dialog"):
        assert " %s " % title in f.row(1)
    assert "Colour" in text and "Hex" in text
    assert f.row(0).split()[:2] == ["≡", "Theme"]
    assert "F9 Start theme" in f.row(SIZE[1] - 2)
    assert "winBg = #282a36 (main theme)" in f.row(SIZE[1] - 1)
    assert "dracula.json (bundled)" not in f.row(SIZE[1] - 1)   # the folder is the test's
    assert app.focused() is app.list
    assert themes.THEMES[DRAFT_KEY] is app.palette
    # the list holds every role and every part slot of the draft
    keys = [it.key for it in app.items_all]
    assert ("role", "winBg") in keys and ("slot", "menubar", "bg") in keys
    assert ("slot", "sidebar", "bg") in keys


def test_set_theme_repaints_a_new_palette_under_the_same_key(builder):
    app = builder()
    pal = app.draft.palette()
    pal["winBg"] = "#ff0000"
    themes.THEMES[DRAFT_KEY] = pal
    app.set_theme(DRAFT_KEY)
    assert app.palette is pal
    f = Harness(app, size=SIZE).frame()
    x, y = app.tabs.x + 3, app.tabs.y + 1          # inside the tab: the page
    assert colour(app, f, x, y) == "#ff0000"


def test_small_screen_says_so_in_one_line(builder):
    app = builder(size=(80, 24))
    f = Harness(app, size=(80, 24)).frame()
    assert f.row(0).startswith("ConTheme needs a terminal of at least 100 x 30")
    assert all(not f.row(y).strip() for y in range(1, 24))
    # it grows back
    frames = Harness(app, size=(80, 24)).run([[("RESIZE", 120, 36, None)]])
    assert "Main theme" in frames[-1].text()


def test_one_hundred_by_thirty_still_works(builder):
    app = builder(size=(100, 30))
    f = Harness(app, size=(100, 30)).frame()
    assert "Main theme" in f.text() and "Hex" in f.text() and " Dialog " in f.row(1)
    assert "F2 Save as" in f.row(28)


# ---- editing ------------------------------------------------------------------
def test_a_role_change_reaches_the_examples_and_the_menu_bar(builder):
    app = builder()
    via = themes.part(app.palette, "menubar", "bg")         # dracula: btnBg
    assert via in themes.ROLE_KEYS
    h = Harness(app, size=SIZE)
    before = h.frame()
    bar_before = colour(app, before, 0, 0)
    # an example cell painted with that role: the default button of the Form tab
    app.cmd_tab(1)
    assert app.select_key(("role", via))
    frames = h.run([["F3", "f", "f", "0", "0", "0", "0", "ENTER"]])
    f = frames[-1]
    assert app.draft.roles[via] == "#ff0000"
    assert colour(app, f, 0, 0) == "#ff0000"               # the menu bar
    btn = find(app, samples.Button, lambda w: not w.disabled and w.variant == "default"
               and not isinstance(w, samples.FocusedButton) and w.y > app.tabs.y + 2)
    assert colour(app, f, btn.x + 2, btn.y) == "#ff0000"
    assert bar_before != "#ff0000"
    assert f.dump(colors=True) != before.dump(colors=True)


def test_a_part_slot_changes_its_part_only_and_inherit_puts_it_back(builder):
    app = builder()
    h = Harness(app, size=SIZE)
    before = h.frame()
    x0, y0 = app.tabs.x, app.tabs.y
    region = [(x, y) for y in range(y0, y0 + app.tabs.h) for x in range(x0, x0 + app.tabs.w)]
    page_before = [colour(app, before, x, y) for x, y in region]
    assert app.select_key(("slot", "menubar", "bg"))
    assert app.apply_text("#ff0000")
    f = h.frame()
    assert colour(app, f, 0, 0) == "#ff0000"
    assert "#ff0000" in f.dump(colors=True)
    assert [colour(app, f, x, y) for x, y in region] == page_before
    # Inherit (F8): the slot inherits again
    app.draft.clear_part("menubar")              # also the theme's own "bg": btnBg
    app.refresh()
    assert app.select_key(("slot", "menubar", "bg"))
    app.apply_text("#00ff00")
    frames = h.run([["F8"]])
    assert "bg" not in app.draft.parts.get("menubar", {})
    assert colour(app, frames[-1], 0, 0) == app.palette["winBg2"]


def test_a_part_slot_the_draft_holds_does_not_follow_its_role(builder):
    app = builder()
    assert app.draft.parts["menubar"]["bg"] == "btnBg"
    app.select_key(("slot", "menubar", "bg"))
    app.apply_text("#123456")                    # own, as a hex colour now
    app.select_key(("role", "btnBg"))
    app.apply_text("#ff0000")
    f = Harness(app, size=SIZE).frame()
    assert colour(app, f, 0, 0) == "#123456"
    assert app.draft.roles["btnBg"] == "#ff0000"


def test_undo_and_redo(builder):
    app = builder()
    app.select_key(("role", "accent"))
    old = app.draft.roles["accent"]
    app.apply_text("#abcdef")
    h = Harness(app, size=SIZE)
    h.run([["CTRL_Z"]])
    assert app.draft.roles["accent"] == old
    h.run([["CTRL_Y"]])
    assert app.draft.roles["accent"] == "#abcdef"
    assert not app.cmd_redo()


def test_sliders_move_by_one_and_sixteen_each_a_step(builder):
    app = builder()
    app.select_key(("role", "accent"))
    r0 = int(app.draft.roles["accent"][1:3], 16)
    red = app.sliders[0]
    assert app._focus(red)
    Harness(app, size=SIZE).run([["RIGHT"], ["PGUP"], ["PGDN", "PGDN"]])
    want, steps, v = r0, 0, r0
    for d in (1, 16, -16, -16):
        n = max(0, min(255, v + d))
        steps += n != v
        v = n
    assert red.value == v
    assert int(app.draft.roles["accent"][1:3], 16) == v
    n = 0
    while app.draft.undo():
        n += 1
    assert n == steps
    assert int(app.draft.roles["accent"][1:3], 16) == want


def test_a_slider_drag_previews_and_is_one_step_at_the_release(builder):
    app = builder()
    app.select_key(("role", "winBg"))
    old = app.draft.roles["winBg"]
    app.preview("#010203")                       # what a drag does on every move
    assert themes.THEMES[DRAFT_KEY]["winBg"] == "#010203"
    assert app.draft.roles["winBg"] == old and not app.draft.can_undo
    app.refresh()
    h = Harness(app, size=SIZE)
    h.frame()
    red = app.sliders[0]
    h.run([[("MOUSE_DOWN", red.x + 2, red.y, 0)],
           [("MOUSE_DRAG", red.x + 20, red.y)],
           [("MOUSE_UP", red.x + 20, red.y)]])
    assert app.draft.roles["winBg"] != old
    assert app.draft.undo() and not app.draft.can_undo
    assert app.draft.roles["winBg"] == old


def test_hex_entry_takes_a_role_name_for_a_slot_and_refuses_junk(builder):
    app = builder()
    app.select_key(("slot", "tabs", "bg"))
    assert app.apply_text("= accent")
    assert app.draft.parts["tabs"]["bg"] == "accent"
    assert app.apply_text("0f0")
    assert app.draft.parts["tabs"]["bg"] == "#00ff00"
    steps = len(app.draft._undo)
    assert not app.apply_text("nonsense")
    assert len(app.draft._undo) == steps
    # a role takes the colour of a role name
    app.select_key(("role", "border"))
    assert app.apply_text("accent")
    assert app.draft.roles["border"] == app.draft.roles["accent"]


def test_same_as_role_picks_from_the_role_list(builder):
    app = builder()
    app.select_key(("slot", "tabs", "bg"))
    names = [r for _g, rs in model.ROLE_GROUPS for r in rs]
    # nothing set: the list opens on the role the slot comes from (winBg)
    frames = Harness(app, size=SIZE).run([["F4"], ["DOWN"], ["ENTER"]])
    want = names[names.index("winBg") + 1]
    assert app.draft.parts["tabs"]["bg"] == want
    assert any("Same as role" in f.text() for f in frames)


def test_copy_and_paste_a_colour(builder):
    app = builder()
    app.select_key(("role", "danger"))
    Harness(app, size=SIZE).run([["F5"]])
    assert app.clip == app.draft.roles["danger"]
    app.select_key(("slot", "tabs", "focusBg"))
    Harness(app, size=SIZE).run([["F6"]])
    assert app.draft.parts["tabs"]["focusBg"] == app.draft.roles["danger"]


def test_remove_all_parts_asks_and_is_one_step(builder):
    app = builder()
    assert app.draft.parts
    script = Script(app, confirm=[False, True])
    assert not app.cmd_clear_parts()
    assert app.draft.parts
    assert app.cmd_clear_parts()
    assert script.names() == ["confirm", "confirm"]
    assert app.draft.parts == {}
    app.cmd_undo()
    assert app.draft.parts["menubar"]["bg"] == "btnBg"


# ---- what the list and the status bar say ---------------------------------------
def test_own_and_inherited_slots_are_told_apart(builder):
    app = builder()
    app.select_key(("slot", "menubar", "bg"))
    assert app.status_line == "menubar.bg = btnBg (own)"
    app.select_key(("slot", "list", "bg"))
    assert app.status_line == "list.bg = winBg2 (inherited from the main theme)"
    app.select_key(("slot", "list", "selBg"))
    app.apply_text("accent")
    app.select_key(("slot", "sidebar", "selBg"))
    assert app.status_line == "sidebar.selBg = accent (inherited from list)"
    seg = app._render_item(app.current_item())
    assert any(text == "from list" for text, _role in seg)
    f = Harness(app, size=SIZE).frame()
    assert "sidebar.selBg = accent (inherited from list)" in f.row(SIZE[1] - 1)


def test_type_ahead_filters_the_list(builder):
    app = builder()
    h = Harness(app, size=SIZE)
    h.run([["m", "e", "n", "u", "b"]])
    assert app.filter.value == "menub"
    kinds = {it.kind for it in app.list.items}
    assert kinds <= {"head", "part", "slot"}
    assert all(it.part == "menubar" for it in app.list.items if it.kind == "slot")
    h.run([["ESCAPE"]])
    assert app.filter.value == "" and len(app.list.items) == len(app.items_all)


# ---- selecting from the examples ------------------------------------------------
def test_a_click_on_an_example_selects_its_part(builder):
    app = builder()
    h = Harness(app, size=SIZE)
    h.frame()
    side = find(app, ListBox, lambda w: w.part == "sidebar")
    plain = find(app, ListBox, lambda w: w.part is None and w.y > side.y)
    table = find(app, Table)
    assert samples.widget_at([app.tabs], side.x + 3, side.y + 2) is side
    h.run([[("MOUSE_DOWN", side.x + 3, side.y + 2, 0), ("MOUSE_UP", side.x + 3, side.y + 2)]])
    assert app.current_item().key == ("slot", "sidebar", "bg")
    assert "sidebar.bg" in app.status_line
    h.run([[("MOUSE_DOWN", plain.x + 3, plain.y + 2, 0), ("MOUSE_UP", plain.x + 3, plain.y + 2)]])
    assert app.current_item().key == ("slot", "list", "bg")
    h.run([[("MOUSE_DOWN", table.x + 3, table.y + 1, 0), ("MOUSE_UP", table.x + 3, table.y + 1)]])
    assert app.current_item().key == ("slot", "tableHead", "bg")
    h.run([[("MOUSE_DOWN", table.x + 3, table.y + 4, 0), ("MOUSE_UP", table.x + 3, table.y + 4)]])
    assert app.current_item().key == ("slot", "table", "bg")
    # the chrome: the status bar and the empty part of the menu bar
    h.run([[("MOUSE_DOWN", 50, SIZE[1] - 1, 0), ("MOUSE_UP", 50, SIZE[1] - 1)]])
    assert app.current_item().key == ("slot", "statusbar", "bg")
    h.run([[("MOUSE_DOWN", 60, 0, 0), ("MOUSE_UP", 60, 0)]])
    assert app.current_item().key == ("slot", "menubar", "bg")
    # the key row beside its entries
    h.run([[("MOUSE_DOWN", SIZE[0] - 2, SIZE[1] - 2, 0), ("MOUSE_UP", SIZE[0] - 2, SIZE[1] - 2)]])
    assert app.current_item().key == ("slot", "hotkeybar", "bg")


def test_hit_test_gives_the_outer_layout_and_the_lookup_goes_down(builder):
    app = builder()
    Harness(app, size=SIZE).frame()
    side = find(app, ListBox, lambda w: w.part == "sidebar")
    assert app._hit_test(side.x + 3, side.y + 2) is app.root
    assert samples.widget_at([app.tabs], side.x + 3, side.y + 2) is side
    assert samples.target_at([app.tabs], side.x + 3, side.y + 2) == ("slot", "sidebar", "bg")
    assert samples.target_at([app.tabs], side.x + side.w - 1, side.y + 2) == (
        "slot", "scrollbar", "thumb")


def test_text_examples_select_their_role_and_the_desk_its_parts(builder):
    app = builder()
    h = Harness(app, size=SIZE)
    app.cmd_tab(3)
    h.frame()
    lab = find(app, RoleLabel, lambda w: w.role == "warning" and w.bg == "winBg2")
    h.run([[("MOUSE_DOWN", lab.x + 1, lab.y, 0), ("MOUSE_UP", lab.x + 1, lab.y)]])
    assert app.current_item().key == ("role", "warning")
    app.cmd_tab(2)
    h.frame()
    desk = find(app, samples.Desk)
    bar_y = desk.y + desk.h - 1
    bx = desk.x + desk.w - 3
    h.run([[("MOUSE_DOWN", bx, bar_y, 0), ("MOUSE_UP", bx, bar_y)]])
    assert app.current_item().key == ("slot", "taskbar", "bg")


def test_enter_on_a_focused_example_selects_its_part(builder):
    app = builder()
    h = Harness(app, size=SIZE)
    h.frame()
    table = find(app, Table)
    assert app._focus(table)
    h.run([["ENTER"]])
    assert app.current_item().key == ("slot", "table", "bg")
    app.cmd_tab(4)
    h.frame()
    btn = find(app, samples.Button, lambda w: getattr(w, "example_part", None) == "toast.info")
    assert app._focus(btn)
    h.run([["ENTER"]])
    assert app.current_item().key == ("slot", "toast.info", "bg")


# ---- the start theme --------------------------------------------------------------
def test_f9_shows_the_start_theme_and_back(builder):
    app = builder()
    start_bg = colour(app, Harness(app, size=SIZE).frame(), 0, 0)
    app.select_key(("slot", "menubar", "bg"))
    app.apply_text("#ff0000")
    h = Harness(app, size=SIZE)
    f = h.run([["F9"]])[-1]
    assert app.showing_start
    assert colour(app, f, 0, 0) == start_bg
    assert "start theme is shown" in f.row(SIZE[1] - 1)
    f = h.run([["F9"]])[-1]
    assert not app.showing_start
    assert colour(app, f, 0, 0) == "#ff0000"
    # an edit while the start theme is shown shows the draft again
    h.run([["F9"]])
    app.apply_text("#00ff00")
    assert not app.showing_start and app.palette["winBg"] == app.draft.roles["winBg"]


# ---- saving ---------------------------------------------------------------------
def test_save_as_writes_into_my_themes_and_lists_the_theme(builder, env):
    app = builder()
    app.select_key(("role", "link"))
    app.apply_text("#336699")
    labels = []
    script = Script(app, input_box=["mytheme", "My Theme"], choose=[None])

    def choose(title, items, sel=0, **kw):
        labels.extend(items)
        return [i for i, label in enumerate(items) if label.startswith("My themes")][0]
    app.choose = choose
    assert app.cmd_save_as()
    path = env["user"] / "mytheme.json"
    assert path.is_file()
    loaded = themes.load_theme(str(path))
    assert loaded["link"] == "#336699" and loaded["name"] == "My Theme"
    assert loaded.parts == app.draft.parts
    assert "mytheme" in themes.THEMES and themes.THEMES["mytheme"]["link"] == "#336699"
    assert any(label.startswith("Bundled themes") for label in labels)
    assert not app.draft.dirty and app.folder == str(env["user"])
    assert script.names() == ["input_box", "input_box"]
    assert "(my themes)" in app.STATUS_KEYS


def test_save_overwrites_only_after_the_question(builder, env):
    path = env["user"] / "dracula.json"
    themes.save_theme(str(path), themes.THEMES["dracula"])
    app = builder(draft=model.Draft.from_file(str(path)))
    app.select_key(("role", "link"))
    app.apply_text("#336699")
    h = Harness(app, size=SIZE)
    frames = h.run([["CTRL_S"], ["n"]])
    assert any("Overwrite" in f.text() for f in frames)
    assert json.loads(path.read_text(encoding="utf-8"))["link"] != "#336699"
    assert app.draft.dirty
    h.run([["CTRL_S"], ["y"]])
    assert json.loads(path.read_text(encoding="utf-8"))["link"] == "#336699"
    assert not app.draft.dirty


def test_an_error_blocks_the_save(builder, env):
    app = builder()
    app.draft.rename(key="Not A Key")
    app.folder = str(env["user"])
    script = Script(app, message_box=["OK"])
    assert not app.cmd_save()
    assert script.names() == ["message_box"]
    kind, title, lines = script.asked[0][1][:3]
    assert kind == "danger" and any("ERROR" in line for line in lines)
    assert list(env["user"].iterdir()) == []


def test_warnings_are_shown_and_the_author_may_save(builder, env):
    app = builder("solarized-dark")
    app.folder = str(env["user"])
    script = Script(app, message_box=["Cancel", "Save"])
    assert not app.cmd_save()
    assert not (env["user"] / "solarized-dark.json").exists()
    assert app.cmd_save()
    assert (env["user"] / "solarized-dark.json").is_file()
    assert script.asked[0][1][0] == "warning"


def test_a_save_into_the_bundled_folder_says_what_it_means(builder, env):
    app = builder()
    app.select_key(("role", "link"))
    app.apply_text("#336699")
    script = Script(app, input_box=["dracula", "Dracula"], message_box=["OK"])
    app.choose = lambda title, items, sel=0, **kw: [
        i for i, label in enumerate(items) if label.startswith("Bundled themes")][0]
    assert app.cmd_save_as()
    path = env["bundled"] / "dracula.json"
    assert path.is_file()
    assert themes.load_theme(str(path))["link"] == "#336699"
    kind, title, lines = script.asked[-1][1][:3]
    assert kind == "info" and "tests/test_conui_themes.py" in " ".join(lines)
    assert themes.THEMES["dracula"]["link"] == "#336699"
    assert "(bundled)" in app.STATUS_KEYS


def test_a_theme_opened_from_the_bundled_folder_is_saved_back_there(builder, env):
    path = env["bundled"] / "dracula.json"
    themes.save_theme(str(path), themes.THEMES["dracula"])
    app = builder(draft=model.Draft.from_file(str(path)))
    assert app.folder == str(env["bundled"])
    app.select_key(("role", "link"))
    app.apply_text("#112233")
    script = Script(app, confirm=[True], message_box=["OK"])
    assert app.cmd_save()
    assert script.names() == ["confirm", "message_box"]
    assert themes.load_theme(str(path))["link"] == "#112233"


def test_use_as_default_writes_the_config_after_a_yes(builder, env):
    app = builder()
    script = Script(app, message_box=["OK"])
    assert not app.cmd_default()             # a bundled theme of the real folder: not this one
    assert script.names() == ["message_box"]
    themes.save_theme(str(env["user"] / "mine.json"), themes.THEMES["dracula"])
    app.open_draft(model.Draft.from_file(str(env["user"] / "mine.json")))
    script = Script(app, confirm=[False, True])
    assert not app.cmd_default()
    assert not env["config"].exists()
    assert app.cmd_default()
    assert json.loads(env["config"].read_text(encoding="utf-8"))["theme"] == "mine"
    assert str(env["config"]) in script.asked[0][1][1]
    # an existing file is not asked about
    script = Script(app)
    assert app.cmd_default()
    assert script.asked == []


def test_open_and_new(builder, env):
    app = builder()
    keys = app.theme_keys()
    assert DRAFT_KEY not in keys
    Script(app, choose=[keys.index("amber")])
    assert app.cmd_open()
    assert app.draft.key == "amber" and not app.draft.dirty
    broken = env["user"] / "broken.json"
    broken.write_text("{}", encoding="utf-8")
    themes.refresh()
    keys = app.theme_keys()
    script = Script(app, choose=[len(keys)], file_dialog=[str(broken)], message_box=["OK"])
    assert not app.cmd_open()
    assert script.asked[-1][1][0] == "danger"
    Script(app, choose=[keys.index("mono")], input_box=["fresh", "Fresh"])
    assert app.cmd_new()
    assert app.draft.key == "fresh" and app.draft.parts == {} and app.folder is None
    assert app.draft.roles == model.Draft.from_theme("mono").roles


def test_quit_with_changes_asks_save_discard_cancel(builder):
    app = builder()
    app.select_key(("role", "link"))
    app.apply_text("#336699")
    script = Script(app, message_box=["Cancel"])
    frames = Harness(app, size=SIZE).run([["CTRL_Q"], []], max_ticks=1)
    assert len(frames) == 3 and app.draft.dirty
    kind, title, lines, buttons = script.asked[0][1][:3] + (script.asked[0][2]["buttons"],)
    assert buttons == ("Save", "Discard", "Cancel")
    Script(app, message_box=["Discard"])
    frames = Harness(app, size=SIZE).run([["CTRL_Q"], [], [], []], max_ticks=1)
    assert len(frames) < 5
    # nothing changed: no question
    app2 = builder()
    script = Script(app2)
    assert app2.request_quit() and script.asked == []


# ---- the parts of each kind and their samples ------------------------------------
BOXES = [themes.kind_part("dialog", k) for k in themes.KINDS]
TOASTS = [themes.kind_part("toast", k) for k in themes.KINDS]
LOGS = [themes.kind_part("log", k) for k in themes.KINDS]
CHOICES = ["choice", "checkbox", "radio", "toggle", "checkList", "spinBox", "segmented",
           "slider", "stepper"]
#: A colour no theme of the tests holds.
ODD = "#010203"


def rect(frame, w):
    """The cells of the widget ``w``."""
    return [frame.cell(x, y) for y in range(w.y, w.y + w.h) for x in range(w.x, w.x + w.w)]


def seen(app, frame):
    """True when ``ODD`` can be seen in the tabs: a background, or the
    colour of a character that is not blank."""
    return any(bg == ODD or (fg == ODD and ch.strip())
               for ch, fg, bg, _at in rect(frame, app.tabs))


def test_the_new_parts_are_listed_with_their_template(builder):
    app = builder()
    keys = [it.key for it in app.items_all]
    for part in BOXES + TOASTS + LOGS + CHOICES:
        assert ("part", part) in keys
        assert [("slot", part, s) for s in themes.slots_of(part)] == [
            k for k in keys if k[0] == "slot" and k[1] == part]
    for part, like in [(p, "dialog") for p in BOXES] + [(p, "toast") for p in TOASTS] + [
            (p, "log") for p in LOGS] + [("checkList", "list"), ("spinBox", "input"),
                                         ("checkbox", "choice"), ("radio", "choice"),
                                         ("toggle", "choice"), ("sidebar", "list")]:
        item = app.items_all[keys.index(("part", part))]
        assert "  like %s" % like in [text for text, _role in app._render_item(item)]
    assert ("slot", "button", "dangerFg") in keys and ("slot", "dialog", "icon") in keys


def test_an_inherited_slot_of_a_kind_names_its_template(builder):
    app = builder()
    app.select_key(("slot", "dialog", "bg"))
    assert app.apply_text("#102030")
    app.select_key(("slot", "dialog.danger", "bg"))
    assert app.status_line == "dialog.danger.bg = #102030 (inherited from dialog)"
    assert "from dialog" in [text for text, _role in app._render_item(app.current_item())]
    app.select_key(("slot", "dialog.danger", "icon"))
    assert app.status_line == "dialog.danger.icon = danger (inherited from the main theme)"


@pytest.mark.parametrize("size", [(100, 30), (120, 36)])
def test_every_kind_of_box_and_toast_is_on_the_page(builder, monkeypatch, size):
    app = builder(size=size)

    def modal(*args, **kw):
        raise AssertionError("a modal loop")
    monkeypatch.setattr(app, "modal", modal)
    assert app.select_key(("slot", "dialog.danger", "bg"))
    assert app.tabs.sel == samples.TAB_DIALOG
    frame = Harness(app, size=size).frame()
    text = frame.text()
    for title in BOXES + ["dialog"]:
        assert " %s " % title in text
    for word in ("Info", "Success", "Warning", "Danger"):
        assert " %s " % word in text
    assert text.count("Some text") == 5 and text.count("Cancel") == 5
    assert "Dropdown menu" in text              # the last extra button fits
    assert app.overlay is None


def test_a_slot_of_one_kind_of_box_is_saved_and_changes_its_sample_only(builder, env):
    app = builder()
    app.select_key(("slot", "dialog.danger", "bg"))
    h = Harness(app, size=SIZE)
    before = h.frame()
    boxes = {w.part: w for w in samples.walk([app.tabs]) if isinstance(w, samples.BoxSample)}
    assert sorted(boxes) == sorted(BOXES + ["dialog"])
    was = {part: rect(before, w) for part, w in boxes.items()}
    assert app.apply_text(ODD)
    after = h.frame()
    assert [part for part, w in boxes.items() if rect(after, w) != was[part]] == ["dialog.danger"]
    assert seen(app, after)
    app.folder = str(env["user"])
    Script(app, message_box=["Save"])           # a theme with warnings asks
    assert app.save_to(str(env["user"]))
    path = env["user"] / "dracula.json"
    loaded = themes.load_theme(str(path))
    assert loaded.parts["dialog.danger"] == {"bg": ODD}
    written = path.read_bytes()
    themes.save_theme(str(path), loaded)
    assert path.read_bytes() == written


@pytest.mark.parametrize("part", BOXES + TOASTS + LOGS + CHOICES)
def test_a_marked_slot_paints_nothing_and_every_other_one_is_seen(builder, part):
    app = builder()
    h = Harness(app, size=SIZE)
    for slot in themes.slots_of(part):
        app.draft.clear_parts()
        app.draft.set_part(part, slot, ODD)
        app.refresh()
        assert app.select_key(("slot", part, slot))
        assert app.tabs.sel == samples.tabs_of(part)[0]
        # The fg of a box of a kind colours blank cells: nothing to see.
        want = model.has_effect(part, slot) and not (part in BOXES and slot == "fg")
        assert seen(app, h.frame()) == want, (part, slot)
        mark = [text for text, _role in app._render_item(app.current_item())
                if text == app_mod.NO_EFFECT_MARK + " "]
        assert bool(mark) != model.has_effect(part, slot), (part, slot)
        assert ("paints nothing" in app.status_line) != model.has_effect(part, slot)


def test_a_part_picked_in_the_list_opens_the_tab_of_its_sample(builder):
    app = builder()
    for part, tab in [("toast.success", samples.TAB_DIALOG), ("log.warning", samples.TAB_PAGE),
                      ("toggle", samples.TAB_CHOICES), ("dialog", samples.TAB_DIALOG),
                      ("menubar", samples.TAB_DIALOG)]:        # no sample of its own: stays
        assert app.select_key(("slot", part, "bg"))
        assert app.tabs.sel == tab, part
    # a tab that holds a sample is not left, and an edit does not switch back
    app.cmd_tab(samples.TAB_FORM)
    app.select_key(("slot", "checkbox", "bg"))
    assert app.tabs.sel == samples.TAB_FORM
    app.cmd_tab(samples.TAB_TEXT)
    app.apply_text(ODD)
    assert app.tabs.sel == samples.TAB_TEXT


def test_a_click_on_a_sample_selects_the_part_of_its_kind(builder):
    app = builder()
    h = Harness(app, size=SIZE)

    def click(x, y):
        h.run([[("MOUSE_DOWN", x, y, 0), ("MOUSE_UP", x, y)]])
        return app.current_item().key

    h.frame()
    log = find(app, samples.StatusLog)
    for i, part in enumerate(LOGS):
        assert click(log.x + 3, log.y + 1 + i) == ("slot", part, "bg")
    assert click(log.x + 3, log.y + 5) == ("slot", "log", "bg")
    app.cmd_tab(samples.TAB_DIALOG)
    h.frame()
    for cls, parts in ((samples.BoxSample, BOXES), (samples.ToastSample, TOASTS)):
        for part in parts:
            sample = find(app, cls, lambda w: w.part == part)
            assert click(sample.x + 2, sample.y + 1) == ("slot", part, "bg")


def test_a_long_path_gives_way_to_the_message(builder, env):
    folder = env["tmp"] / ("a" * 50) / ("z" * 50)
    folder.mkdir(parents=True)
    themes.save_theme(str(folder / "dracula.json"), themes.THEMES["dracula"])
    app = builder(draft=model.Draft.from_file(str(folder / "dracula.json")))
    app.select_key(("slot", "menubar", "bg"))
    row = Harness(app, size=SIZE).frame().row(SIZE[1] - 1)
    assert "menubar.bg = btnBg (own)" in row
    assert "dracula.json (" in row and "…" in row and "z" * 20 + ")" in row
    Script(app, confirm=[True])                 # the file exists: overwrite it
    assert app.cmd_save()
    row = Harness(app, size=SIZE).frame().row(SIZE[1] - 1)
    assert "Saved " in row and "dracula.json  " in row and row.count("…") == 2


def test_fit_middle():
    assert app_mod.fit_middle("abcdef", 6) == "abcdef"
    assert app_mod.fit_middle("abcdefghij", 7) == "ab…ghij"
    assert app_mod.fit_middle("abc", 1) == "…"


# ---- menus and keys --------------------------------------------------------------
def test_every_menu_item_has_a_key(builder):
    app = builder()
    for _label, items in app.menubar:
        for it in items:
            if it.get("sep"):
                continue
            assert "&" in it["label"], it
    hints = {it.get("hint") for _l, items in app.menubar for it in items if not it.get("sep")}
    assert {"Ctrl+Z", "Ctrl+Y", "Ctrl+S", "F2", "F9", "F8", "F4"} <= hints
    row = app.keyrow.text(SIZE[0])
    for key in ("^S Save", "F2 Save as", "F3 Colour", "F4 Role", "F8 Inherit", "F9 Start theme"):
        assert key in row


def test_a_click_on_the_key_row_runs_the_entry(builder):
    app = builder()
    h = Harness(app, size=SIZE)
    h.frame()
    row = app.keyrow.text(SIZE[0])
    x = row.index("F9 Start")
    h.run([[("MOUSE_DOWN", x + 1, app.keyrow.y, 0), ("MOUSE_UP", x + 1, app.keyrow.y)]])
    assert app.showing_start


def _picture_at(scr, app, name):
    """Where the picture of logo ``name`` is on ``scr``, drawn with quarter
    blocks in its largest room, or None."""
    from console_ui import logo
    from console_ui.screen import Screen
    from console_ui.themes import part
    from console_ui.widgets_image import Image
    cols, rows = 50, 23
    want = Screen(cols, rows)
    Image(0, 0, cols, rows, source=logo.picture(name, 256), mode="quad",
          bg=part(app.palette, "dialog", "bg")).draw(want, app.palette, app, False)

    def row(s, x, y):
        i = s._i(x, y)
        return s.ch[i:i + cols], s.fg[i:i + cols], s.bg[i:i + cols]

    for y in range(scr.rows - rows + 1):
        for x in range(scr.cols - cols + 1):
            if all(row(scr, x, y + r) == row(want, 0, r) for r in range(rows)):
                return x, y
    return None


def test_the_system_menu_is_first(monkeypatch):
    app = make()
    label, items = app.menus()[0]
    assert label == app.SYSTEM_MENU_LABEL
    items = [it for it in items if not it.get("sep")]
    assert [it["action_id"] for it in items] == [
        "app.help", "app.theme", "app.language", "app.fps", "app.uncapped", "app.about", "app.quit"]
    ran = []
    monkeypatch.setattr(app, "cmd_open", lambda: ran.append("open"))
    monkeypatch.setattr(app, "request_quit", lambda: ran.append("quit"))
    items[1]["action"](app)             # Theme: another draft, never the picker of the library
    items[-1]["action"](app)            # Quit: the one that asks about unsaved changes
    assert ran == ["open", "quit"]


def test_the_about_box_shows_the_contheme_logo(monkeypatch):
    import console_ui
    from console_ui import keyboard
    from console_ui.screen import Screen
    from apps.contheme import __version__
    monkeypatch.setenv("CONUI_GRAPHICS", "cells")
    app = make()
    assert app.LOGO == "CONTHEME"
    lines = app.about_lines()
    assert lines[:3] == ["The Console UI Theme Builder", "ConTHEME:    v%s" % __version__,
                         "Console UI:  v%s" % console_ui.__version__]
    assert " ".join(line[13:] for line in lines[3:-1]) == app.core_text()
    assert lines[-1] == "(c) 2026 by dprezzz of DEF IT"
    shots, keys = [], ["ESCAPE"]

    def repaint():
        scr = Screen(app.cols, app.rows)
        scr.clear()
        app.overlay(scr)
        shots.append(scr)

    monkeypatch.setattr(app, "repaint", repaint)
    monkeypatch.setattr(keyboard, "pump_input", lambda *a, **k: [keys.pop(0)])
    app.run_action("app.about")
    assert len(shots) == 1 and not keys
    scr = shots[0]
    assert _picture_at(scr, app, "CONTHEME") is not None
    text = "\n".join("".join(scr.ch[scr._i(x, y)] for x in range(scr.cols))
                     for y in range(scr.rows))
    assert all(line in text for line in lines)


# ---- the wheel over the list of parts ----------------------------------------------
def test_the_wheel_moves_the_list_of_parts_under_the_pointer(builder):
    app = builder()
    h = Harness(app, size=SIZE)
    h.frame()
    lst = app.list
    x, y = lst.x + 3, lst.y + 3
    # The focus is in the list: the wheel moves it.
    before = lst.sel
    h.run([[("MOUSE_WHEEL_DOWN", x, y)]])
    assert lst.sel == before + 1
    # After a click on an example the focus is elsewhere; the wheel still
    # goes to the list the pointer is over, and the example is left alone.
    side = find(app, ListBox, lambda w: w.part == "sidebar")
    h.run([[("MOUSE_DOWN", side.x + 3, side.y + 2, 0), ("MOUSE_UP", side.x + 3, side.y + 2)]])
    before, there = lst.sel, side.sel
    h.run([[("MOUSE_WHEEL_DOWN", x, y)], [("MOUSE_WHEEL_DOWN", x, y)]])
    assert (lst.sel, side.sel) == (before + 2, there)
    h.run([[("MOUSE_WHEEL_UP", x, y)]])
    assert lst.sel == before + 1
