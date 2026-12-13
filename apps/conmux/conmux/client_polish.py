"""The polish of X7.10 on the client: clickable hyperlinks, themes with the
16 ANSI colours of the panes, status line segments, and the confirmation
before a multi-line paste into a pane that has bracketed paste off.

Links. A program's OSC 8 link is clickable with Ctrl+click, and with the
key ``O`` on the link under the cursor in copy mode (or the ``open-link``
command). Both go through one path: the link is looked up in the pane's
mirror, ``links.open_link`` refuses anything but ``http``, ``https`` and
``file`` URLs (and URLs longer than ``links.MAX_OPEN``), the user sees the
URL (and the text of the link, control characters made visible) in a
confirmation before anything is opened, and ``links.open_default`` opens it
with ``xdg-open`` when there is one (an argument list, never a shell), else
copies the URL to the clipboard. Read-only clients may do all of it: it
happens on their side.

Themes. The ``theme`` command picks one of console_ui's themes (with a
preview), applies it to the client and gives the panes the 16 ANSI colours
that fit it (``ansi_for``: derived from the theme's roles, with enough
contrast against its background). The choice belongs to the session: the
client sets the session option ``theme`` on the server (``set-option``),
LAYOUT carries it (``session.theme``), and every client of that session
shows it, at attach, after a detach or a rename, after ``conmux upgrade``
and after a restore. A session that never picked one shows the default:
the config's ``theme``, else the built-in theme with xterm's colours for
the panes. Picking a theme changes no other session and not the default.
A read-only client shows the theme it picks and keeps nothing. A server
from before session themes refuses the option: the choice is then saved
in the config as the default, as it always was. Config keys (the
``apps.conmux`` block of console_ui's config file): ``theme`` (the
default theme key), ``palettes`` (``{theme key: [16 "#rrggbb"]}``, a
pinned palette per theme) and the older ``palette`` (16 colours that win
over everything).

Status line. ``status`` in the config: ``left`` and ``right`` are lists of
segment names; the default is the status line as it was before X7.10::

    {"status": {"left": ["session", "windows"],
                "right": ["prefix", "deck", "copy", "sync", "float", "badge", "ro",
                          "rec", "title", "clock"],
                "sep": "  ", "clock": "%H:%M", "title": 40}}

Segments: ``session`` (``[name]``), ``windows`` (the window list; left only),
``prefix`` (``^B`` while the prefix is pending), ``deck`` (REWIND / REPLAY
and its time), ``copy`` (COPY and the count of new lines), ``sync``,
``float`` (``FLOAT n``), ``badge`` (the last command: ``[✓ 1.2s]``), ``ro``,
``rec``, ``title`` (the pane's title in quotes), ``clock`` (``clock:%H:%M``
takes a ``strftime`` format), ``host`` (the machine's name), and
``text:LITERAL``. A segment with nothing to say is skipped; unknown names
are ignored; ``"title": N`` and ``"title:N"`` cut the title to N characters.

Paste. ``confirm_paste`` (default 2): a paste of at least that many lines
into a pane whose program has not turned bracketed paste on asks first,
showing the line count and the first lines (control characters visible):
Paste, Paste as one line, Cancel (the default). 0 turns the question off.
A pane with bracketed paste on is never asked; a read-only client pastes
nothing.
"""
import colorsys
import socket
import time

from conmux import links as _links
from conmux import proto as P
from conmux.safe import visible

__all__ = ["PolishClient", "ansi_for", "palette_for", "status_config", "link_at", "ask_lines",
           "DEFAULT_STATUS", "SEGMENTS", "contrast"]


# ---- colours ------------------------------------------------------------------------------
def _rgb(h):
    h = h.lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def _hex(c):
    return "#%02x%02x%02x" % tuple(max(0, min(255, int(round(v)))) for v in c)


def _mix(a, b, t):
    return tuple(x * (1 - t) + y * t for x, y in zip(a, b))


def _lum(c):
    def lin(v):
        v /= 255.0
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    r, g, b = (lin(v) for v in c)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a, b):
    """WCAG contrast ratio of two ``"#rrggbb"`` colours (1 to 21)."""
    la, lb = _lum(_rgb(a)), _lum(_rgb(b))
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def _legible(c, bg, toward, minimum=3.0):
    """``c`` moved towards ``toward`` until it has ``minimum`` contrast with ``bg``."""
    for _ in range(12):
        if contrast(_hex(c), _hex(bg)) >= minimum:
            break
        c = _mix(c, toward, 0.12)
    return c


