"""
What every page of the demo has to pass, as plain functions.

``tests/test_demo_registry.py`` runs them over the real registry (so a page
added later is covered without touching a test) and ``tests/test_demo_home.py``
over Home and over throwaway pages. Each function returns a list of
problems, empty when the page is fine, so a caller can report them all.
"""
import importlib
import inspect
import json
import os
import re

import demo
from console_ui import i18n
from console_ui.testing import Harness
from demo import registry
from demo.kit.page import DemoPage

#: Terminal sizes every page must compose at (page area: two rows less).
SIZES = ((140, 40), (100, 30), (80, 24), (40, 12), (1, 1))
#: The size the demo is designed at: no page may show the size card here.
DESIGN = (100, 30)
#: Ticks a page must take without raising.
TICKS = 20
#: Ids a page may not use: Home's, and the string directories of the shell.
RESERVED_IDS = ("home", "shell", "nav")
#: Methods of ``DemoPage`` a page leaves alone (it implements ``content``,
#: ``enter``, ``leave`` and ``tick`` instead).
SEALED = ("build", "on_enter", "on_leave")
#: The members of ``DemoPage`` a page may define: the documented override
#: points (``tick`` and ``escape`` are looked up by the shell, the base class
#: has neither) and ``validate``, which the library documents for a page's
#: own wizard flow and never calls itself.
OVERRIDES = ("content", "enter", "leave", "tick", "escape", "help", "title", "min_size",
             "tick_interval", "anim_interval", "validate")
#: What ``DemoPage`` and ``PageInfo.make`` keep on a page object themselves.
BOOKKEEPING = ("info", "guarded", "min_size", "_entered", "_state")


def build(reg, page_id, cols, rows):
    """The demo, static, at ``cols`` x ``rows`` with ``page_id`` open."""
    return demo.build(cols, rows, static=True, page=page_id, registry=reg)


def frame(app):
    """One composed frame of ``app`` at its own size."""
    return Harness(app, size=(app.cols, app.rows)).frame()


# --------------------------------------------------------------------------- #
# nothing leaves its container
# --------------------------------------------------------------------------- #
def inside(inner, outer):
    ix, iy, iw, ih = inner
    ox, oy, ow, oh = outer
    return ox <= ix and oy <= iy and ix + iw <= ox + ow and iy + ih <= oy + oh


def _rect(w):
    return w.x, w.y, w.w, w.h


def _kids(w):
    """The children ``w`` shows now, through the class as the app does."""
    hook = getattr(type(w), "children", None)
    return tuple(hook(w) or ()) if callable(hook) else ()


def room(container):
    """The rect the children of ``container`` must stay in, in the
    coordinates the children use:

    * a layout (``Flex``, ``Grid``): its ``inner_rect()``;
    * ``Tabs``: its ``content_rect()``;
    * ``ScrollView``: content coordinates, the viewport's width and the
      content's height;
    * any other container (``SplitPane``, ``Collapsible``, one of the
      demo's own): its own rect.
    """
    if hasattr(container, "inner_rect"):
        return tuple(container.inner_rect())
    if hasattr(container, "content_rect"):
        return tuple(container.content_rect())
    if hasattr(container, "viewport") and hasattr(container, "content_height"):
        return 0, 0, container.viewport()[0], container.content_height()
    return _rect(container)


def walk(w, problems, path=""):
    """Append ``(path, child class, child rect, room)`` for every shown
    child, at any depth, that leaves the room of its container."""
    kids = [c for c in _kids(w) if not getattr(c, "hidden", False)]
    if not kids:
        return problems
    here = "%s/%s" % (path, type(w).__name__)
    box = room(w)
    for c in kids:
        if c.w > 0 and c.h > 0 and not inside(_rect(c), box):
            problems.append((here, type(c).__name__, _rect(c), box))
        walk(c, problems, here)
    return problems


def bounds_problems(app):
    """Top-level widgets outside the page area, and children outside their
    container, in the frame ``app`` has composed last."""
    problems = []
    page = app.page_rect()
    for w in app.widgets:
        if getattr(w, "hidden", False):
            continue
        if w.w > 0 and w.h > 0 and not inside(_rect(w), page):
            problems.append(("page", type(w).__name__, _rect(w), page))
        walk(w, problems)
    return problems


