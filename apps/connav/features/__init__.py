"""What ConNAV does with files and folders, one module for each part.

Every module here is found by its name in this package and loaded at the
start, in the order of the names. It has one function that ConNAV calls,
once, before the first folder is opened::

    def register(app):
        app.add_command("pane.up", lambda app, pane: pane.up(),
                        keys=("CTRL_PGUP",), menu="commands/10")

``register`` adds commands (``ConnavApp.add_command``) and hooks
(``app.entered_hooks``, ``app.save_hooks``, ``app.location_providers``,
``app.openers``, ``app.status_sources``). No list of the modules has to be
changed for a new one."""
import importlib
import pkgutil

__all__ = ["load", "names"]


def names():
    """The names of the feature modules, sorted."""
    return sorted(info.name for info in pkgutil.iter_modules(__path__)
                  if not info.name.startswith("_"))


def load(app):
    """Import every feature module and let it register with ``app``."""
    for name in names():
        register = getattr(importlib.import_module("." + name, __name__), "register", None)
        if register is not None:
            register(app)