#: hue (degrees) each ANSI colour should have: red green yellow blue magenta cyan
_HUES = ((1, 0), (2, 120), (3, 50), (4, 215), (5, 300), (6, 185))
#: theme roles that carry a colour with a hue, best candidates first
_ROLES = ("danger", "success", "warning", "info", "secondary", "accent", "link", "hotkey",
          "title", "label")


def ansi_for(theme):
    """The 16 ANSI colours (``"#rrggbb"``) for ``theme`` (a dict of the 35
    roles): each hue taken from the role whose colour comes nearest to it
    (``danger`` is red, ``success`` green ...), made up where no role is
    close, and moved towards the text colour until it has at least 3:1
    contrast with the window background. Black, white and their bright
    versions follow the theme's own background and text, so a dark theme has
    a dark ``black`` and a light one a dark ``black`` text colour, never the
    other way round."""
    bg, fg = _rgb(theme["winBg"]), _rgb(theme["text"])
    dark = _lum(bg) < _lum(fg)
    white, black = (255, 255, 255), (0, 0, 0)
    base = {}
    used = set()
    for idx, hue in _HUES:
        best = None
        for role in _ROLES:
            if role in used or role not in theme:
                continue
            c = _rgb(theme[role])
            h, s, v = colorsys.rgb_to_hsv(*(x / 255.0 for x in c))
            if s < 0.25 or v < 0.25:
                continue
            d = abs((h * 360 - hue + 180) % 360 - 180)
            if d <= 40 and (best is None or d < best[0]):
                best = (d, role, c)
        if best is not None:
            used.add(best[1])
            c = best[2]
        else:
            c = tuple(x * 255 for x in colorsys.hsv_to_rgb(hue / 360.0, 0.62, 0.92 if dark else 0.62))
        base[idx] = _legible(c, bg, fg)
    out = [None] * 16
    if dark:
        out[0] = _mix(bg, black, 0.5)
        out[7] = _mix(fg, bg, 0.2)
        out[8] = _legible(_mix(bg, fg, 0.4), bg, fg)
        out[15] = _mix(fg, white, 0.6)
        bright = lambda c: _mix(c, white, 0.3)          # noqa: E731
    else:
        out[0] = _mix(fg, black, 0.3)
        out[7] = _mix(bg, black, 0.12)
        out[8] = _legible(_mix(bg, fg, 0.55), bg, fg)
        out[15] = _mix(bg, white, 0.6)
        bright = lambda c: _mix(c, black, 0.2)          # noqa: E731
    for idx, c in base.items():
        out[idx] = c
        out[idx + 8] = bright(c)
    return [_hex(c) for c in out]


def _valid_palette(p):
    return (isinstance(p, list) and len(p) == 16
            and all(isinstance(c, str) and len(c) == 7 and c[0] == "#"
                    and all(ch in "0123456789abcdefABCDEF" for ch in c[1:]) for c in p))


def palette_for(cfg, key, themes):
    """The 256-colour palette panes are drawn with for theme ``key``: xterm's,
    its first 16 replaced by ``palettes[key]`` (pinned for that theme), else
    by the colours derived from the theme once the config has a ``theme``
    (without one: xterm's, as before X7.10); then the colours of the older
    ``palette`` key (as many as it lists) replace those."""
    from console_ui import cellcodec
    pal = cellcodec.xterm_palette()
    ansi = None
    if isinstance(cfg.get("palettes"), dict) and _valid_palette(cfg["palettes"].get(key)):
        ansi = cfg["palettes"][key]
    elif key in themes and cfg.get("theme") is not None:
        ansi = ansi_for(themes[key])
    if ansi is not None:
        for i, c in enumerate(ansi):
            pal[i] = c.lower()
    one = cfg.get("palette")
    if isinstance(one, list):
        for i, c in enumerate(one[:16]):
            if (isinstance(c, str) and len(c) == 7 and c[0] == "#"
                    and all(ch in "0123456789abcdefABCDEF" for ch in c[1:])):
                pal[i] = c.lower()
    return pal