# --------------------------------------------------------------------------- #
# strings
# --------------------------------------------------------------------------- #
def string_table(page_id):
    """``demo/i18n/<page id>/en.json`` as a dict, or None without the file."""
    path = os.path.join(str(registry.I18N_DIR), page_id, "en.json")
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def source_of(info):
    """Source text of the module the page came from ('' for a page that
    was not found by the scan)."""
    if not info.module:
        return ""
    return inspect.getsource(importlib.import_module(info.module))


def string_refs(info, source=None):
    """The string keys a page uses: the ``"@key"`` values of its
    ``PageInfo`` (title, blurb), an ``"@key"`` help text, and every
    ``demo.<id>.`` name written in its module."""
    refs = []
    values = [info.title, info.blurb, getattr(info.make(), "help", None)]
    for value in values:
        if isinstance(value, str) and value.startswith("@") and not value.startswith("@@"):
            refs.append(value[1:])
    text = source_of(info) if source is None else source
    refs += re.findall(r"demo\.%s\.[A-Za-z0-9_.]*" % re.escape(info.id), text)
    return sorted(set(refs))


def string_problems(info, table=None, source=None):
    """Keys the page uses that its own ``en.json`` lacks, and keys of that
    file outside the ``demo.<id>.`` namespace."""
    if table is None:
        table = string_table(info.id)
    refs = string_refs(info, source)
    if table is None:
        return ["no demo/i18n/%s/en.json for %s" % (info.id, ref) for ref in refs]
    problems = []
    prefix = "demo.%s." % info.id
    for ref in refs:
        if ref in table:
            if not i18n.has(ref, "en"):
                problems.append("%s is in the file but not loaded" % ref)
        elif ref.endswith("."):
            # a prefix completed in code ("demo.x.opt." + name), or a key
            # that ends a sentence in a docstring
            if ref[:-1] not in table and not any(k.startswith(ref) for k in table):
                problems.append("no key starts with %s" % ref)
        else:
            problems.append("%s is not in demo/i18n/%s/en.json" % (ref, info.id))
    for key in table:
        if key != "_meta" and not key.startswith(prefix):
            problems.append("%s is outside %s*" % (key, prefix))
    return problems


# --------------------------------------------------------------------------- #
# the page object
# --------------------------------------------------------------------------- #
def contract_problems(info):
    """What a ``PageInfo`` and the page it makes must be."""
    problems = []
    if info.id in RESERVED_IDS:
        problems.append("id %r is reserved" % info.id)
    if info.section not in registry.SECTIONS:
        problems.append("section %r" % (info.section,))
    for name in ("title", "blurb"):
        text = i18n.resolve(getattr(info, name))
        if not isinstance(text, str) or not text.strip():
            problems.append("no %s" % name)
    page = info.make()
    if not isinstance(page, DemoPage):
        problems.append("factory returned %r, not a DemoPage" % type(page).__name__)
        return problems
    for name in SEALED:
        if getattr(type(page), name) is not getattr(DemoPage, name):
            problems.append("overrides DemoPage.%s" % name)
    problems += shadow_problems(type(page))
    problems += instance_shadow_problems(page, info)
    cols, rows = info.min_size
    if cols > DESIGN[0] or rows > DESIGN[1] - 2:
        problems.append("min_size %dx%d does not fit the page area of a %dx%d terminal"
                        % (cols, rows, DESIGN[0], DESIGN[1]))
    return problems


def base_members():
    """Names of ``DemoPage`` (its own and those of ``Page``) that a page
    must not reuse: everything but the dunders and ``OVERRIDES``."""
    return {name for name in dir(DemoPage)
            if not (name.startswith("__") and name.endswith("__"))} - set(OVERRIDES)


