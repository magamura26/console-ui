"""The folder of the user's themes and the theme writer (console_ui.themes):
``user_dir()``, the user's folder in ``ThemeMap``, ``rescan()`` / ``refresh()``,
``dump_theme``, ``save_theme`` and ``part_origin``. Every test works in
``tmp_path``; none reads or writes the machine's own folders."""
import json
import os
import sys
import types

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401  (real module on Unix)
except Exception:  # noqa: BLE001  - Windows: stub both (tty imports termios too)
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

from console_ui import config, themes            # noqa: E402

BUNDLED = themes._THEME_DIR_PATH
BUNDLED_KEYS = [key for key, _ in themes._list_dir(BUNDLED)]


def _bundled_file(key):
    return os.path.join(BUNDLED, key + ".json")


def _raw(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _write(directory, key, base="dracula", **over):
    data = dict(_raw(_bundled_file(base)))
    data.update(over)
    os.makedirs(str(directory), exist_ok=True)
    path = os.path.join(str(directory), key + ".json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f)
    return path


@pytest.fixture
def registered():
    before = dict(themes._REGISTERED)
    yield
    themes._REGISTERED.clear()
    themes._REGISTERED.update(before)


# ---- user_dir ----------------------------------------------------------------

def test_user_dir_is_the_variable_when_set(tmp_path, monkeypatch):
    gone = str(tmp_path / "not-there")
    monkeypatch.setenv("CONUI_THEMES_DIR", gone)
    assert themes.user_dir() == gone
    assert not os.path.exists(gone)               # creates nothing


def test_user_dir_is_beside_the_config_file(tmp_path, monkeypatch):
    monkeypatch.delenv("CONUI_THEMES_DIR", raising=False)
    monkeypatch.setattr(config, "default_path",
                        lambda: str(tmp_path / "cfg" / "config.json"))
    assert themes.user_dir() == os.path.join(str(tmp_path / "cfg"), "themes")
    assert not (tmp_path / "cfg").exists()         # creates nothing


def test_role_order_holds_every_role_once():
    assert len(themes._ROLE_ORDER) == len(themes.ROLE_KEYS)
    assert set(themes._ROLE_ORDER) == set(themes.ROLE_KEYS)


# ---- ThemeMap and the user's folder ---------------------------------------------

def test_without_the_folder_the_keys_are_the_bundled_ones(tmp_path, monkeypatch):
    monkeypatch.setenv("CONUI_THEMES_DIR", str(tmp_path / "none"))
    assert list(themes.ThemeMap()) == BUNDLED_KEYS
    assert list(themes.ThemeMap(user=str(tmp_path / "none"))) == BUNDLED_KEYS
    assert themes.ordered(themes.ThemeMap()) == themes.ordered(themes.ThemeMap(user=""))


def test_default_map_follows_the_folder_beside_the_config(tmp_path, monkeypatch):
    monkeypatch.delenv("CONUI_THEMES_DIR", raising=False)
    monkeypatch.setattr(config, "default_path",
                        lambda: str(tmp_path / "cfg" / "config.json"))
    assert list(themes.ThemeMap()) == BUNDLED_KEYS
    _write(tmp_path / "cfg" / "themes", "mine", name="Mine")
    m = themes.ThemeMap()
    assert list(m) == BUNDLED_KEYS + ["mine"]
    assert m["mine"]["name"] == "Mine"


def test_a_user_file_is_listed_after_the_bundled_ones(tmp_path, monkeypatch):
    user = tmp_path / "user"
    monkeypatch.setenv("CONUI_THEMES_DIR", str(user))
    _write(user, "zz-mine", name="Mine")
    _write(user, "aa-mine", name="Also mine")
    m = themes.ThemeMap()
    assert list(m) == BUNDLED_KEYS + ["aa-mine", "zz-mine"]
    assert m["zz-mine"]["name"] == "Mine"


def test_a_user_file_with_a_bundled_name_replaces_it_in_place(tmp_path):
    user = tmp_path / "user"
    _write(user, "dracula", name="My Dracula")
    m = themes.ThemeMap(user=str(user))
    assert list(m) == BUNDLED_KEYS
    assert m["dracula"]["name"] == "My Dracula"


def test_listing_opens_no_file(tmp_path, monkeypatch):
    user = tmp_path / "user"
    _write(user, "mine")
    reads = []
    real = themes.load_theme
    monkeypatch.setattr(themes, "load_theme", lambda p: reads.append(p) or real(p))
    m = themes.ThemeMap(user=str(user))
    assert "mine" in m and len(m) == len(BUNDLED_KEYS) + 1
    m.rescan()
    assert reads == []


# ---- rescan / refresh -------------------------------------------------------------

def test_rescan_finds_a_new_file_and_keeps_a_read_palette(tmp_path):
    user = tmp_path / "user"
    m = themes.ThemeMap(user=str(user))
    dracula = m["dracula"]
    assert "mine" not in m
    _write(user, "mine", name="Mine")
    assert "mine" not in m                        # not listed until rescan
    assert m.rescan() is m
    assert list(m) == BUNDLED_KEYS + ["mine"]
    assert m["dracula"] is dracula
    assert m["mine"]["name"] == "Mine"


def test_rescan_reads_a_changed_file_again(tmp_path):
    user = tmp_path / "user"
    path = _write(user, "mine", name="One")
    m = themes.ThemeMap(user=str(user))
    first = m["mine"]
    _write(user, "mine", name="Two")
    st = os.stat(path)
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))
    m.rescan()
    assert m["mine"] is not first
    assert m["mine"]["name"] == "Two"