# ---- the status line ------------------------------------------------------------------------
DEFAULT_STATUS = {"left": ["session", "windows"],
                  "right": ["prefix", "deck", "copy", "sync", "float", "badge", "ro", "rec",
                            "title", "clock"],
                  "sep": "  ", "clock": "%H:%M", "title": 40}
SEGMENTS = ("session", "windows", "prefix", "deck", "copy", "sync", "float", "badge", "ro", "rec",
            "title", "clock", "host", "text")
_MAX_SEG = 24
_HOST = []


def _seg_ok(s):
    return isinstance(s, str) and 0 < len(s) <= 80 and s.split(":", 1)[0] in SEGMENTS


def status_config(cfg):
    """The ``status`` block of the config checked against the defaults: a
    bad entry (wrong type, unknown segment, too long) is dropped, the rest
    stays."""
    out = dict((k, list(v) if isinstance(v, list) else v) for k, v in DEFAULT_STATUS.items())
    raw = cfg.get("status") if isinstance(cfg, dict) else None
    if not isinstance(raw, dict):
        return out
    for side in ("left", "right"):
        v = raw.get(side)
        if isinstance(v, list):
            out[side] = [s for s in v if _seg_ok(s)][:_MAX_SEG]
    if isinstance(raw.get("sep"), str) and len(raw["sep"]) <= 8 and visible(raw["sep"]) == raw["sep"]:
        out["sep"] = raw["sep"]
    if isinstance(raw.get("clock"), str) and 0 < len(raw["clock"]) <= 32:
        out["clock"] = raw["clock"]
    t = raw.get("title")
    if type(t) is int and 1 <= t <= 200:
        out["title"] = t
    return out


def _host():
    if not _HOST:
        try:
            _HOST.append(socket.gethostname().split(".")[0])
        except OSError:
            _HOST.append("")
    return _HOST[0]


def _segment(app, cfg, spec):
    """The text of one segment, "" when it has nothing to show."""
    name, _sep, arg = spec.partition(":")
    lay = app.layout
    if name == "session":
        return "[%s]" % (lay.session_name if lay else "conmux")
    if name == "prefix":
        return "^" + app.prefix_label() if app.prefix_pending else ""
    if name == "deck":
        d = app.decks.get(app.active_pane)
        if d is None:
            return ""
        from conmux.replay_ui import clock as _clock
        return "%s %s" % ("REWIND" if d.kind == "rewind" else "REPLAY", _clock(d.src.time))
    if name == "copy":
        v = app.active_view
        if v is not None and v.copy_mode:
            n = v.new_lines()
            return "COPY +%d" % n if n else "COPY"
        return ""
    if name == "sync":
        return "SYNC" if lay is not None and lay.synced() else ""
    if name == "float":
        if lay is not None and lay.nfloats:
            return "FLOAT %d%s" % (lay.nfloats, " hidden" if lay.floats_hidden else "")
        return ""
    if name == "badge":
        b = lay.badge(app.active_pane) if lay is not None and app.active_pane else None
        return "[%s]" % b[0] if b is not None else ""
    if name == "ro":
        return "RO" if app.readonly else ""
    if name == "rec":
        return "REC" if lay is not None and any(
            p.get("flags", 0) & P.PF_RECORDING for p in lay.panes.values()) else ""
    if name == "title":
        t = lay.title(app.active_pane) if lay is not None and app.active_pane else ""
        if not t:
            return ""
        n = cfg["title"]
        if arg.isdigit() and 1 <= int(arg) <= 200:
            n = int(arg)
        return '"%s"' % (t[:n] + "…" if len(t) > n else t)
    if name == "clock":
        try:
            return time.strftime(arg or cfg["clock"], time.localtime())
        except (ValueError, OverflowError):
            return ""
    if name == "host":
        return _host()
    if name == "text":
        return visible(arg)
    return ""                                           # "windows" is drawn by the status line


