import json
import os

import pytest

from console_ui import themes
from apps.contheme import model
from apps.contheme.model import Draft, ROLE_GROUPS, save, valid_key

BUNDLED = [key for key, _ in themes._list_dir(themes._THEME_DIR_PATH)]


def _plain(key="plain", name="Plain"):
    """A draft that causes no finding of its own: dracula without parts,
    with a table head that differs from the rows."""
    d = Draft.new(key, name, base="dracula")
    d.set_part("tableHead", "bg", "#000000")
    return d


def _read(path):
    with open(path, "rb") as f:
        return f.read()


def _warns(d, word):
    return [f for f in d.findings() if f.startswith("WARN: ") and word in f]


def test_conftest_keeps_the_machine_folder_out():
    assert os.environ["CONUI_THEMES_DIR"] == themes.user_dir()
    assert os.listdir(themes.user_dir()) == []


def test_role_groups_hold_every_role_once():
    names = [r for _, roles in ROLE_GROUPS for r in roles]
    assert len(names) == len(set(names)) == 35
    assert set(names) == themes.ROLE_KEYS


@pytest.mark.parametrize("key", BUNDLED)
def test_bundled_theme_round_trips(key, tmp_path):
    d = Draft.from_theme(key)
    assert d.source == os.path.join(themes._THEME_DIR_PATH, key + ".json")
    assert not d.dirty
    path = save(d, tmp_path)
    assert path == os.path.join(str(tmp_path), key + ".json")
    back = themes.load_theme(path)
    orig = themes.THEMES[key]
    assert dict(back) == dict(orig)
    assert getattr(back, "parts", None) == getattr(orig, "parts", None)
    assert getattr(back, "syntax", None) == getattr(orig, "syntax", None)
    assert _read(path) == _read(os.path.join(themes._THEME_DIR_PATH, key + ".json"))
    assert d.source == path and not d.dirty


def test_from_file_keeps_parts_and_syntax(tmp_path):
    p = tmp_path / "mine.json"
    obj = themes.dump_theme(themes.THEMES["dracula"])
    obj["syntax"] = {"keyword": "accent"}
    p.write_text(json.dumps(obj), encoding="utf-8")
    d = Draft.from_file(p)
    assert d.key == "mine" and d.source == str(p)
    assert d.syntax == {"keyword": "accent"}
    assert d.parts == themes.THEMES["dracula"].parts
    back = themes.load_theme(save(d, tmp_path / "out"))
    assert back.syntax == {"keyword": "accent"}


def test_draft_without_parts_writes_no_parts_key(tmp_path):
    d = Draft.new("bare", "Bare", base="dracula")
    assert d.parts == {} and d.dirty and d.source is None
    data = json.loads(_read(save(d, tmp_path)).decode("utf-8"))
    assert "parts" not in data and data["name"] == "Bare"
    assert not d.dirty


def test_new_needs_a_known_base():
    with pytest.raises(ValueError):
        Draft.new("x", "X", base="no-such-theme")


def test_clear_parts_is_one_step():
    d = Draft.from_theme("dracula")
    assert d.parts
    assert d.clear_parts()
    assert d.parts == {}
    assert not d.clear_parts()          # nothing left: no step
    d.undo()
    assert d.parts == themes.THEMES["dracula"].parts
    assert not d.can_undo


def test_set_and_clear_round_trip_bytes(tmp_path):
    d = Draft.from_theme("dracula")
    first = _read(save(d, tmp_path / "a"))
    d.set_part("menu", "fg", "#ABC")
    assert d.parts["menu"] == {"fg": "#aabbcc"}
    d.set_part("menubar", "fg", "accent")
    d.clear_part("menu", "fg")
    d.clear_part("menubar", "fg")
    assert "menu" not in d.parts
    assert _read(save(d, tmp_path / "b")) == first


def test_undo_redo_mixed():
    d = Draft.from_theme("dracula")
    s0 = d.palette()
    d.set_role("text", "#FFF")
    d.set_part("menubar", "bg", "#123456")
    d.rename(key="drac2", name="Drac 2")
    d.clear_part("menubar")
    assert d.roles["text"] == "#ffffff"
    assert "menubar" not in d.parts
    assert d.undo() and d.parts["menubar"]["bg"] == "#123456"
    assert d.undo() and (d.key, d.name) == ("dracula", "Dracula")
    assert d.redo() and (d.key, d.name) == ("drac2", "Drac 2")
    assert d.undo() and d.undo() and d.undo()
    assert not d.can_undo and d.can_redo
    assert d.palette() == s0 and d.parts == s0.parts
    assert not d.dirty
    assert d.redo() and d.roles["text"] == "#ffffff" and d.dirty
    d.set_role("winBg", "#000000")      # a new step drops the redo list
    assert not d.can_redo


