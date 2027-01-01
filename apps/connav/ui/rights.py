"""What the account that is logged in on a server may do with an entry, in words.

The engine says it (``Listing.rights``, ``Engine.people``;
``rust/connav-core/src/people.rs``): ``(who, bits)``, a reading of the mode bits
and of nothing else, or None when it is not known. An access list or a file
system mounted read-only is not in it, and the words say so.
"""
from .. import text

__all__ = ["said", "short"]


def said(rights, folder):
    """The line for a box. ``folder``: the entry is one."""
    who, bits = rights
    if who == "root":
        return text.t("may.root")
    can = [text.t("may." + name) for bit, name in (
        (4, "read"), (2, "write"), (1, "enter" if folder else "run")) if bits & bit]
    return text.t("may.by", what=", ".join(can) or text.t("may.nothing"),
                  who=text.t("may." + who))


def short(rights):
    """The words for the status row."""
    who, bits = rights
    letters = "".join(c if bits & bit else "-" for c, bit in (("r", 4), ("w", 2), ("x", 1)))
    return text.t("may.short", what="root" if who == "root" else letters)
