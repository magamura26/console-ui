"""Keep the suite away from the developer's own theme folder: the themes are
read from ``console_ui.themes.user_dir()``, which is ``$CONUI_THEMES_DIR`` or
the folder ``themes`` beside the config file. The session gets an empty
temporary folder instead, set before any test module imports ``console_ui``.
A test that sets the variable itself, or builds ``ThemeMap(user=...)``, is
unaffected."""
import atexit
import os
import shutil
import tempfile

_THEMES_DIR = tempfile.mkdtemp(prefix="conui-test-themes-")
os.environ["CONUI_THEMES_DIR"] = _THEMES_DIR
atexit.register(shutil.rmtree, _THEMES_DIR, True)
