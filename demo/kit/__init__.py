"""
Shared pieces the demo pages are built from.

    from demo.kit import DemoPage, AppView, Shader, BigText, color, sim, assets, widgets
    from demo.kit import fx, hooks, vt

``page``     DemoPage: the base class of every page
``sim``      Sim: seeded, clock-driven made-up data (``sim.for_app(app)``)
``color``    mix, gradient, role -> hex
``appview``  AppView: a live App inside a widget, 1:1 or as a thumbnail
``shader``   Shader: a per-frame picture in half-block pixels; Plasma
``bigtext``  BigText: a block-letter banner with a gradient
``widgets``  Backdrop, Line, Para, Framed, focus, the wheel-routing roots
``assets``   the sample pictures, decoded once per process
``hooks``    Link: one link in a hook chain of the app, taken and given back
``fx``       FxHost, Effect, Frame, Tones: effects that repaint the finished frame
``vt``       Vt, VtView, split: a model terminal fed what ``Screen.render`` sends
"""
from . import assets, color, fx, hooks, sim, vt, widgets
from .appview import AppView, ViewTransport
from .bigtext import BigText, measure
from .color import gradient, hex_of, luma, mix, readable, rgb, standout, to_hex, to_rgb
from .page import DemoPage, SizeCard
from .shader import EFFECTS, Effect, PixelEffect, Plasma, Shader, Starfield, make_effect
from .sim import Sim, clock_hms, for_app
from .widgets import (Backdrop, Framed, Line, Para, WheelFlex, WheelGrid, focus, keep_indent,
                      wheel_to)

__all__ = [
    "color", "sim", "assets", "widgets", "fx", "hooks", "vt",
    "DemoPage", "SizeCard",
    "Sim", "for_app", "clock_hms",
    "mix", "gradient", "to_rgb", "to_hex", "rgb", "hex_of", "luma", "standout", "readable",
    "AppView", "ViewTransport",
    "Shader", "Effect", "Plasma", "Starfield", "PixelEffect", "EFFECTS", "make_effect",
    "BigText", "measure",
    "Backdrop", "Line", "Para", "Framed", "keep_indent", "focus", "wheel_to",
    "WheelGrid", "WheelFlex",
]
