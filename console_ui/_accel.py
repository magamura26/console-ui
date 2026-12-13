"""
_accel.py - picks the backend for console_ui's hot paths.

``console_ui_core`` is the optional compiled accelerator (Rust, PyO3; source
in ``rust/``, distribution ``console-ui-core``). console_ui never needs it:
every kernel it provides has a pure-Python implementation in console_ui, and
that implementation is the reference the Rust code is tested against.

The environment variable ``CONUI_CORE`` chooses, read once at import:

    unset / "auto"   use the accelerator when it is installed and its
                     CORE_ABI matches; otherwise pure Python, silently
    "py"             pure Python, even when the accelerator is installed
    "rust"           the accelerator; ImportError when it is missing or its
                     CORE_ABI does not match

``core`` is the loaded module or ``None``. ``core_backend()`` (also
``console_ui.core_backend``) says which backend is active, for bug reports
and the benchmark JSON. Nothing else in this module is public API.
"""
import os
import sys

#: Kernel interface version this console_ui expects; keep in step with
#: ``CORE_ABI`` in ``rust/conui-core/src/lib.rs``.
CORE_ABI = 5

MODES = ("auto", "py", "rust")


def _mode(env=None):
    env = os.environ if env is None else env
    m = (env.get("CONUI_CORE") or "auto").strip().lower()
    if m not in MODES:
        raise ValueError("CONUI_CORE must be one of %s, not %r"
                         % (", ".join(MODES), m))
    return m


def load(env=None):
    """Return ``(module or None, mode)`` for the environment *env*."""
    mode = _mode(env)
    if mode == "py":
        return None, mode
    gil = getattr(sys, "_is_gil_enabled", None)
    if gil is not None and not gil():
        # The kernels read list items without a lock of their own: they
        # need the GIL. A free-threaded interpreter uses pure Python.
        if mode == "rust":
            raise ImportError("CONUI_CORE=rust: console_ui_core needs the GIL, "
                              "and this is a free-threaded interpreter")
        return None, mode
    try:
        import console_ui_core as mod
    except ImportError:
        if mode == "rust":
            raise ImportError("CONUI_CORE=rust but the console_ui_core extension "
                              "is not installed (build and install it with "
                              "tools/build-core.ps1 or tools/build-core.sh)")
        return None, mode
    abi = getattr(mod, "CORE_ABI", None)
    if abi != CORE_ABI:
        if mode == "rust":
            raise ImportError("console_ui_core has CORE_ABI %r, console_ui needs %d; "
                              "rebuild the extension" % (abi, CORE_ABI))
        return None, mode
    return mod, mode


core, mode = load()


def core_backend():
    """``"rust"`` when the compiled accelerator is active, else ``"py"``."""
    return "rust" if core is not None else "py"
