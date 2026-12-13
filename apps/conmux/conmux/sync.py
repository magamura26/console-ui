"""Synchronized input (X7.6): what is typed or pasted into one pane of a
group goes to every pane of the group, each encoded for that pane's own
modes (cursor keys, bracketed paste, keypad).

The group is a set of pane ids of one window (``Window.sync``). It is
active with two or more members; its members carry ``PF_SYNC`` in LAYOUT
(the client marks the status line and the borders). Mouse reports and focus
events are not mirrored. Read-only clients cannot change it (every command
but a few is refused for them) and their input is dropped before it gets
here. It is never on by default, and it goes off by itself when a member
pane ends or is killed without the user asking: the pane set is no longer
what the user chose to type into.

A file-manager pane (F3) is never part of a group: ``sync-panes`` without
``panes`` takes the window's process panes only, naming a file-manager pane
(or ``sync-pane`` on one) is ``bad-args``.

A mixin of ``conmux.core.Server``.
"""
from console_ui import keyenc

from conmux import notify
from conmux import proto
from conmux.commands import CmdError, _bool

__all__ = ["SyncCommands", "active"]


def _is_pty(p):
    """A pane with a process the keys can go to: not a file-manager pane
    (F3), whose input is its own client-side UI."""
    return getattr(p, "kind", "pty") == "pty"


def _check_pty(p):
    if not _is_pty(p):
        raise CmdError("bad-args", "pane %d is a file-manager pane: it takes no synchronized "
                                   "input" % p.id)


def active(w):
    """True when window ``w`` has an active group (two or more panes)."""
    return len(w.sync) >= 2


class SyncCommands(object):
    # ---- commands --------------------------------------------------------------------
    def cmd_sync_panes(self, c, args):
        """``sync-panes {window?, on?, panes?: [pane ids]}`` -> ``{window,
        panes: [ids]}``: synchronized input for the window. ``on`` missing:
        toggle. On: every pane of the window, or only ``panes`` (the chosen
        ones). Off: the group is gone. Needs two or more panes."""
        w = self._window(c, args)
        on = _bool(args, "on")
        chosen = args.get("panes")
        if chosen is not None:
            if (not isinstance(chosen, list) or len(chosen) > len(w.panes)
                    or not all(type(i) is int for i in chosen)):
                raise CmdError("bad-args", "panes must be a list of pane ids")
            for i in chosen:
                if i not in w.panes:
                    raise CmdError("no-such-pane", "no pane %d in this window" % i)
                _check_pty(w.panes[i])
            if on is None:
                on = True
        if on is None:
            on = not active(w)
        if on:
            group = frozenset(chosen if chosen is not None else
                              [i for i, q in w.panes.items() if _is_pty(q)])
            if len(group) < 2:
                raise CmdError("failed", "synchronized input needs two or more panes")
        else:
            group = frozenset()
        self._sync_set(w, group)
        return {"window": w.id, "panes": sorted(w.sync)}

    def cmd_sync_pane(self, c, args):
        """``sync-pane {pane?, on?}`` -> ``{window, panes}``: add the pane to
        the window's group (or remove it; ``on`` missing: toggle). A group of
        one does nothing yet; with two or more it is active."""
        p = self._pane(c, args)
        w = p.window
        on = _bool(args, "on")
        if on is None:
            on = p.id not in w.sync
        if on:
            _check_pty(p)
        group = set(w.sync)
        if on:
            group.add(p.id)
        else:
            group.discard(p.id)
        self._sync_set(w, frozenset(group))
        return {"window": w.id, "panes": sorted(w.sync)}

    def _sync_set(self, w, group):
        w.sync = group
        self.touch(w.session)
        self.send_layout(w.session)

    # ---- the input path ----------------------------------------------------------------
    def sync_input(self, p, event):
        """Called by ``on_input`` for a key or paste typed into pane ``p``:
        the same to every other live pane of its group. Returns the number
        of panes it reached."""
        w = p.window
        n = 0
        for pid in w.sync:
            q = w.panes.get(pid)
            if q is None or q is p or q.dead or not _is_pty(q):
                continue
            m = q.vt.modes
            if isinstance(event, str):
                if event == "FOCUS_IN" or event == "FOCUS_OUT":
                    continue
                data = keyenc.encode_key(event, m)
            elif event[0] == "PASTE":
                data = keyenc.encode_paste(event[1], m)
            else:
                continue                    # mouse reports stay in their pane
            if data and self.ps.write(q, data) >= 0:
                n += 1
        return n

    # ---- the pane set changes -------------------------------------------------------------
    def sync_pane_left(self, p, asked):
        """Pane ``p`` is going away. ``asked``: the user closed it, so it
        just leaves the group (and a group of one is gone); otherwise
        (its process ended) the whole group is switched off, with a toast."""
        w = p.window
        if w is None or p.id not in w.sync:
            return
        if asked:
            rest = w.sync - {p.id}
            w.sync = rest if len(rest) >= 2 else frozenset()
            return
        was = active(w)
        w.sync = frozenset()
        if was:
            notify.toast(self, w.session,
                         "synchronized input off: pane %d ended" % p.id,
                         proto.TOAST_WARN, p.id)