def shadow_problems(factory):
    """Class attributes and methods of a page class (and of its bases below
    ``DemoPage``) named like a ``DemoPage`` member that is not an override
    point: ``state``, ``info``, ``fits``, ``guarded``, ``_entered`` ... A
    page that defines one changes what the shell reads without a word."""
    cls = factory if isinstance(factory, type) else type(factory)
    members = base_members()
    problems = []
    for klass in cls.__mro__:
        if klass is DemoPage:
            break
        for name in sorted(set(vars(klass)) & members):
            if name not in SEALED:              # contract_problems names those
                problems.append("%s defines DemoPage.%s" % (klass.__name__, name))
    return problems


def instance_shadow_problems(page, info=None):
    """The same for a page object after ``content()`` ran: attributes it
    gave itself under a ``DemoPage`` name, and bookkeeping it overwrote."""
    members = base_members()
    problems = ["%s sets self.%s" % (type(page).__name__, name)
                for name in sorted(set(vars(page)) & members) if name not in BOOKKEEPING]
    held = vars(page)
    if info is not None and held.get("info", info) is not info:
        problems.append("%s overwrote self.info" % type(page).__name__)
    if not isinstance(held.get("guarded", False), bool):
        problems.append("%s overwrote self.guarded" % type(page).__name__)
    if not isinstance(held.get("_entered", False), bool):
        problems.append("%s overwrote self._entered" % type(page).__name__)
    if not isinstance(held.get("_state", {}), dict):
        problems.append("%s overwrote self._state" % type(page).__name__)
    return problems


def mounted_shadow_problems(reg, page_id, size=DESIGN):
    """``instance_shadow_problems`` of the page mounted at ``size`` (after
    ``content``, ``enter`` and one frame)."""
    app = build(reg, page_id, *size)
    frame(app)
    page = app.pm.current
    return instance_shadow_problems(page, reg.find(page_id))


def has_help(info):
    """Does the page have F1 help: text, lines or a callable?"""
    text = getattr(info.make(), "help", None)
    if callable(text):
        return True
    if isinstance(text, str):
        return bool(str(i18n.resolve(text)).strip())
    return bool(text)


#: What a key looks like in a help text.
KEY_NAMES = re.compile(r"\b(Enter|Tab|Esc|Space|Ctrl\+\w|Alt\+\S|Shift|F\d+|PgUp|PgDn|Home|End|Del"
                       r"|Backspace)\b|[↑↓←→]")
#: The least a page's help holds: lines, and different keys named.
HELP_LINES, HELP_KEYS = 8, 3


def help_text(page, app=None):
    """The F1 help of a page object as one string ('' without help)."""
    text = getattr(page, "help", None)
    if callable(text):
        text = text(None, app)         # the library calls it with (widget, app)
    if isinstance(text, (list, tuple)):
        return "\n".join(str(i18n.resolve(line)) for line in text)
    return str(i18n.resolve(text)) if text else ""


def help_problems(info, app=None):
    """What the F1 help of a page lacks: it is its own text (not the
    blurb), long enough to say something, and it names the keys."""
    text = help_text(info.make(), app)
    problems = []
    if len(text.split("\n")) < HELP_LINES:
        problems.append("help has fewer than %d lines" % HELP_LINES)
    keys = {m.group(0) for m in KEY_NAMES.finditer(text)}
    if len(keys) < HELP_KEYS:
        problems.append("help names %d keys (%s)" % (len(keys), ", ".join(sorted(keys))))
    if text.strip() == str(i18n.resolve(info.blurb)).strip():
        problems.append("help is the blurb")
    return problems


def compose_problems(reg, page_id, sizes=SIZES):
    """Build the page at each size, compose one frame and check the bounds.
    An exception is not caught: the traceback is the report."""
    problems = []
    for cols, rows in sizes:
        app = build(reg, page_id, cols, rows)
        got = frame(app)
        if (got.cols, got.rows) != (cols, rows):
            problems.append(("frame", (got.cols, got.rows), (cols, rows)))
        problems += [((cols, rows),) + p for p in bounds_problems(app)]
    return problems


def tick(reg, page_id, ticks=TICKS, size=DESIGN):
    """Compose, tick ``ticks`` times, compose again. Returns the app."""
    app = build(reg, page_id, *size)
    frame(app)
    for _ in range(ticks):
        app.on_tick()
    frame(app)
    return app
