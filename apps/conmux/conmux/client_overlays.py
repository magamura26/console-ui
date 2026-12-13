"""Overlays of the client: statistics (X7.12), the process panel (X7.8) and
global search (X7.7).

Each is a modal panel over the pane area (``App.modal``: the event loop of
the app keeps running under it, so frames, replies and timers go on). The
data comes from the server by COMMAND while the panel is open:

* statistics and processes ask once a second (``Panel.INTERVAL``) from a
  timer that exists only while the panel is open, and never send a second
  request while one is unanswered; closing cancels the timer;
* search asks once, when the user presses Enter, and can cancel.

Nothing is asked and no timer is armed while no panel is open, so the idle
client stays idle. Pane text, titles and process names that come from the
server are already safe (``safe.visible``); the panels draw them as text
and never interpret them.

Imports no console_ui at module level (the screen and the app are passed in
and used through their methods).
"""
from conmux import stats as _stats

__all__ = ["stats_overlay", "procs_overlay", "search_overlay", "try_jump", "jump_to"]

#: result lines kept by the search panel
MAX_SHOWN = 2000


def ask(app, name, args, callback):
    """COMMAND ``name`` whose REPLY, ok or not, calls ``callback(ok,
    result)``; False when it could not be sent."""
    from conmux import proto as P
    from conmux.client_conn import ServerGone
    conn = app.conn
    if conn is None or conn.closed:
        return False
    try:
        conn.command(name, args, callback)
    except (ServerGone, P.ProtocolError):
        return False
    app._after_send()
    return True


class Panel(object):
    """A boxed, scrollable list of text lines; the base of the overlays.
    Subclasses fill ``lines`` (strings, or ``(string, role)`` with a theme
    colour role) and call ``app.invalidate()`` when it changes."""

    #: seconds between two requests of an overlay that refreshes
    INTERVAL = 1.0

    def __init__(self, app, title, footer=""):
        self.app = app
        self.title = title
        self.footer = footer
        self.lines = []
        self.top = 0
        self.open = False
        self.timer = None

    # ---- geometry and drawing ----
    #: True: the panel always takes the whole pane area (search), else it fits its text
    full = False

    def geom(self, scr):
        if self.full or not self.lines:
            w = max(24, scr.cols - 2)
            h = max(5, scr.rows - 2)
            return (scr.cols - w) // 2, 0, w, h
        widest = max([len(x[0] if isinstance(x, tuple) else x) for x in self.lines]
                     + [len(self.title) + 8, len(self.footer) + 6, 40])
        w = max(24, min(scr.cols - 2, widest + 4))
        h = max(5, min(scr.rows - 2, len(self.lines) + 2 + self.extra_rows()))
        return (scr.cols - w) // 2, max(0, (scr.rows - 1 - h) // 2), w, h

    def visible_rows(self, scr):
        return max(1, self.geom(scr)[3] - 2 - self.extra_rows())

    def extra_rows(self):
        """Rows at the bottom of the interior the subclass draws itself."""
        return 0

    def draw(self, scr):
        x, y, w, h = self.geom(scr)
        scr.shadow(x, y, w, h)
        scr.box(x, y, w, h, "accent", "winBg2", "single")
        scr.fill(x + 1, y + 1, w - 2, h - 2, " ", "text", "winBg2")
        scr.text(x + 2, y, " %s " % self.title, "accent", "winBg2", 0, clip=w - 6)
        vis = self.visible_rows(scr)
        n = len(self.lines)
        self.top = max(0, min(self.top, max(0, n - vis)))
        for r in range(vis):
            i = self.top + r
            if i >= n:
                break
            self.draw_line(scr, x + 2, y + 1 + r, w - 4, i, self.lines[i])
        self.draw_extra(scr, x, y, w, h)
        if self.footer:
            scr.text_center(x, y + h - 1, w, " %s " % self.footer, "textMuted", "winBg2")

    def draw_line(self, scr, x, y, w, i, line):
        text, role = line if isinstance(line, tuple) else (line, "text")
        scr.text(x, y, text, role, "winBg2", 0, clip=w, ellipsis=True)

    def draw_extra(self, scr, x, y, w, h):
        pass

    # ---- events ----
    def handle(self, ev):
        app = self.app
        if isinstance(ev, tuple):
            if ev[0] == "MOUSE_WHEEL_UP":
                self.top -= 3
            elif ev[0] == "MOUSE_WHEEL_DOWN":
                self.top += 3
            return app._CONTINUE
        if ev == "ESCAPE" or (ev in ("q", "Q") and self.quit_on_q()):
            return self.on_escape()
        vis = self.visible_rows(app.screen)
        if ev == "DOWN" and self.scroll_keys():
            self.top += 1
        elif ev == "UP" and self.scroll_keys():
            self.top -= 1
        elif ev == "PGDN" and self.scroll_keys():
            self.top += vis
        elif ev == "PGUP" and self.scroll_keys():
            self.top -= vis
        elif ev == "HOME" and self.scroll_keys():
            self.top = 0
        elif ev == "END" and self.scroll_keys():
            self.top = len(self.lines)
        else:
            res = self.on_key(ev)
            if res is not app._CONTINUE:
                return res
        app.invalidate()
        return app._CONTINUE

    def quit_on_q(self):
        return True

    def scroll_keys(self):
        return True

    def on_escape(self):
        return None

    def on_key(self, ev):
        return self.app._CONTINUE

    # ---- running ----
    def start(self):
        """Called when the panel opens (ask for the first sample)."""

    def refresh(self):
        """The timer: ask again (subclasses of refreshing panels)."""

    def run(self):
        self.open = True
        self.start()
        try:
            return self.app.modal(self.handle, self.draw)
        finally:
            self.open = False
            if self.timer is not None:
                self.timer.cancel()
                self.timer = None

    def tick(self):
        """Arm the next refresh; the timer lives only while the panel is open."""
        self.timer = None
        if not self.open:
            return
        self.timer = self.app.call_later(self.INTERVAL, self.tick)
        self.refresh()


