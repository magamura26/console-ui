"""Compare two places, make them alike, find what is there twice.

    cmp = Comparer(jobs)
    id = cmp.start(left, right, content="bytes", exclude="*.bak")
    ...                                         # the loop goes on
    count, changed = cmp.poll(id)               # rows, also while the job runs
    rows = cmp.rows(id, top, top + height)
    plan = cmp.plan(id, "mirror-right")         # changes nothing
    info = cmp.plan_info(plan)                  # counts and bytes, to be shown
    steps = cmp.steps(plan, 0, 100)
    ...                                         # the user says yes
    job = cmp.run(plan, errors="skip")          # a job like any other

The compare, the sync and the search for duplicates are jobs of the engine:
``Jobs`` has their state, their counters, their questions and their log, and
their events are the job events. The id of a compare or of a search is that of
its job, and of its result beside it. A result is kept until ``forget``, or
until ``MAX_RESULTS`` newer ones are there; to forget the job does not drop it.

Nothing is decided here: states, plans and groups are made by the engine
(``rust/connav-core/src/compare.rs`` has the options, the states and the
reasons in full, ``compare/plan.rs`` the rules, ``ops/syncing.rs`` the run,
``compare/twins.rs`` the duplicates).

Options of ``start`` and their values without them: ``recursive`` True, ``size``
True, ``time`` True, ``tolerance_ns`` 2,000,000,000 (0 to a day), ``offset`` 0
(seconds that are added to the times on the right, two days either way),
``content`` "none" (or "bytes", "hash", "text"), ``white_space`` True (with
"text": runs of blanks and line ends are one blank), ``include``, ``exclude``
and ``ignore`` (masks for files, and one for folders that are not entered),
``links`` "leave" (or "follow": a link counts as what it leads to, "copy": as
itself, and a plan makes, replaces and deletes links), ``verify`` False (True:
every file is read and its SHA-256 kept, and the run of a plan reads a file again
before it touches it), ``chunk``, and the filter of a search for files
(``size_min``, ``size_max``, ``mtime_min_ns``, ``mtime_max_ns``, ``attrs_set``,
``attrs_clear``, ``mode_set``, ``mode_clear``, ``flags_set``, ``flags_clear``).

``away_left`` and ``away_right`` are the links that lead away from this machine
and that the user said yes to, for each side its own (pairs ``(location of the
link, its text)``). A link that is met without its pair is a row with the state
"not-compared", and a line "network-link" in the log names the pair
(``LogLine.link``).
"""
import collections

from . import jobs as _jobs

__all__ = ["STATES", "SORTS", "RULES", "SYNC_OPTIONS", "MAX_ROWS", "MAX_RESULTS", "MAX_PLANS", "Cell", "Row", "Info", "Pair",
           "PlanInfo", "Step", "DuplicatesInfo", "Duplicate", "Comparer"]

#: The states of a row, in the order of ``Info.counts``.
STATES = ("equal", "left-newer", "right-newer", "different", "left-only", "right-only", "not-compared", "pending")
#: The orders of ``Comparer.view``.
SORTS = ("name", "size", "time", "state")
#: The rules of a plan. Those that begin with "delete" need rows.
RULES = ("mirror-right", "mirror-left", "update-right", "update-left", "both",
         "copy-right", "copy-left", "delete-left", "delete-right", "delete-both")
#: The options ``Comparer.run`` takes, as for ``Jobs.submit``.
SYNC_OPTIONS = ("errors", "names", "no_trash", "trash", "mounts", "keep_times", "keep_mode", "keep_owner",
                "keep_setid", "rights", "sync", "chunk", "ratio", "max_unpacked")
#: Rows of one result; a compare of more fails with "limit".
MAX_ROWS = 500000
#: Results that are kept, of compares and searches together, and plans.
MAX_RESULTS = 8
MAX_PLANS = 8


class Cell(collections.namedtuple("Cell", "flags size mtime_ns link")):
    """What one side has: the flags of a listing's row, the size (None for a
    folder), the time in nanoseconds since 1970 (None: not known) and, with
    ``links="copy"``, what a link holds (None: it is no link)."""
    __slots__ = ()


class Row(collections.namedtuple(
        "Row", "id depth name right_name path state why detail left right open excluded")):
    """A row of a compare. ``id`` stays the same, whatever the view shows.
    ``right_name`` is the name on the right where it is spelled in another
    way (``None``: the same). ``path`` goes from the two sides down, with
    ``/`` between. ``why`` is the reason of a state that needs one, a word, and
    ``detail`` English of the engine about it. ``left`` and ``right`` are a
    ``Cell``, or None where that side has nothing. ``open`` is None for what
    cannot be unfolded. ``excluded``: the row, or a folder it is in, was taken
    out."""
    __slots__ = ()