# ---- links ---------------------------------------------------------------------------------------
def link_at(src, line, col):
    """``(url, text)`` of the OSC 8 link under absolute ``line``, ``col`` of
    a pane source (the live screen or a history page already fetched), or
    None. ``text`` is the run of cells that carry the link."""
    m = src.mirror
    if not m.valid:
        return None
    if line >= m.top:
        mm, y = m, line - m.top
        if not 0 <= y < m.height:
            return None
    else:
        entry = src.cache.lookup(line, m.top)
        if entry is None:
            return None
        mm = entry[0]
        y = line - mm.top
        if not 0 <= y < len(mm.rows):
            return None
    glyphs, ids = mm.rows[y][0], mm.rows[y][1]
    if not 0 <= col < len(ids):
        return None

    def lid(i):
        s = ids[i]
        return mm.styles[s][4] if s < len(mm.styles) else 0
    k = lid(col)
    if not k or k >= len(mm.links):
        return None
    a = b = col
    while a > 0 and lid(a - 1) == k:
        a -= 1
    while b + 1 < len(ids) and lid(b + 1) == k:
        b += 1
    return mm.links[k], "".join(glyphs[a:b + 1])


# ---- a small modal dialog ----------------------------------------------------------------------------
def _hard_wrap(line, width):
    width = max(8, width)
    return [line[i:i + width] for i in range(0, len(line), width)] or [""]