# ---- statistics (X7.12) -------------------------------------------------------------------

class StatsPanel(Panel):
    def __init__(self, app):
        Panel.__init__(self, app, "conmux statistics", "Esc: close   PgUp/PgDn: scroll   "
                                                       "updates once a second")
        self.cur = self.prev = None
        self.busy = False
        self.lines = ["asking the server ..."]

    def start(self):
        self.tick()

    def refresh(self):
        if self.busy:
            return
        self.busy = True
        if not ask(self.app, "stats", {}, self.got):
            self.busy = False
            self.lines = ["not connected to the server"]
            self.app.invalidate()

    def got(self, ok, res):
        self.busy = False
        if not self.open:
            return
        if not ok:
            self.lines = ["stats: %s" % (res.get("message") or res.get("error"))]
        else:
            self.prev, self.cur = self.cur, res
            conn = self.app.conn
            local = list(conn.latency.samples) if conn is not None else None
            self.lines = _stats.format_lines(self.cur, self.prev, local)
        self.app.invalidate()


def stats_overlay(app):
    """The statistics overlay (View > Statistics)."""
    StatsPanel(app).run()


# ---- the process panel (X7.8) -------------------------------------------------------------

def _mb(kb):
    return _stats.human(kb * 1024)


def process_lines(cur, prev=None):
    """Text rows of a ``pane-procs`` result: per pane its tree with CPU % (over
    the time since the previous sample, else the average since the process
    started), RSS, state and command line."""
    out = []
    old = {}
    dt = 0.0
    if prev is not None and cur["t"] > prev["t"]:
        dt = cur["t"] - prev["t"]
        for pa in prev.get("panes", ()):
            for q in pa["procs"]:
                old[q["pid"]] = q["cpu_ticks"]
    tck = float(cur.get("clk_tck") or 100)
    for pa in cur.get("panes", ()):
        out.append(("pane %d%s" % (pa["pane"], "" if pa["alive"] else "  (no process)"), "accent"))
        if pa["procs"]:
            out.append(("%8s %6s %7s %5s %4s  %s" % ("PID", "%CPU", "RSS", "STATE", "THR", "COMMAND"),
                        "textMuted"))
        for q in pa["procs"]:
            if dt and q["pid"] in old:
                pct = (q["cpu_ticks"] - old[q["pid"]]) / tck / dt * 100.0
            else:
                pct = q.get("cpu_pct_avg", 0.0)
            out.append("%8d %6.1f %7s %5s %4d  %s%s" % (
                q["pid"], pct, _mb(q["rss_kb"]), q["state"], q["threads"],
                "  " * q["depth"], q["cmdline"] or q["name"]))
        out.append("")
    if not out:
        out.append("no pane")
    return out


class ProcsPanel(Panel):
    def __init__(self, app, all_panes=False):
        Panel.__init__(self, app, "processes", "")
        self.all = all_panes
        self.cur = self.prev = None
        self.busy = False
        self.lines = ["reading /proc ..."]
        self._footer()

    def _footer(self):
        self.footer = "Esc: close   a: %s   updates once a second" % (
            "this pane only" if self.all else "all panes of the session")

    def start(self):
        self.tick()

    def refresh(self):
        if self.busy:
            return
        args = {"session": self._session()} if self.all else {"pane": self.app.active_pane}
        self.busy = True
        if not ask(self.app, "pane-procs", args, self.got):
            self.busy = False
            self.lines = ["not connected to the server"]
            self.app.invalidate()

    def _session(self):
        lay = self.app.layout
        return lay.session_id if lay is not None else 0

    def got(self, ok, res):
        self.busy = False
        if not self.open:
            return
        if not ok:
            self.lines = ["pane-procs: %s" % (res.get("message") or res.get("error"))]
        else:
            self.prev, self.cur = self.cur, res
            self.lines = process_lines(self.cur, self.prev)
        self.app.invalidate()

    def on_key(self, ev):
        if ev in ("a", "A"):
            self.all = not self.all
            self.cur = self.prev = None
            self._footer()
            if not self.busy:
                self.refresh()
        return self.app._CONTINUE