class Info(collections.namedtuple("Info", "left right done stale rows counts excluded hidden overlap shown")):
    """What a result has. ``counts`` goes with ``STATES`` (``count(state)``)
    and counts the rows with a state of their own: a folder that both sides
    have, with something in it, is not among them. ``stale``: a job of this
    engine changed something in one of the sides since, and no plan can be
    made. ``hidden``: entries the masks and the filter left out. ``overlap``:
    one side is in the other, also with the file of the archive it is in, and
    no plan can be made. ``shown``: rows of the view, as of the last ``poll``."""
    __slots__ = ()

    def count(self, state):
        return self.counts[STATES.index(state)]


class Pair(collections.namedtuple("Pair", "row left right left_facts right_facts")):
    """The two places of a row: where the entry is, or would be. The facts are
    what the option ``replaces`` of a copy takes, None where nothing is:
    ``replaces=pair.right_facts or ()`` is right for both."""
    __slots__ = ()


class PlanInfo(collections.namedtuple(
        "PlanInfo", "plan compare rule steps folders copies replaces copy_bytes deletes delete_files delete_bytes "
                    "left_out good links relinks verify unnumbered")):
    """What a plan comes to. ``deletes`` counts a folder that goes with
    everything in it as one, ``delete_files`` the files in them; both count
    links that go. ``left_out``: rows the plan does nothing about, each with its
    reason. ``good``: it can be run (as of now). ``links`` are made, ``relinks``
    take the place of a link. ``verify``: the run reads the files again.
    ``unnumbered``: for each side, whether its file system does not tell one file
    from another, so that an exchange before the plan is not noticed."""
    __slots__ = ()


class Step(collections.namedtuple("Step", "what side row path left right files bytes link")):
    """One thing a plan does (``what``: "folder", "copy", "replace",
    "delete", "make-link", "replace-link", "delete-link"; ``link`` is what the
    link holds) on ``side`` (0 left, 1 right), or one that it leaves out
    (``what`` is the reason then, and ``side`` None). ``path`` ends in
    ``<left name> = <right name>`` where the sides spell the name in two ways;
    ``left`` and ``right`` have each its own."""
    __slots__ = ()


class DuplicatesInfo(collections.namedtuple("DuplicatesInfo", "done groups rows spare files")):
    """What a search for duplicates found. ``spare`` is the bytes that all but
    one file of each group take, ``files`` how many were looked at."""
    __slots__ = ()


class Duplicate(collections.namedtuple("Duplicate", "group file place location size mtime_ns proof")):
    """One file of a group. Rows of a group with the same ``file`` are names
    of one file (hard links): no room is won when one of them goes. ``place``
    is 0 or 1. ``proof``: "bytes" when the files were compared byte by byte,
    "hash" when only their sums (SHA-256) are the same."""
    __slots__ = ()


def _row(raw):
    left, right = raw[8], raw[9]
    return Row(*(raw[:8] + (left and Cell(*left), right and Cell(*right)) + raw[10:]))


