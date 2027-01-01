"""The one place ConNAV imports ConVU, its viewer and editor.

From the checkout ConNAV runs as ``apps.connav`` and takes ConVU from the
checkout too (``apps.convu``); installed, it runs as ``connav`` and takes
the installed ``convu``. Everything else in ConNAV says
``from ._convu import embed`` (``from .._convu import embed`` one level
down) and never names ConVU itself."""

if __name__.split(".")[0] == "apps":
    from apps.convu import embed
else:
    from convu import embed

__all__ = ["embed"]