def procs_overlay(app):
    """The process panel (View > Processes)."""
    ProcsPanel(app).run()


# ---- global search (X7.7) ------------------------------------------------------------------

class SearchPanel(Panel):
    """A pattern line, the options, the results; Enter on the pattern runs the
    search, Tab moves between the pattern and the results, Enter on a result
    jumps to it."""

    full = True

    def __init__(self, app, pattern=""):
        Panel.__init__(self, app, "search all panes", "")
        self.pattern = pattern
        self.regex = True
        self.icase = False
        self.recordings = False
        self.everywhere = True
        self.results = []
        self.sel = 0
        self.focus = "input"
        self.searching = False
        self.status = "type a pattern, Enter to search"
        self.tag = 0
        self.jump = None
        self.error = None
        self._set_footer()

    def _set_footer(self):
        self.footer = ("Enter: go  Tab: switch  Esc: stop/close  "
                       "^R regex  ^E case  ^O recordings  ^A sessions")

    # ---- layout: lines are the results; two rows below them are ours ----
    def extra_rows(self):
        return 3

    def scroll_keys(self):
        return False

    def draw_extra(self, scr, x, y, w, h):
        base = y + h - 4
        scr.text(x + 2, base, self.status, "textMuted", "winBg2", 0, clip=w - 4, ellipsis=True)
        opts = "%s regex   %s ignore case   %s recordings   %s all sessions" % (
            "[x]" if self.regex else "[ ]", "[x]" if self.icase else "[ ]",
            "[x]" if self.recordings else "[ ]", "[x]" if self.everywhere else "[ ]")
        scr.text(x + 2, base + 1, opts, "textMuted", "winBg2", 0, clip=w - 4, ellipsis=True)
        prompt = "search: "
        role = "selFg" if self.focus == "input" else "text"
        scr.text(x + 2, base + 2, prompt + self.pattern + ("_" if self.focus == "input" else ""),
                 role, "winBg2", 0, clip=w - 4, ellipsis=True)

    def draw_line(self, scr, x, y, w, i, line):
        on = (i == self.sel and self.focus == "list")
        fg, bg = ("selFg", "selBg") if on else ("text", "winBg2")
        if on:
            scr.fill(x - 1, y, w + 2, 1, " ", fg, bg)
        scr.text(x, y, line, fg, bg, 0, clip=w, ellipsis=True)

    # ---- the search ----
    def run_search(self):
        if not self.pattern:
            return
        self.tag += 1
        tag = "s%d" % self.tag
        args = {"pattern": self.pattern, "regex": self.regex, "icase": self.icase,
                "recordings": self.recordings, "max": 500, "tag": tag}
        if not self.everywhere:
            lay = self.app.layout
            if lay is not None:
                args["session"] = lay.session_id
        self.results = []
        self.lines = []
        self.sel = 0
        self.top = 0
        self.error = None
        self.searching = True
        self.status = "searching ..."
        if not ask(self.app, "search-all", args, lambda ok, res, t=tag: self.got(t, ok, res)):
            self.searching = False
            self.status = "not connected to the server"

    def got(self, tag, ok, res):
        if tag != "s%d" % self.tag or not self.open:
            return
        self.searching = False
        if not ok:
            self.status = "search: %s" % (res.get("message") or res.get("error"))
            self.app.invalidate()
            return
        items = []
        rows = []
        for r in res.get("results", ()):
            items.append(("pane", r))
            rows.append("%s:%s.%s  line %d  %s" % (
                r.get("session_name"), r.get("window_index"), r.get("pane_index"), r["line"],
                r.get("text", "")))
        for r in res.get("recordings", ()):
            items.append(("rec", r))
            rows.append("recording %s  line %d  %s" % (r.get("recording"), r["line"], r.get("text", "")))
        self.results = items[:MAX_SHOWN]
        self.lines = rows[:MAX_SHOWN]
        note = []
        if res.get("truncated"):
            note.append("first %d shown" % len(items))
        if res.get("timed_out"):
            note.append("time budget reached")
        if res.get("cancelled"):
            note.append("cancelled")
        self.status = "%d result%s in %d pane%s, %d lines read in %.2f s%s" % (
            len(items), "" if len(items) == 1 else "s", res.get("panes_done", 0),
            "" if res.get("panes_done", 0) == 1 else "s", res.get("scanned_lines", 0),
            res.get("elapsed", 0.0), "  (%s)" % ", ".join(note) if note else "")
        if items:
            self.focus = "list"
        self.app.invalidate()

    def cancel(self):
        self.tag += 1                       # its answer is ignored
        self.searching = False
        self.status = "cancelled"
        ask(self.app, "search-cancel", {}, lambda ok, res: None)

    # ---- keys ----
    def on_escape(self):
        if self.searching:
            self.cancel()
            self.app.invalidate()
            return self.app._CONTINUE
        return None

    def quit_on_q(self):
        return False

    def on_key(self, ev):
        app = self.app
        if isinstance(ev, str):
            if ev == "TAB":
                self.focus = "list" if self.focus == "input" and self.results else "input"
            elif ev == "CTRL_R":
                self.regex = not self.regex
            elif ev == "CTRL_E":
                self.icase = not self.icase
            elif ev == "CTRL_O":
                self.recordings = not self.recordings
            elif ev == "CTRL_A":
                self.everywhere = not self.everywhere
            elif self.focus == "input":
                if ev == "ENTER":
                    self.run_search()
                elif ev == "BACKSPACE":
                    self.pattern = self.pattern[:-1]
                elif ev == "CTRL_U":
                    self.pattern = ""
                elif ev == "DOWN" and self.results:
                    self.focus = "list"
                elif len(ev) == 1 and ev >= " ":
                    self.pattern += ev
            else:
                n = len(self.results)
                vis = self.visible_rows(app.screen)
                if ev == "DOWN":
                    self.sel = min(n - 1, self.sel + 1)
                elif ev == "UP":
                    if self.sel == 0:
                        self.focus = "input"
                    self.sel = max(0, self.sel - 1)
                elif ev == "PGDN":
                    self.sel = min(n - 1, self.sel + vis)
                elif ev == "PGUP":
                    self.sel = max(0, self.sel - vis)
                elif ev == "HOME":
                    self.sel = 0
                elif ev == "END":
                    self.sel = max(0, n - 1)
                elif ev == "ENTER" and self.results:
                    self.jump = self.results[self.sel]
                    return None
                elif len(ev) == 1 and ev >= " ":
                    self.focus = "input"
                    self.pattern += ev
            self._keep_visible(app)
        elif ev[0] == "PASTE":
            self.pattern += str(ev[1]).split("\n")[0]
            self.focus = "input"
        return app._CONTINUE

    def _keep_visible(self, app):
        vis = self.visible_rows(app.screen)
        if self.sel < self.top:
            self.top = self.sel
        elif self.sel >= self.top + vis:
            self.top = self.sel - vis + 1

    def handle(self, ev):
        # in the list the arrow keys move the selection, not the scroll
        return Panel.handle(self, ev)