class Comparer(object):
    """The compares, the plans and the searches for duplicates of one ``Jobs``
    (default: a new one, of the engine of the process). No method but ``plan``
    waits for a file system. An id the engine does not keep (any more) is the error
    "not-found", a plan "plan-void"."""

    def __init__(self, jobs=None):
        self.jobs = jobs if jobs is not None else _jobs.Jobs()
        self.core = self.jobs.core
        self.engine = self.jobs.engine

    # ---- compare ----------------------------------------------------------------

    def check(self, **options):
        """Raises the error ``start`` would raise for these options."""
        self.core.compare_check(options)

    def start(self, left, right, away_left=(), away_right=(), **options):
        """Compare the folders ``left`` and ``right``; the id of the job and
        of the result."""
        return self.core.compare_start(self.engine, left, right, options, away_left=away_left, away_right=away_right)

    def info(self, id):
        return Info(*self.core.compare_info(self.engine, id))

    def view(self, id, states=None, sort="name", reverse=False, flat=False, excluded=False):
        """How the rows are shown from the next ``poll`` on. ``states``: only
        rows of these, and the folders they are in (None: all). ``flat``: no
        tree, but every row with a state of its own. ``excluded``: those that
        were taken out, too."""
        self.core.compare_view(self.engine, id, states=states, sort=sort, reverse=bool(reverse), flat=bool(flat),
                               excluded=bool(excluded))

    def poll(self, id):
        """``(count, changed)``: takes in what came since. ``rows``, ``index``
        and ``places`` speak of the rows as of this call."""
        return self.core.compare_poll(self.engine, id)

    def rows(self, id, lo, hi):
        return [_row(raw) for raw in self.core.compare_rows(self.engine, id, lo, hi)]

    def index(self, id, row):
        """Where the row with the id ``row`` is shown; None: it is not."""
        return self.core.compare_index(self.engine, id, row)

    def fold(self, id, row, unfold, deep=False):
        """Unfold (``unfold``) or fold the folder ``row``, with ``deep`` those
        in it, too; None: every folder. Folders are folded at first."""
        self.core.compare_fold(self.engine, id, row, bool(unfold), deep=bool(deep))

    def exclude(self, id, rows, out=True):
        """Take the rows out of the result with what is in them, or back in;
        how many changed. A plan made before is void then."""
        return self.core.compare_exclude(self.engine, id, list(rows), bool(out))

    def pairs(self, id, rows):
        return [Pair(*raw) for raw in self.core.compare_pairs(self.engine, id, list(rows))]

    def places(self, id, lo, hi, left=True, right=True):
        """The locations of the shown rows, for ``TempPanels.add``. A row that
        both sides have gives two."""
        return self.core.compare_places(self.engine, id, lo, hi, left=bool(left), right=bool(right))

    def marks(self, id, older=False):
        """``(names, names)`` for the left and the right panel: what only that
        side has, what is newer there and what differs without a newer one.
        ``older``: the older one of two as well. With ``recursive=False`` this
        is the quick compare of two panels."""
        return self.core.compare_marks(self.engine, id, older=bool(older))

    def forget(self, id):
        """Drop the result (also of ``find_duplicates``) and its plans."""
        return self.core.compare_forget(self.engine, id)

    # ---- plans ------------------------------------------------------------------

    def plan(self, id, rule, rows=None):
        """Make a plan of the compare ``id``, for the rows with these ids and
        what is in them, or for all; its number. Changes nothing. Raises
        "plan-void" (the result is stale, or a sync of it has not ended),
        "unfinished" (the compare did not go through) and "into-itself" (one
        side is in the other). To be called on a worker: it may look at every
        file that would go or be copied."""
        return self.core.sync_plan(self.engine, id, rule, None if rows is None else list(rows))

    def plan_info(self, plan):
        return PlanInfo(*self.core.sync_info(self.engine, plan))

    def steps(self, plan, lo, hi):
        """What the plan does, in the order it is done."""
        return [Step(*raw) for raw in self.core.sync_rows(self.engine, plan, lo, hi)]

    def left_out(self, plan, lo, hi):
        """What the plan leaves out, and why (``Step.what``)."""
        return [Step(*raw) for raw in self.core.sync_rows(self.engine, plan, lo, hi, left_out=True)]

    def run(self, plan, **options):
        """Run the plan that the user saw and said yes to; the id of the job
        (kind "sync"). ``options`` are among ``SYNC_OPTIONS``; what goes, goes
        to the trash unless ``trash=False``. A plan is run once, and it is
        "plan-void" when its result is older than a change, and while another
        sync of the result has not ended."""
        return self.core.sync_run(self.engine, plan, options)

    def drop(self, plan):
        return self.core.sync_forget(self.engine, plan)

    # ---- duplicates -------------------------------------------------------------

    def check_duplicates(self, **options):
        self.core.compare_check(options, duplicates=True)

    def find_duplicates(self, places, away=None, **options):
        """Look for files that are there twice in one or two folders; the id
        of the job and of the result. ``away``: a set of pairs for each place.
        One place may be in the other: an entry of both is one row.
        ``options``: ``proof`` "bytes" (or "hash": the sum alone), ``empty``
        False, ``enter_mounts`` False (True: go into the mounts of this machine
        below a place, too), ``recursive``, ``include``, ``exclude``,
        ``ignore``, ``chunk`` and the filter, as for ``start``."""
        return self.core.duplicates_start(self.engine, list(places), options, away=away)

    def duplicates_info(self, id):
        return DuplicatesInfo(*self.core.duplicates_info(self.engine, id))

    def duplicates(self, id, lo, hi):
        """The rows ``lo`` up to ``hi``; those of a group are together, and
        the groups that would free the most bytes come first. They are there
        when the job is done."""
        return [Duplicate(*raw) for raw in self.core.duplicates_rows(self.engine, id, lo, hi)]
