"""Tests for App.run()'s tick loop (on_tick / tick_interval).

Verifies the reference-pattern loop added to console_ui.app.App.run():
pump_input(first_timeout=self.tick_interval) -> self.on_tick() ->
dispatch/repaint (an earlier loop read one key per iteration; the
batched pump keeps the same shape).
"""
from __future__ import annotations

import os
import sys
import types

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001 — Windows: stub both (tty imports termios too)
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

import console_ui.keyboard as keyboard
from console_ui.app import App


class _NoOpRawMode:
    """Stand-in for keyboard.RawMode that does nothing (no real tty)."""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _TickCountingApp(App):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.tick_count = 0

    def on_tick(self):
        self.tick_count += 1
        if self.tick_count >= 3:
            self._running = False


def test_run_invokes_on_tick_each_loop_iteration(monkeypatch):
    monkeypatch.setattr(keyboard, "RawMode", _NoOpRawMode)
    monkeypatch.setattr(keyboard, "pump_input", lambda *a, **kw: [])   # idle ticks
    monkeypatch.setattr(sys.stdout, "write", lambda *a, **kw: None)

    app = _TickCountingApp()

    app.run()

    assert app.tick_count == 3


def test_default_on_tick_is_a_noop_and_tick_interval_is_set():
    app = App()
    assert app.tick_interval == 0.2
    # Should not raise; default on_tick() is a no-op.
    assert app.on_tick() is None
