"""
registry.py: the demo's page list, found by scanning, never written by hand.

A page module lives in one of the section packages (``demo/features``,
``demo/usecases``, ``demo/lab``) and defines a module-level ``PAGE``:

    from demo.kit.page import DemoPage
    from demo.registry import PageInfo

    class LayoutPage(DemoPage):
        min_size = (60, 16)
        def content(self, app):
            ...

    PAGE = PageInfo("layout", order=10, title="@demo.layout.title",
                    blurb="@demo.layout.blurb", factory=LayoutPage,
                    tags=("flex", "grid"))

``discover()`` imports every module of the three packages, collects the
``PAGE`` objects into a ``Registry`` and registers every directory under
``demo/i18n/`` with ``console_ui.i18n.add_dir``. A module without ``PAGE``
(a helper) and a module whose name starts with ``_`` are skipped.
"""
import importlib
import pkgutil
import re
import weakref
from pathlib import Path

from console_ui import i18n

#: Section ids, in menu order. Each is a package beside this file.
SECTIONS = ("features", "usecases", "lab")

#: One directory per page (and ``shell`` for the frame around them), each
#: holding ``<code>.json`` string tables.
I18N_DIR = Path(__file__).resolve().parent / "i18n"

# A key from demo/i18n/shell/en.json: present means the demo's tables are
# loaded, absent means i18n.reset() dropped them and they must go in again.
_SENTINEL = "demo.shell.title"

_ID = re.compile(r"[a-z][a-z0-9_]*\Z")


class PageInfo:
    """What the shell knows about a page without building it.

    ``id``        unique, lower case; also the page's i18n directory name
    ``section``   one of ``SECTIONS``; None (the default) takes the package
                  the module was found in
    ``order``     position inside the section, low first; ties sort by id
    ``title``     menu text, an ``"@key"`` string (see ``i18n.resolve``)
    ``blurb``     one line for the Home page, an ``"@key"`` string
    ``factory``   callable without arguments that returns a ``DemoPage``
    ``min_size``  (cols, rows) of page area the page needs; None (the
                  default) reads ``factory.min_size``, so a page class states
                  it once
    ``tags``      extra search words
    ``module``    dotted name of the module ``PAGE`` came from (set by the scan)
    """

    def __init__(self, id, section=None, order=100, title="", blurb="",  # noqa: A002
                 factory=None, min_size=None, tags=()):
        if not isinstance(id, str) or not _ID.match(id):
            raise ValueError("PageInfo id must match [a-z][a-z0-9_]*, not %r" % (id,))
        if section is not None and section not in SECTIONS:
            raise ValueError("PageInfo %s: unknown section %r" % (id, section))
        if not callable(factory):
            raise TypeError("PageInfo %s: factory must be callable" % id)
        self.id = id
        self.section = section
        self.order = order
        self.title = title
        self.blurb = blurb
        self.factory = factory
        self._min_size = None if min_size is None else (int(min_size[0]), int(min_size[1]))
        self.tags = tuple(tags)
        self.module = None

    @property
    def min_size(self):
        if self._min_size is not None:
            return self._min_size
        cols, rows = getattr(self.factory, "min_size", None) or (0, 0)
        return int(cols), int(rows)

    def make(self):
        """A new page object. It gets ``info`` (this object) and, when
        ``min_size`` was given here, that size."""
        page = self.factory()
        page.info = self
        if self._min_size is not None:
            page.min_size = self._min_size
        return page

    def __repr__(self):
        return "<PageInfo %s/%s>" % (self.section, self.id)


