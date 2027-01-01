"""A folder that a job left alone because a mount of another machine is in it.

Delete, the trash and a move take away what is on the other machine too. The
engine does nothing with such a folder and says so in the log of the job; when
the job has ended, the user sees the folders and the mounts, all in one
question, and with a yes the same job runs again for them. Of a folder that
cannot be looked through, or on a system that tells no mounts, the engine does
not know whether there is one (``LogLine.mounts`` is ``(0, [])``): that is what
the question says then."""
from .. import text
from ..core import places
from ..ui.jobs_view import count_of

__all__ = ["offer"]

CODE = "mount-inside"


def offer(app, entry):
    """At the end of a job: ``ended_hooks`` of the board."""
    if entry.job.kind not in ("delete", "move") or entry.job.state == "cancelled":
        return
    lines = [line for line in app.board.jobs.whole_log(entry.id) if line.code == CODE]
    if lines:
        app.when_free(_ask, app, entry, lines)


def _ask(app, entry, lines):
    kind, real = entry.job.kind, app.temp.real
    rows, left = [], {places.folded(line.path) for line in lines}
    ask = "mounts.ask." if any(line.mounts[0] for line in lines) else "mounts.ask.unknown."
    for line in lines:
        count, paths = line.mounts
        rows.append(("", app.temp.path(line.path)))
        rows += [("    ", path) for path in paths]
        if count > len(paths):
            rows.append(("    ", text.t("mounts.more", count=count - len(paths))))
        elif not count:
            rows.append(("    ", text.t("mounts.unknown")))
            # why, in the words of the engine, and the folder below it
            rows += [("    ", part) for part in (line.detail or "").splitlines()]
    if app.ask_yes(text.t("job.kind." + kind), text.t(ask + kind, count=len(lines)), rows,
                   whole=True):
        sources = [at for at in entry.sources
                   if places.folded(at) in left or places.folded(real(at)) in left]
        entry.again(sources, what=count_of([places.own_name(app.core, real(at)) or real(at)
                                            for at in sources]), mounts=True)