def test_same_value_adds_no_step():
    d = Draft.from_theme("dracula")
    assert not d.set_role("text", d.roles["text"].upper())
    d.set_part("menu", "fg", "accent")
    assert not d.set_part("menu", "fg", "accent")
    assert not d.rename(key="dracula")
    assert not d.clear_part("tooltip")
    d.undo()
    assert not d.can_undo


@pytest.mark.parametrize("call", [
    lambda d: d.set_role("text", "red"),
    lambda d: d.set_role("text", "#12345"),
    lambda d: d.set_role("noSuchRole", "#123456"),
    lambda d: d.set_part("menubar", "bg", "notARole"),
    lambda d: d.set_part("menubar", "bg", 5),
    lambda d: d.set_part("menubar", "noSuchSlot", "accent"),
])
def test_bad_value_changes_nothing(call):
    d = Draft.from_theme("dracula")
    before = d._state()
    with pytest.raises(ValueError):
        call(d)
    assert d._state() == before and not d.can_undo


def test_bad_part_value_uses_check_parts_words():
    d = Draft.from_theme("dracula")
    with pytest.raises(ValueError) as e:
        d.set_part("menubar", "bg", "nope")
    with pytest.raises(ValueError) as ref:
        themes.check_parts("draft", {"menubar": {"bg": "nope"}})
    assert str(e.value) == str(ref.value)


def test_rows_cover_roles_and_slots():
    d = Draft.from_theme("dracula")
    rows = d.rows()
    roles = [r.slot for r in rows if r.kind == "role"]
    assert sorted(roles) == sorted(themes.ROLE_KEYS)
    slots = [(r.part, r.slot) for r in rows if r.kind == "part"]
    want = [(p, s) for p in themes.part_names() for s in themes.slots_of(p)]
    assert slots == want
    pal = d.palette()
    for r in rows:
        if r.kind == "part":
            assert r.value == themes.part(pal, r.part, r.slot)
            assert r.colour == (pal[r.value] if r.via else r.value)
            assert r.via == (r.value if r.value in themes.ROLE_KEYS else None)
        else:
            assert r.own and r.colour == d.roles[r.slot]


def test_rows_own_and_origin(monkeypatch):
    monkeypatch.setattr(themes, "_REGISTERED", dict(themes._REGISTERED))
    themes.register_part("sampleSide", like="list")
    d = Draft.new("t", "T", base="dracula")
    d.set_part("menubar", "bg", "#101010")
    d.set_part("list", "selBg", "danger")

    def row(part, slot):
        return next(r for r in d.rows() if r.part == part and r.slot == slot)

    r = row("menubar", "bg")
    assert (r.own, r.origin, r.value, r.via, r.colour) == (True, "theme", "#101010", None, "#101010")
    r = row("sampleSide", "selBg")
    assert (r.own, r.origin, r.value, r.via) == (False, "like", "danger", "danger")
    assert r.colour == d.roles["danger"]
    r = row("menubar", "fg")
    assert (r.own, r.origin, r.value) == (False, "default", "text")
    d.set_part("sampleSide", "selBg", "accent")
    r = row("sampleSide", "selBg")
    assert (r.own, r.origin, r.value) == (True, "theme", "accent")


def test_valid_key():
    for good in ("a", "0", "dracula", "my-theme_2", "a" * 40):
        assert valid_key(good)
    for bad in ("", "-a", "_a", "A", "my theme", "a.b", "a" * 41, "ü", None):
        assert not valid_key(bad)


def test_plain_draft_has_no_finding():
    assert _plain().findings() == []


def test_error_bad_key_and_empty_name(tmp_path):
    d = _plain(key="Bad Key", name="  ")
    errs = [f for f in d.findings() if f.startswith("ERROR: ")]
    assert errs == [
        "ERROR: the key 'Bad Key' is not valid "
        "(expected [a-z0-9][a-z0-9_-]*, at most 40 characters)",
        "ERROR: the name is empty",
    ]
    with pytest.raises(ValueError):
        save(d, tmp_path)
    assert os.listdir(tmp_path) == [] and d.source is None
    d.rename(key="good", name="Good")
    assert d.findings() == []


