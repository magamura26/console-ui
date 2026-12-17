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
    assert f.row(0).lstrip().startswith("Theme")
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
    assert any("inherited" in text for text, _role in seg)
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
    btn = find(app, samples.Button, lambda w: getattr(w, "example_part", None) == "toast")
    assert app._focus(btn)
    h.run([["ENTER"]])
    assert app.current_item().key == ("slot", "toast", "bg")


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


def _logo_at(scr, name, size):
    from console_ui import logo
    want = logo.cells(name, size)

    def cell(x, y):
        i = scr._i(x, y)
        return scr.ch[i], scr.fg[i], scr.bg[i]

    for y in range(scr.rows - len(want) + 1):
        for x in range(scr.cols - size + 1):
            if all(cell(x + c, y + r) == want[r][c]
                   for r in range(len(want)) for c in range(size)):
                return x, y
    return None


def test_the_about_box_shows_the_contheme_logo(monkeypatch):
    import console_ui
    from console_ui import keyboard
    from console_ui.screen import Screen
    from apps.contheme import __version__
    app = make()
    assert app.LOGO == "CONTHEME"
    assert app.about_lines() == ["ConTheme %s Theme Builder" % __version__,
                                 " made with console_ui v%s" % console_ui.__version__]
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
    assert _logo_at(scr, "CONTHEME", 32) is not None
    text = "\n".join("".join(scr.ch[scr._i(x, y)] for x in range(scr.cols))
                     for y in range(scr.rows))
    assert "ConTheme %s Theme Builder" % __version__ in text
    assert "(c)" not in text