def test_rescan_drops_a_gone_file_and_keeps_an_assigned_palette(tmp_path):
    user = tmp_path / "user"
    path = _write(user, "mine")
    m = themes.ThemeMap(user=str(user))
    m["mine"]
    draft = dict(m["dracula"], name="Draft")
    m["_draft"] = draft
    own = dict(m["dracula"], name="Own amber")
    m["amber"] = own                              # an assigned palette over a file
    os.remove(path)
    m.rescan()
    assert "mine" not in m
    assert m["_draft"] is draft
    assert m["amber"] is own
    assert list(m) == BUNDLED_KEYS + ["_draft"]


def test_rescan_follows_a_user_file_that_now_overrides(tmp_path):
    user = tmp_path / "user"
    m = themes.ThemeMap(user=str(user))
    bundled = m["dracula"]
    _write(user, "dracula", name="My Dracula")
    m.rescan()
    assert m["dracula"] is not bundled
    assert m["dracula"]["name"] == "My Dracula"


def test_refresh_rescans_the_module_map(monkeypatch):
    calls = []
    monkeypatch.setattr(themes.THEMES, "rescan", lambda: calls.append(1) or "done",
                        raising=False)
    assert themes.refresh() == "done"
    assert calls == [1]


# ---- dump_theme / save_theme ------------------------------------------------------

@pytest.mark.parametrize("key", BUNDLED_KEYS)
def test_dump_of_a_bundled_theme_is_its_file_in_order(key):
    path = _bundled_file(key)
    raw = _raw(path)
    got = themes.dump_theme(themes.load_theme(path))
    assert got == raw
    assert list(got) == list(raw)
    for name in raw.get("parts", {}):
        assert list(got["parts"]) == list(raw["parts"])
        assert list(got["parts"][name]) == list(raw["parts"][name])


@pytest.mark.parametrize("key", BUNDLED_KEYS)
def test_save_then_load_gives_an_equal_palette(tmp_path, key):
    pal = themes.load_theme(_bundled_file(key))
    out = str(tmp_path / "deep" / "er" / (key + ".json"))
    assert themes.save_theme(out, pal) == out
    back = themes.load_theme(out)
    assert back == pal
    assert getattr(back, "parts", None) == getattr(pal, "parts", None)
    assert getattr(back, "syntax", None) == getattr(pal, "syntax", None)
    assert os.listdir(str(tmp_path / "deep" / "er")) == [key + ".json"]


def test_saved_text_is_utf8_indent_2_with_a_final_newline(tmp_path):
    pal = dict(themes.load_theme(_bundled_file("dracula")))
    out = str(tmp_path / "t.json")
    themes.save_theme(out, pal, name="Drácula ő")
    with open(out, "rb") as f:
        data = f.read()
    assert data.endswith(b"}\n") and b"\r\n" not in data
    text = data.decode("utf-8")
    assert '"name": "Drácula ő"' in text
    assert text == json.dumps(json.loads(text), indent=2, ensure_ascii=False) + "\n"


def test_save_keeps_parts_and_syntax(tmp_path):
    pal = themes.Palette(themes.load_theme(_bundled_file("dracula")))
    pal.parts = {"menubar": {"bg": "accent"}, "zzSidebar": {"bg": "#123456"}}
    pal.syntax = {"keyword": "accent", "string": "#00ff00"}
    out = str(tmp_path / "t.json")
    themes.save_theme(out, pal)
    back = themes.load_theme(out)
    assert back.parts == pal.parts and back.syntax == pal.syntax
    assert list(_raw(out))[-2:] == ["parts", "syntax"]


def test_dump_leaves_empty_parts_out():
    pal = themes.Palette(themes.load_theme(_bundled_file("dracula")))
    pal.parts = {"menubar": {}, "tableHead": {"bg": "border"}}
    assert themes.dump_theme(pal)["parts"] == {"tableHead": {"bg": "border"}}
    pal.parts = {"menubar": {}}
    assert "parts" not in themes.dump_theme(pal)
    pal.parts = {}
    assert "parts" not in themes.dump_theme(pal)