@pytest.mark.parametrize("fg,bg,label", [
    ("text", "winBg", "text on winBg"),
    ("text", "winBg2", "text on winBg2"),
    ("inputFg", "inputBg", "inputFg on inputBg"),
    ("btnFg", "btnBg", "btnFg on btnBg"),
    ("btnFocusFg", "btnFocusBg", "btnFocusFg on btnFocusBg"),
    ("selFg", "selBg", "selFg on selBg"),
    ("accentFg", "accent", "accentFg on accent"),
])
def test_warn_low_contrast_roles(fg, bg, label):
    d = _plain()
    d.set_role(fg, d.roles[bg])
    found = [f for f in _warns(d, label)
             if label in f.split("): ", 1)[1].split(", ")]
    assert len(found) == 1
    assert "has a contrast of 1.0 (under 3.0)" in found[0]
    assert d.roles[bg] in found[0]


@pytest.mark.parametrize("part,fg,bg", [
    ("dialog", "titleFg", "titleBg"),
    ("window", "barFg", "barBg"),
    ("menubar", "fg", "bg"),
    ("tableHead", "fg", "bg"),
])
def test_warn_low_contrast_parts(part, fg, bg):
    d = _plain()
    label = f"{part}.{fg} on {part}.{bg}"
    assert not _warns(d, label)
    d.set_part(part, fg, "#222222")
    d.set_part(part, bg, "#202020")
    found = _warns(d, label)
    assert len(found) == 1
    assert found[0].startswith("WARN: text #222222 on #202020 has a contrast of 1.")


def test_a_box_of_a_kind_is_judged_by_its_text_and_dead_slots_are_not():
    d = _plain()
    d.set_part("dialog.danger", "bg", "#202020")
    d.set_part("dialog.danger", "dim", "#222222")
    d.set_part("toggle", "bg", "#202020")
    d.set_part("toggle", "fg", "#222222")       # a Toggle never paints it
    assert len(_warns(d, "dialog.danger.dim on dialog.danger.bg")) == 1
    assert not _warns(d, "dialog.danger.fg on")
    assert not _warns(d, "toggle.fg on")


def test_one_warning_per_colour_pair_names_every_place():
    d = _plain()
    d.set_role("text", d.roles["winBg2"])
    found = _warns(d, "text on winBg2")
    assert len(found) == 1
    assert "menu.fg on menu.bg" in found[0]     # same two colours, same line


@pytest.mark.parametrize("a,b,setup", [
    ("menubar.bg", "winBg", lambda d: d.set_part("menubar", "bg", "winBg")),
    ("tableHead.bg", "table.rowBg", lambda d: d.clear_part("tableHead")),
    ("tableHead.bg", "table.altBg",
     lambda d: d.set_part("tableHead", "bg", d.roles["winBg2"])),
])
def test_warn_surfaces(a, b, setup):
    d = _plain()
    assert not _warns(d, "do not differ")
    setup(d)
    found = _warns(d, f"{a} ")
    found = [f for f in found if "do not differ" in f and f" {b} " in f]
    assert len(found) == 1
    assert "(under 1.15)" in found[0]


def test_warn_unknown_part(tmp_path):
    d = _plain()
    assert not _warns(d, "not in the catalogue")
    d.set_part("myWidget", "bg", "accent")
    assert _warns(d, "not in the catalogue") == [
        "WARN: the part 'myWidget' is not in the catalogue; it is kept"]
    back = themes.load_theme(save(d, tmp_path))      # warnings do not stop a save
    assert back.parts["myWidget"] == {"bg": "accent"}


def test_findings_are_stable():
    d = _plain(key="X", name="")
    d.set_role("text", d.roles["winBg"])
    d.set_part("zeta", "bg", "accent")
    d.set_part("alpha", "bg", "accent")
    d.set_part("menubar", "bg", "winBg")
    f = d.findings()
    assert f == d.findings()
    kinds = [x.split(": ", 1)[0] for x in f]
    assert kinds == sorted(kinds, key=lambda k: k != "ERROR")
    assert f[-2:] == [
        "WARN: the part 'alpha' is not in the catalogue; it is kept",
        "WARN: the part 'zeta' is not in the catalogue; it is kept",
    ]


def test_palette_is_a_new_object_ready_for_themes():
    d = Draft.from_theme("dracula")
    p1, p2 = d.palette(), d.palette()
    assert p1 is not p2 and p1.parts is not d.parts
    assert isinstance(p1, themes.Palette) and p1["name"] == "Dracula"
    p1.parts["menubar"]["bg"] = "#000000"
    assert d.parts["menubar"]["bg"] != "#000000"
    assert Draft.new("n", "N", base="dracula").palette().parts is None


def test_save_writes_only_in_the_folder(tmp_path):
    d = _plain()
    out = tmp_path / "deep" / "folder"
    path = save(d, out)
    assert os.listdir(out) == ["plain.json"]
    assert os.path.dirname(path) == str(out)
    assert os.listdir(themes.user_dir()) == []
    assert model.Draft.from_file(path).roles == d.roles
