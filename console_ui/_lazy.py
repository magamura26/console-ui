"""
_lazy.py - names a module resolves on first use (PEP 562).

``import console_ui`` used to import every stdlib module and every feature
module the package might need (``inspect``, ``shutil``, ``subprocess``,
``decimal``, ``logging`` ...), most of them for code a run never reaches. Those
imports now sit at the point of use. The old module attributes stay: a module
that dropped ``import inspect`` still answers ``module.inspect``, because
``install`` gives it a module-level ``__getattr__`` that imports the target on
the first access, caches it in the module and returns it. ``dir(module)`` lists
the lazy names too, so introspection and ``from module import *`` see what they
saw before.

The names this module installs are an implementation detail; nothing here is
public API.
"""


def install(module_globals, table):
    """Install ``__getattr__`` and ``__dir__`` into the module whose ``globals()``
    is *module_globals*.

    *table* maps an attribute name to ``(module name, member)``: ``member`` is
    ``None`` when the attribute is the module itself, else an attribute of it.
    An entry may also be a zero-argument callable that returns the value.
    Module names are absolute (``"shutil"``, ``"console_ui.intro"``). A module
    name that is already in ``sys.modules`` costs one dict lookup.

    A module that defines its own ``__getattr__`` passes it as *chain*
    through ``module_globals["__getattr__"]`` before calling ``install``: it is
    asked first."""
    modname = module_globals["__name__"]
    previous = module_globals.get("__getattr__")

    def __getattr__(attr):
        if previous is not None:
            try:
                return previous(attr)
            except AttributeError:
                pass
        try:
            entry = table[attr]
        except KeyError:
            raise AttributeError("module %r has no attribute %r"
                                 % (modname, attr)) from None
        if callable(entry):
            value = entry()
        else:
            target, member = entry
            module = __import__(target, fromlist=("_",))
            value = module if member is None else getattr(module, member)
        module_globals[attr] = value
        return value

    def __dir__():
        return sorted(set(module_globals) | set(table))

    module_globals["__getattr__"] = __getattr__
    module_globals["__dir__"] = __dir__
