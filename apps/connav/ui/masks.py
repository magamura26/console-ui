"""Masks that the user types ("*.py,*.c|test*"): which of them are taken.

A mask is matched by the engine, and what that takes is the length of the mask
times that of all names. The engine takes 4096 characters. ``LONGEST``, the bound
for every mask of ConNAV, is smaller: those of the colours and of the programs
are matched on the loop thread, one name at a time. The names of a whole panel
are matched by ``matching``, on a worker when that is much."""
from console_ui.dialogs import progress_dialog

from .. import text

__all__ = ["AT_ONCE", "LONGEST", "PIECE", "few", "matching", "wrong"]

#: Characters a mask may have.
LONGEST = 1000
#: Characters of the mask times names that are matched at once: some hundredths
#: of a second. And how many names a worker does between two looks whether the
#: user has enough.
AT_ONCE, PIECE = 20000, 50


def wrong(core, mask):
    """Why ``mask`` is none, as a sentence, or None. One that is too long never
    reaches the engine."""
    if len(mask) > LONGEST:
        return text.t("mask.long", most=LONGEST)
    try:
        core.mask_match(mask, "x")
    except (core.EngineError, UnicodeError, ValueError):
        return text.error("invalid-mask")
    return None


def few(names, mask):
    """Can ``names`` be matched at once, on the loop thread?"""
    return len(names) * len(mask) <= AT_ONCE


def matching(app, names, mask, then):
    """``then(found)`` with those of ``names`` that ``mask`` matches: at once
    when they are few, else after a worker did it, with a box that ends it;
    ``then`` is not called when the user ends it so."""
    match = app.core.mask_match
    if few(names, mask):
        then([name for name in names if match(mask, name)])
        return
    over = []

    def work():
        found = []
        for at in range(0, len(names), PIECE):
            if over or app.board.closing:
                return []
            found += [name for name in names[at:at + PIECE] if match(mask, name)]
        return found

    def leave(_app=None):
        over.append(True)
        box.close()

    def done(found):
        if not over:
            leave()
            then(found)

    def failed(e):
        if not over:
            leave()
            app.say_error(getattr(e, "code", "internal"))

    box = progress_dialog(app, text.t("mask.works"), on_cancel=leave)
    app.work(work, done=done, failed=failed)