def search_overlay(app, pattern=""):
    """The global search (View > Search all panes); Enter on a result jumps
    to its pane and into copy mode at its line (a recording opens in the
    player)."""
    panel = SearchPanel(app, pattern)
    panel.run()
    if panel.searching:
        panel.cancel()
    if panel.jump is not None:
        kind, r = panel.jump
        if kind == "pane":
            jump_to(app, r["pane"], r["line"], r.get("x", 0))
        elif r.get("path"):
            app.open_deck(app.active_pane, r["path"], "replay")
        else:
            app.toast("that recording's file name cannot be opened from here", "warning", 3)


# ---- jumping to a line of a pane ---------------------------------------------------------------

def jump_to(app, pane, line, col=0):
    """Select ``pane`` (its window too), enter copy mode there and put the
    cursor on ``line``. The pane's frame may still be on its way when the
    window changes; the jump then waits for it (``try_jump`` runs after
    each frame)."""
    app.jump_target = (pane, line, col)
    lay = app.layout
    if lay is not None and app.active_pane == pane and try_jump(app):
        return
    app.command("select-pane", {"pane": pane}, lambda res: try_jump(app))


def try_jump(app):
    """Do the pending jump when its pane is shown and has a frame; True
    when it was done."""
    t = getattr(app, "jump_target", None)
    if t is None:
        return False
    pane, line, col = t
    v = app.views.get(pane)
    src = app.sources.get(pane)
    if v is None or src is None or not src.mirror.valid or app.active_pane != pane:
        return False
    app.jump_target = None
    if app.decks.get(pane) is not None:
        app.close_deck(pane)
    v.enter_copy_mode()
    v.goto(line, min(col, max(0, v.w - 1)))
    app.invalidate()
    return True