class Registry:
    """The pages, sorted by section (``SECTIONS`` order), ``order``, id."""

    def __init__(self, infos=()):
        infos = list(infos)
        seen = {}
        for info in infos:
            if info.section not in SECTIONS:
                raise ValueError("page %s has no section" % info.id)
            if info.id in seen:
                raise ValueError("page id %r is used by %s and %s"
                                 % (info.id, seen[info.id].module, info.module))
            seen[info.id] = info
        infos.sort(key=lambda p: (SECTIONS.index(p.section), p.order, p.id))
        self._pages = infos
        self._by_id = seen

    def pages(self):
        """Every ``PageInfo``, in menu order."""
        return list(self._pages)

    def by_section(self, section=None):
        """The pages of one section, or ``{section: [PageInfo]}`` for all
        three (empty sections included) when ``section`` is None."""
        if section is None:
            return {s: [p for p in self._pages if p.section == s] for s in SECTIONS}
        if section not in SECTIONS:
            raise ValueError("unknown section %r" % (section,))
        return [p for p in self._pages if p.section == section]

    def find(self, page_id):
        """The ``PageInfo`` with this id, or None."""
        return self._by_id.get(page_id)

    def ids(self):
        return [p.id for p in self._pages]

    def __len__(self):
        return len(self._pages)

    def __iter__(self):
        return iter(self._pages)

    def __contains__(self, page_id):
        return page_id in self._by_id


# --------------------------------------------------------------------------- #
# strings
# --------------------------------------------------------------------------- #
_registered = None
# A weak reference to a do-nothing ``i18n.on_change`` listener. ``i18n``
# holds a plain function strongly and ``i18n.reset()`` drops every listener,
# so a dead reference says "reset() ran" without asking the tables (asking
# loads them, and ``add_dir`` after a load reads every directory again: 31
# directories would cost 31 loads).
_alive = None


def string_dirs():
    """Every directory under ``demo/i18n/``, sorted by name."""
    if not I18N_DIR.is_dir():
        return []
    return sorted(d for d in I18N_DIR.iterdir() if d.is_dir())


def _watch_reset():
    """Leave a listener with ``i18n`` whose death tells of a ``reset()``."""
    global _alive

    def listener(code):
        pass

    i18n.on_change(listener)
    _alive = weakref.ref(listener)


def register_strings(force=False):
    """``i18n.add_dir`` for every directory under ``demo/i18n/``.

    Cheap when nothing changed: the directories are added again only when
    the list differs from the last call or the tables are gone (a test
    called ``i18n.reset()``). After a ``reset()`` the directories go in
    before anything loads the tables, so they are read once, not once per
    directory."""
    global _registered
    dirs = string_dirs()
    known = _alive is not None and _alive() is not None
    if not force and known and _registered == dirs and i18n.has(_SENTINEL, i18n.DEFAULT):
        return
    for d in dirs:
        i18n.add_dir(d)
    _registered = dirs
    if not known:
        _watch_reset()


# --------------------------------------------------------------------------- #
# pages
# --------------------------------------------------------------------------- #
def scan(sections=SECTIONS, package=None):
    """Import every page module and return its ``PAGE`` objects, unsorted.

    ``package`` is the dotted name of the package holding the section
    packages (this one by default). An import error is not caught: a page
    that cannot be imported is a bug to see, not to hide."""
    package = package or __name__.rpartition(".")[0]
    found = []
    for section in sections:
        pkg = importlib.import_module("%s.%s" % (package, section))
        for mod in sorted(pkgutil.iter_modules(pkg.__path__), key=lambda m: m.name):
            if mod.name.startswith("_"):
                continue
            name = "%s.%s" % (pkg.__name__, mod.name)
            module = importlib.import_module(name)
            info = getattr(module, "PAGE", None)
            if info is None:
                continue
            if not isinstance(info, PageInfo):
                raise TypeError("%s.PAGE must be a PageInfo, not %r" % (name, type(info)))
            if info.section is None:
                info.section = section
            elif info.section != section:
                raise ValueError("%s.PAGE says section %r but lives in %r"
                                 % (name, info.section, section))
            info.module = name
            found.append(info)
    return found


_default = None


def discover(refresh=False):
    """The demo's ``Registry``: scan once, then return the same object.
    Registers the string tables on every call (see ``register_strings``).
    ``refresh=True`` scans again."""
    global _default
    register_strings()
    if _default is None or refresh:
        _default = Registry(scan())
    return _default


def pages():
    """``discover().pages()``."""
    return discover().pages()


def by_section(section=None):
    """``discover().by_section(section)``."""
    return discover().by_section(section)


def find(page_id):
    """``discover().find(page_id)``."""
    return discover().find(page_id)
