"""Multi-rename: the preview and the job.

    names, blind = place(engine, folder)            # waits: on a worker thread
    rows = plan(marked, "folder", names, {"name": "[N]-[C]", "width": 3}, blind)
    if clean(rows):
        id = start(jobs, folder, rows)

``rust/connav-core/src/rename.rs`` has the pattern language, which is that
of conmux with a few differences it names. The rules are a dict with any of

    name, ext           masks: [N] [N2-5] [E] [C] [P] [[] []]
    search, replace     over the whole new name; with regex: patterns
    regex, ignore_case  bool
    case, ext_case      one of CASES
    start, step, width  of the counter

The job (``rust/connav-core/src/ops/renaming.rs``) checks everything again
before it changes anything, and renames chains and exchanges in the right
order.
"""
import collections

from . import engine as _engine
from .find import position

__all__ = ["CASES", "STATUSES", "Planned", "plan", "stopper", "place", "clean", "start", "position"]

CASES = ("keep", "lower", "upper", "title", "first")
STATUSES = ("ok", "same", "dup", "exists", "invalid")


class Planned(collections.namedtuple("Planned", "old new status why")):
    """One row of the preview. ``status`` is one of ``STATUSES``: "ok"; "same",
    the name stays; "dup", another new name is the same; "exists", an entry
    that is not in the list has the name; "invalid", and then ``why`` is the
    code "invalid-name", "name-too-long" or "not-text" (a pattern of bytes
    took a character apart; ``new`` is the old name then)."""
    __slots__ = ()


def plan(names, folder, existing, rules, case_blind=None, *, budget=None, stop=None):
    """The new name for each of ``names``, as ``Planned``. ``folder`` is the
    name of their folder, ``existing`` the names in it. Asks no file system.
    Raises ``EngineError``: ``invalid-pattern``, ``pattern-too-large``,
    ``invalid-replacement`` (``position(error)`` says where),
    ``invalid-argument``. Another thread can work meanwhile, but for the
    moments in which the names are taken and the rows are made.

    ``budget``: the seconds a plan with a pattern (``search``) may take, 10 when
    it is None; after them it is ``pattern-too-large``, with the detail "the
    pattern takes too long for these names". ``stop``: what ``stopper()`` made;
    the plan ends with ``cancelled`` when another thread calls its
    ``cancel()``."""
    rows = _engine.load().rename_plan(list(names), folder, list(existing), rules, case_blind=case_blind,
                                      budget=budget, stop=stop)
    return [Planned(*row) for row in rows]


def stopper():
    """Something to end a ``plan`` with from another thread: ``cancel()``."""
    return _engine.load().Stop()


def place(engine, location, timeout=None, away=()):
    """``(names, case_blind)`` of a folder: what ``plan`` wants to know.
    ``away``: the links on the way that may be passed, as pairs (``Jobs.submit``).
    Waits for the file system: not for the loop thread."""
    return _engine.load().rename_place(engine, location, timeout, away=away)


def clean(rows):
    """Can the job do this? Some name changes, and nothing is in the way."""
    return (any(row.status == "ok" for row in rows)
            and all(row.status in ("ok", "same") for row in rows))


def start(jobs, folder, rows, **options):
    """Rename the entries of the folder at the location ``folder`` as
    ``rows`` say; the id of the job. Rows that keep their name are not part
    of it."""
    core = jobs.core
    rows = [row for row in rows if row.status != "same"]
    return jobs.submit("rename", [core.loc_join(folder, row.old) for row in rows], None,
                       new_names=[row.new for row in rows], **options)
