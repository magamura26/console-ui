import subprocess
import sys
from pathlib import Path

from console_ui.testing import Harness
from apps.convu.app import ViewerApp


def test_headless():
    bar = Harness(ViewerApp()).frame().row(0)
    assert bar.strip().startswith("≡") and bar.count("≡") == 1


def test_launch_from_app_directory():
    result = subprocess.run(
        [sys.executable, "-S", ".", "--help"],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "usage: convu" in result.stdout


def test_edit_args(monkeypatch, tmp_path):
    import pytest
    from apps.convu.__main__ import main

    with pytest.raises(SystemExit) as exc:
        main(["--edit", "--diff", "a", "b"])
    assert exc.value.code == 2
    opened = []
    monkeypatch.setattr(ViewerApp, "run", lambda app: opened.append(app.ws.active))
    assert main(["-e"]) == 0 and opened[-1].untitled
    path = tmp_path / "-new file.py"
    assert main(["--edit", "--", str(path)]) == 0
    assert opened[-1].name == path.name and not path.exists()
