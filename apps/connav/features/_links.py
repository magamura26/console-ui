"""What a copy with "follow links" did not follow.

A job goes through a link that leads away from this machine only when the user
said yes to that link. One it meets inside of a folder nobody was asked about,
so it is copied as the link it is. Here the user hears which ones those are, and
may answer for each of them; what he says yes to is copied then, in the place
of the copied link."""
from .. import text
from ..core import places

__all__ = ["offer"]

#: What the engine writes beside the line of such a link.
_AS_LINK = "copied as a link"


def offer(app, job, sources, folder, name, away):
    """At the end of the copy ``job`` of ``sources`` into ``folder``, the only
    one of them under ``name`` (None: its own); ``away``: the links the job
    was allowed."""
    if job.state == "cancelled":
        return
    left = [line for line in app.board.jobs.whole_log(job.id)
            if line.code == "network-link" and line.detail == _AS_LINK and line.link]
    if left:
        app.when_free(_ask, app, left, [app.temp.real(at) for at in sources], folder, name, away)


def _ask(app, left, sources, folder, name, away):
    rows = [("", "%s: %s" % (line.link[0], line.link[1])) for line in left]
    if app.ask_yes(text.t("links.title"), text.t("links.left", count=len(left)), rows):
        _next(app, list(left), sources, folder, name, away)


def _next(app, left, sources, folder, name, away):
    """Ask about the first of ``left``, then about the others."""
    if not left:
        return
    line = left.pop(0)
    at, said = line.link
    block = places.Block(at, "network-link", said, line.reason)
    question, rows = places.question(block)
    if app.ask_yes(text.t("links.title"), question, rows, whole=True):
        places.allow(app.allowed, (block,))
        _copy(app, at, said, _target(app.core, at, sources, folder, name), away)
    app.when_free(_next, app, left, sources, folder, name, away)


def _target(core, at, sources, folder, name):
    """Where the job put the copy of ``at``; None when that is not known."""
    way = places.chain(core, at)
    known = [places.folded(place) for place in way]
    for source in sources:
        if places.folded(source) not in known:
            continue
        to = core.loc_join(folder, name or core.loc_name(source))
        for below in way[known.index(places.folded(source)) + 1:]:
            to = core.loc_join(to, core.loc_name(below))
        return to
    return None


def _copy(app, at, said, target, away):
    """Copy what the link ``at`` leads to over its copy ``target``, when that
    is still the link the job made."""
    core, engine = app.core, app.engine
    if target is None:
        app.say(text.t("links.elsewhere", path=at), "warning", 8)
        return
    pairs = places.both(away, ((at, said),))

    def look():
        try:
            return engine.link_text(target, away=away) == said
        except core.EngineError as e:
            if e.code in places.GONE + ("invalid-argument",):   # there is none, or no link
                return False
            raise

    def looked(same):
        if not same:                    # a rule gave it another name, or it was changed since
            app.say(text.t("links.elsewhere", path=at), "warning", 8)
            return
        into, name = core.loc_parent(target), core.loc_name(target)
        app.board.submit("copy", [at], into, away=pairs, what=name, folders=(into,), name=name,
                         follow_links=True, exists="overwrite",
                         done=lambda job: offer(app, job, [at], into, name, pairs))

    app.work(look, done=looked)