def test_dump_of_a_plain_dict_and_the_name_argument():
    plain = dict(themes.load_theme(_bundled_file("amber")))
    got = themes.dump_theme(plain, name="Other")
    assert list(got) == ["name"] + list(themes._ROLE_ORDER)
    assert got["name"] == "Other"
    assert themes.dump_theme(plain)["name"] == plain["name"]


@pytest.mark.parametrize("bad", [
    {"accent": "red"},
    {"parts": {"menubar": {"bg": "nope"}}},
    {"parts": {"menubar": {"nope": "accent"}}},
])
def test_a_bad_palette_is_not_written(tmp_path, bad):
    pal = themes.Palette(themes.load_theme(_bundled_file("dracula")))
    bad = dict(bad)
    parts = bad.pop("parts", None)
    pal.update(bad)
    pal.parts = parts
    out = str(tmp_path / "t.json")
    with open(out, "w", encoding="utf-8") as f:
        f.write("old")
    with pytest.raises(ValueError) as err:
        themes.save_theme(out, pal)
    assert out in str(err.value)
    assert os.listdir(str(tmp_path)) == ["t.json"]  # no temporary file left
    with open(out, encoding="utf-8") as f:
        assert f.read() == "old"


def test_a_missing_role_is_named_and_not_written(tmp_path):
    pal = dict(themes.load_theme(_bundled_file("dracula")))
    del pal["hotkey"]
    out = str(tmp_path / "t.json")
    with pytest.raises(ValueError, match="hotkey"):
        themes.save_theme(out, pal)
    assert os.listdir(str(tmp_path)) == []


def test_save_does_not_register(tmp_path):
    user = tmp_path / "user"
    m = themes.ThemeMap(user=str(user))
    themes.save_theme(str(user / "fresh.json"), m["dracula"], name="Fresh")
    assert "fresh" not in m
    assert "fresh" not in themes.THEMES
    m.rescan()
    assert m["fresh"]["name"] == "Fresh"


# ---- part_origin ---------------------------------------------------------------------

def test_part_origin_agrees_with_part_for_every_slot():
    pals = [None, {}, themes.load_theme(_bundled_file("dracula"))]
    for key in BUNDLED_KEYS:
        pals.append(themes.load_theme(_bundled_file(key)))
    for pal in pals:
        own = getattr(pal, "parts", None) or {}
        for name, slots in themes.PARTS.items():
            for slot, default in slots.items():
                value, origin = themes.part_origin(pal, name, slot)
                assert value == themes.part(pal, name, slot)
                if slot in own.get(name, {}):
                    assert (value, origin) == (own[name][slot], "theme")
                else:
                    assert (value, origin) == (default, "default")


def test_part_origin_reports_the_three_origins(registered):
    themes.register_part("zzSidebar", {"glow": "#abcdef"}, like="list")
    pal = themes.Palette(themes.load_theme(_bundled_file("dracula")))
    pal.parts = {"list": {"bg": "#111111", "fg": "accent"},
                 "zzSidebar": {"fg": "#222222"}}
    assert themes.part_origin(pal, "zzSidebar", "fg") == ("#222222", "theme")
    assert themes.part_origin(pal, "zzSidebar", "bg") == ("#111111", "like")
    assert themes.part_origin(pal, "zzSidebar", "selBg") == ("selBg", "default")
    assert themes.part_origin(pal, "zzSidebar", "glow") == ("#abcdef", "default")
    assert themes.part_origin(pal, "list", "bg") == ("#111111", "theme")
    assert themes.part_origin(pal, "list", "selFg") == ("selFg", "default")
    for slot in themes.slots_of("zzSidebar"):
        assert themes.part_origin(pal, "zzSidebar", slot)[0] == themes.part(pal, "zzSidebar", slot)
    with pytest.raises(KeyError):
        themes.part_origin(pal, "zzNope", "bg")
    with pytest.raises(KeyError):
        themes.part_origin(pal, "list", "nope")


@pytest.mark.parametrize("key", BUNDLED_KEYS)
def test_a_saved_bundled_theme_is_its_file_byte_for_byte(key, tmp_path):
    # The bundled files are kept in the writer's own layout, so saving an
    # unchanged bundled theme changes nothing in the file.
    path = _bundled_file(key)
    out = themes.save_theme(str(tmp_path / (key + ".json")), themes.load_theme(path))
    with open(path, "rb") as f:
        want = f.read()
    with open(out, "rb") as f:
        assert f.read() == want.replace(b"\r\n", b"\n")
