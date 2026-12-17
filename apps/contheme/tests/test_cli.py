"""The command line of ConTheme: --check, --list, and how the screen is
opened. Nothing here draws a screen; every folder is a temporary one."""
import ast
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from console_ui import themes

from apps.contheme import __main__ as cli
from apps.contheme.app import DRAFT_KEY, ThemeBuilder

APP_DIR = Path(__file__).resolve().parents[1]
REPO = APP_DIR.parents[1]


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    user = tmp_path / "user"
    user.mkdir()
    monkeypatch.setenv("CONUI_THEMES_DIR", str(user))
    monkeypatch.setenv("CONUI_CONFIG", str(tmp_path / "config.json"))
    kept = dict(themes.THEMES._slots())
    read = dict(themes.THEMES._read)
    yield {"user": user, "tmp": tmp_path}
    themes.THEMES._d = kept
    themes.THEMES._read = read


def _env(tmp_path):
    e = dict(os.environ)
    e["CONUI_THEMES_DIR"] = str(tmp_path / "user")
    e["CONUI_CONFIG"] = str(tmp_path / "config.json")
    e["PYTHONIOENCODING"] = "utf-8"
    return e


def _theme_file(folder, filename, **changes):
    data = themes.dump_theme(themes.THEMES["dracula"])
    data.update(changes)
    path = Path(folder) / filename
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_launch_from_app_directory():
    result = subprocess.run([sys.executable, "-S", ".", "--help"], cwd=APP_DIR,
                            capture_output=True, text=True, check=True)
    assert "usage: contheme" in result.stdout


def test_list_as_a_module_from_the_checkout(tmp_path):
    _theme_file(tmp_path / "user", "mine.json", name="Mine")
    result = subprocess.run([sys.executable, "-m", "apps.contheme", "--list"], cwd=REPO,
                            capture_output=True, text=True, env=_env(tmp_path), check=True)
    lines = result.stdout.splitlines()
    dracula = [ln for ln in lines if ln.split()[0] == "dracula"]
    assert dracula and "Dracula" in dracula[0] and dracula[0].rstrip().endswith("themes")
    mine = [ln for ln in lines if ln.split()[0] == "mine"]
    assert mine and str(tmp_path / "user") in mine[0]
    assert not any(ln.startswith("_") for ln in lines)


def test_list_names_a_file_that_does_not_load(env):
    (env["user"] / "broken.json").write_text("{}", encoding="utf-8")
    themes.refresh()
    out = io.StringIO()
    assert cli.list_themes(out) == 0
    line = [ln for ln in out.getvalue().splitlines() if ln.startswith("broken")][0]
    assert "does not load" in line


def test_check_a_good_file(tmp_path):
    path = _theme_file(tmp_path, "good.json")
    result = subprocess.run([sys.executable, "-m", "apps.contheme", "--check", str(path)],
                            cwd=REPO, capture_output=True, text=True, env=_env(tmp_path))
    assert result.returncode == 0, result.stdout + result.stderr
    assert "No findings." in result.stdout


def test_check_a_file_with_warnings_only(tmp_path):
    path = tmp_path / "warm.json"
    themes.save_theme(str(path), themes.THEMES["solarized-dark"])
    out = io.StringIO()
    assert cli.check(str(path), out) == 0
    assert out.getvalue().startswith("WARN: ")


def test_check_a_file_with_an_error(tmp_path):
    path = _theme_file(tmp_path, "Not A Key.json")
    out = io.StringIO()
    assert cli.check(str(path), out) == 1
    assert "ERROR: the key 'Not A Key' is not valid" in out.getvalue()


def test_check_a_broken_file(tmp_path):
    path = _theme_file(tmp_path, "broken.json", accent="red")
    result = subprocess.run([sys.executable, "-m", "apps.contheme", "--check", str(path)],
                            cwd=REPO, capture_output=True, text=True, env=_env(tmp_path))
    assert result.returncode == 2
    assert "accent" in result.stdout and "invalid color value" in result.stdout
    out = io.StringIO()
    assert cli.check(str(tmp_path / "missing.json"), out) == 2


@pytest.fixture
def opened(monkeypatch):
    seen = []

    def run(app):
        seen.append((app.draft, app.folder, DRAFT_KEY in themes.THEMES))
    monkeypatch.setattr(ThemeBuilder, "run", run)
    return seen


def test_main_opens_the_screen(opened, tmp_path, capsys):
    assert cli.main(["dracula"]) == 0
    draft, folder, registered = opened[-1]
    assert draft.key == "dracula" and registered
    assert DRAFT_KEY not in themes.THEMES               # closed again
    path = _theme_file(tmp_path, "fromfile.json")
    assert cli.main([str(path), "--out", str(tmp_path / "out")]) == 0
    draft, folder, _ = opened[-1]
    assert draft.key == "fromfile" and folder == str(tmp_path / "out")
    assert cli.main(["--new", "fresh", "--from", "mono"]) == 0
    draft, folder, _ = opened[-1]
    assert draft.key == "fresh" and draft.source is None and folder is None
    # no theme named: the config file's, else the default
    (tmp_path / "config.json").write_text(json.dumps({"theme": "amber"}), encoding="utf-8")
    assert cli.main([]) == 0
    assert opened[-1][0].key == "amber"


def test_main_refuses_what_it_cannot_open(opened, capsys):
    assert cli.main(["no-such-theme"]) == 2
    assert "no theme or file" in capsys.readouterr().err
    assert cli.main(["--new", "fresh"]) == 2
    assert "--from" in capsys.readouterr().err
    assert opened == []


def test_the_sources_parse_at_python_3_9():
    for path in sorted(APP_DIR.rglob("*.py")):
        if "build" in path.parts:
            continue
        ast.parse(path.read_text(encoding="utf-8"), str(path), feature_version=(3, 9))
