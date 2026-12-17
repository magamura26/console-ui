"""The README names every key of the program and every command line option."""
import re
from pathlib import Path

from apps.contheme import __main__ as cli
from apps.contheme.app import ThemeBuilder
from apps.contheme import model

README = (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")


def _words(key):
    """The names a key goes by in the README: CTRL_Z -> Ctrl+Z, F5 -> F5,
    ALT_3 -> Alt+3 (the README may write the tabs as a range)."""
    if key.startswith("CTRL_"):
        return "Ctrl+" + key[5:]
    if key.startswith("ALT_"):
        return "Alt+" + key[4:]
    return key


def test_every_key_is_in_the_readme():
    app = ThemeBuilder(model.Draft.from_theme("dracula"), cols=120, rows=36)
    try:
        keys = list(app._key_table())
    finally:
        app.close()
    assert keys
    missing = []
    for key in keys:
        if key.startswith("ALT_"):
            continue
        if _words(key) not in README:
            missing.append(key)
    assert not missing
    assert "Alt+1 to Alt+5" in README
    assert sum(1 for k in keys if k.startswith("ALT_")) == 5
    assert "Ctrl+Q" in README


def test_every_option_is_in_the_readme():
    options = [o for a in cli._parser()._actions for o in a.option_strings if o.startswith("--") and o != "--help"]
    assert "--check" in options and "--list" in options
    for opt in options:
        assert "`%s" % opt in README, opt
    assert "THEME_OR_FILE" in README


def test_every_finding_kind_is_in_the_readme():
    for text in ("the key is not valid", "the name is empty", "has a contrast of",
                 "do not differ", "is not in the catalogue"):
        assert text in README
    assert str(model.TEXT_CONTRAST) in README
    assert re.search(r"\b%s\b" % model.SURFACE_CONTRAST, README)