def ask_lines(app, title, lines, options, default=0, hotkeys=None):
    """A box with ``lines`` (already safe text, wrapped to the box) and a row
    of ``options``; Left/Right/Tab move, Enter picks, Escape cancels, a
    letter in ``hotkeys`` picks. Returns the index, or None when cancelled."""
    state = {"sel": default}
    hotkeys = hotkeys or [o[0].lower() for o in options]

    def layout(scr):
        w = min(scr.cols - 2, max(40, len(title) + 6, sum(len(o) + 4 for o in options) + 2,
                                  min(max(len(x) for x in lines) + 4 if lines else 0, scr.cols - 2)))
        body = []
        for ln in lines:
            body.extend(_hard_wrap(ln, w - 4))
        body = body[:max(1, scr.rows - 7)]
        h = len(body) + 4
        return w, h, body, max(0, (scr.cols - w) // 2), max(0, (scr.rows - 1 - h) // 2)

    def draw(scr):
        w, h, body, x, y = layout(scr)
        scr.shadow(x, y, w, h)
        scr.box(x, y, w, h, "accent", "winBg2", "single")
        scr.text(x + 2, y, " %s " % title, "accent", "winBg2", 1, clip=w - 6)
        for i, t in enumerate(body):
            scr.text(x + 2, y + 1 + i, t, "text", "winBg2", clip=w - 4)
        cx = x + 2
        for i, o in enumerate(options):
            label = " %s " % o
            if i == state["sel"]:
                scr.text(cx, y + h - 2, label, "selFg", "selBg", 1)
            else:
                scr.text(cx, y + h - 2, label, "text", "winBg2")
            state.setdefault("spots", {})[i] = (cx, y + h - 2, len(label))
            cx += len(label) + 2

    def handle(ev):
        if isinstance(ev, tuple):
            if ev[0] == "MOUSE_DOWN":
                for i, (sx, sy, sw) in state.get("spots", {}).items():
                    if sy == ev[2] and sx <= ev[1] < sx + sw:
                        return i
            return app._CONTINUE
        if ev == "ESCAPE":
            return None
        if ev == "ENTER":
            return state["sel"]
        if ev in ("LEFT", "BACKTAB"):
            state["sel"] = (state["sel"] - 1) % len(options)
        elif ev in ("RIGHT", "TAB"):
            state["sel"] = (state["sel"] + 1) % len(options)
        elif isinstance(ev, str) and ev.lower() in hotkeys:
            return hotkeys.index(ev.lower())
        app.invalidate()
        return app._CONTINUE
    return app.modal(handle, draw)


class PolishClient(object):
    """The handlers of X7.10 (a mixin of ``client_app.ClientApp``)."""

    #: ``fn(url) -> message``: what opens a confirmed link; tests replace it
    link_opener = None

    def polish_init(self):
        """After the app is built: the theme and palette of the config (the
        default, until the session's LAYOUT names a theme of its own)."""
        from console_ui.themes import THEMES
        key = self.cfg.get("theme")
        if key not in THEMES:
            key = self.theme_key                # the built-in one
        self._default_theme = key
        self._theme_seen = None                 # (session id, theme) of the last LAYOUT
        self._show_theme(None)

    # ---- themes -------------------------------------------------------------------------------
    def _show_theme(self, key):
        """Show theme ``key`` with its pane colours; None or an unknown key:
        the default (the config's theme and palette)."""
        from console_ui.themes import THEMES
        if key in THEMES:
            self.set_theme(key)
            self._set_ansi(palette_for(dict(self.cfg, theme=key), key, THEMES))
            return
        self.set_theme(self._default_theme)
        self._set_ansi(palette_for(self.cfg, self._default_theme, THEMES))

    def session_theme(self, lay):
        """After a LAYOUT: show its session's theme when the session or its
        theme changed since the last one (an unchanged one leaves the
        picker's preview alone)."""
        s = lay.obj.get("session") or {}
        theme = s.get("theme")
        seen = (lay.session_id, theme if isinstance(theme, str) else None)
        if seen == getattr(self, "_theme_seen", None):
            return
        self._theme_seen = seen
        self._show_theme(seen[1])

    def _set_ansi(self, pal):
        """The panes' 256 colours are ``pal`` from now on."""
        self.ansi = pal
        for src in self.sources.values():
            src.palette = pal
            src.reset_table()
            for page in src.cache.pages.values():          # history pages keep their own tables
                if page[2] is not None:
                    page[2][1] = None
        self.invalidate()

    def cmd_theme(self):
        from console_ui.themes import THEMES, ordered
        keys = ordered()
        start = (self.theme_key, self.ansi)
        cfg = dict(self.cfg, theme=start[0] if self.cfg.get("theme") else "preview")

        def show(i):
            self.set_theme(keys[i])
            self._set_ansi(palette_for(dict(cfg, theme=keys[i]), keys[i], THEMES))
        idx = self.choose("Theme (and the colours of the panes)", [THEMES[k]["name"] for k in keys],
                          sel=keys.index(self.theme_key) if self.theme_key in keys else 0,
                          on_highlight=show)
        if idx is None:
            self.set_theme(start[0])
            self._set_ansi(start[1])
            return
        self.apply_theme(keys[idx])

    def apply_theme(self, key, save=True):
        """Theme ``key`` for the client and its panes; with ``save`` it
        becomes the session's (``set-option theme``; see the module text)."""
        from console_ui.themes import THEMES
        if key not in THEMES:
            return False
        self._show_theme(key)
        name = THEMES[key]["name"]
        lay = self.layout
        if not save:
            self.flash("theme: %s" % name)
        elif self.readonly:
            self.flash("theme: %s (read-only: not kept)" % name)
        elif lay is None or self.conn is None or self.conn.closed:
            self._theme_as_default(key)
        else:
            self._theme_for_session(key, lay.session_id, lay.session_name)
        return True

    def _theme_for_session(self, key, sid, sname):
        from console_ui.themes import THEMES
        from conmux.client_conn import ServerGone

        def done(ok, result):
            if ok:
                return
            if result.get("error") == "bad-args" and "unknown option" in str(result.get("message")):
                self._theme_as_default(key, old_server=True)     # a server from before session themes
            else:
                self.toast("theme: %s" % (result.get("message") or result.get("error")),
                           "danger", 4)
        try:
            self.conn.command("set-option", {"name": "theme", "value": key, "session": sid}, done)
        except ServerGone as e:
            self.lost(e.reason, retry=True)
            return
        except P.ProtocolError as e:
            self.toast("theme: %s" % e, "danger", 4)
            return
        self._after_send()
        self.flash("theme: %s (session %s)" % (THEMES[key]["name"], sname))

    def _theme_as_default(self, key, old_server=False):
        """Save ``key`` as the default theme in the config (what picking a
        theme did before themes were kept per session)."""
        from console_ui import config as _config
        from console_ui.themes import THEMES
        self.cfg["theme"] = key
        self._default_theme = key
        try:
            _config.save(self.cfg, app="conmux")
        except (OSError, TypeError, ValueError) as e:
            self.toast("cannot save the theme: %s" % e, "danger", 4)
            return
        self.flash("theme: %s (saved as the default%s)" % (
            THEMES[key]["name"], ": this server keeps no theme per session" if old_server else ""))

    # ---- the status line --------------------------------------------------------------------------
    def status_text(self):
        """``(left, show_windows, right)`` of the status line: the left text
        (with a space after it when it is not empty), whether the window list
        follows it, and the right text."""
        cfg = self.__dict__.get("_status_cfg")
        if cfg is None:
            cfg = self._status_cfg = status_config(self.cfg)
        left = []
        show = False
        for spec in cfg["left"]:
            if spec == "windows":
                show = True
                break
            t = _segment(self, cfg, spec)
            if t:
                left.append(t)
        right = [t for t in (_segment(self, cfg, s) for s in cfg["right"]) if t]
        text = " ".join(left)
        return (text + " " if text else ""), show, cfg["sep"].join(right)

    # ---- links ------------------------------------------------------------------------------------------
    def _open_link_flow(self, url, text):
        """Show ``url`` (and the link's ``text``) and open it when the user
        agrees; ``links.open_link`` decides what may open."""
        done = []

        def confirm(shown):
            lines = ["Open this link?", "", shown]
            if text.strip():
                lines += ["", "link text: %s" % visible(text.strip())[:80]]
            if not self._can_xdg():
                lines += ["", "(no xdg-open here: the URL is copied to the clipboard instead)"]
            return ask_lines(self, "Open link", lines, ["Open", "Cancel"], default=1,
                             hotkeys=["o", "c"]) == 0

        def opener(u):
            fn = self.link_opener or (lambda x: _links.open_default(x, self.to_clipboard))
            done.append(fn(u))
        try:
            _links.open_link(url, confirm, opener)
        except _links.Refused as e:
            if e.reason != "link not opened":
                self.toast(e.reason, "warning", 5)
            return False
        if done and done[0]:
            self.flash(done[0])
        return True

    def _can_xdg(self):
        return self.link_opener is not None or _links.have_opener()

    def link_under(self, view, line, col):
        src = self.sources.get(view.pane)
        return link_at(src, line, col) if src is not None else None

    def open_link_at_screen(self, x, y):
        """Ctrl+click: the link at screen cell ``(x, y)``; True when there was
        one (the click is then taken)."""
        lay = self.layout
        pane = lay.pane_at(x, y) if lay is not None else 0
        v = self.views.get(pane)
        if v is None or pane in self.decks or not (v.x <= x < v.x + v.w and v.y <= y < v.y + v.h):
            return False
        hit = self.link_under(v, v.first_line() + (y - v.y), x - v.x)
        if hit is None:
            return False
        self._open_link_flow(*hit)
        return True

    def open_link_at_copy_cursor(self, view):
        c = view.copy_cursor
        if not view.copy_mode or c is None:
            self.toast("open-link: move the copy cursor onto a link", "info", 3)
            return
        hit = self.link_under(view, c[0], c[1])
        if hit is None:
            self.toast("no link under the cursor", "info", 3)
            return
        self._open_link_flow(*hit)

    def cmd_open_link(self):
        v = self.active_view
        if v is None:
            return
        if not v.copy_mode:
            v.enter_copy_mode()
            self.toast("copy mode: move onto a link and press O (or run open-link again)", "info", 4)
            return
        self.open_link_at_copy_cursor(v)

    # ---- paste ---------------------------------------------------------------------------------------------
    def paste_gate(self, pane, text):
        """What to paste into ``pane`` after the question of X7.10: ``text``
        (as it is, or as one line), or None when the user cancelled. Never
        asks when the pane has bracketed paste on, the paste is shorter than
        ``confirm_paste`` lines or the client is read-only."""
        lay = self.layout
        n = self.cfg.get("confirm_paste", 2)
        if (self.readonly or lay is None or type(n) is not int or n <= 0 or "\n" not in text
                or lay.flags(pane) & P.PF_BRACKETED_PASTE or self.overlay is not None):
            return text
        lines = text.split("\n")
        if lines and lines[-1] == "":
            lines.pop()                                   # a final newline is not a line
        if len(lines) < n:
            return text
        shown = ["%d lines, %d characters, into a pane whose program has not asked for "
                 "bracketed paste:" % (len(lines), len(text)), ""]
        for ln in lines[:5]:
            shown.append("| " + visible(ln)[:200])
        if len(lines) > 5:
            shown.append("... and %d more lines" % (len(lines) - 5))
        i = ask_lines(self, "Paste %d lines?" % len(lines), shown,
                      ["Paste", "Paste as one line", "Cancel"], default=2, hotkeys=["p", "o", "c"])
        if i == 0:
            return text
        if i == 1:
            return " ".join(lines)
        return None
