"""Keep the suite away from the configuration file of whoever runs it: ConVU
reads the picture mode there, and the tests change it. The variable is set
before any test module imports console_ui."""

import atexit
import os
import shutil
import tempfile

import pytest

_FOLDER = tempfile.mkdtemp(prefix="convu-test-")
os.environ["CONUI_CONFIG"] = os.path.join(_FOLDER, "config.json")
atexit.register(shutil.rmtree, _FOLDER, True)


@pytest.fixture(autouse=True)
def no_settings():
    """Every test starts without a configuration file."""
    yield
    if os.path.exists(os.environ["CONUI_CONFIG"]):
        os.unlink(os.environ["CONUI_CONFIG"])
