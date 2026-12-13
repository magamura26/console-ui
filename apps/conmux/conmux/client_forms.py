"""Small shared pieces of the file manager's job and tool dialogs (F3.3, F7).

    fmt_size, fmt_rate, fmt_eta, fmt_time    numbers as text
    vis                                      a name as safe text (control
                                             characters and bytes that are
                                             not UTF-8 made visible)
    FormDialog / run_form                    a modal form: text, choice and
                                             check fields, Enter = OK, Esc
                                             = cancel
    parse_rate                               "10M" -> bytes per second

File names and contents are data: every string that may hold one goes
through ``vis`` before it is drawn, and a text field is never pre-filled
with a value that is not plainly printable (``safe_default``).
"""
from conmux import fm_model as M

__all__ = ["fmt_size", "fmt_rate", "fmt_eta", "fmt_time", "vis", "safe_default", "parse_rate",
           "FormDialog", "run_form"]

vis = M.display_name

_UNITS = ("B", "KiB", "MiB", "GiB", "TiB", "PiB")


def fmt_size(n):
    """1536 -> "1.5 KiB"; None -> "?"."""
    if n is None:
        return "?"
    n = float(n)
    for u in _UNITS:
        if abs(n) < 1024.0 or u == _UNITS[-1]:
            return "%d B" % n if u == "B" else "%.1f %s" % (n, u)
        n /= 1024.0
    return "%d B" % n


def fmt_rate(n):
    return "%s/s" % fmt_size(n) if n else "-"


def fmt_eta(sec):
    if sec is None:
        return "-"
    sec = int(sec)
    h, rest = divmod(sec, 3600)
    m, s = divmod(rest, 60)
    return "%d:%02d:%02d" % (h, m, s) if h else "%d:%02d" % (m, s)


def fmt_time(t):
    """Seconds since the epoch -> "2026-12-11 14:03:05" (local time)."""
    import time
    if not t:
        return "-"
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t))
    except (OverflowError, OSError, ValueError):
        return "?"


def safe_default(text):
    """``text`` when it is plainly printable (nothing the dialog would have
    to hide), else "": an input line is never pre-filled with control
    bytes."""
    return text if vis(text) == text else ""


def parse_rate(text):
    """``"0"`` / ``""`` -> 0, ``"500k"`` -> 500 * 1024, ``"10M"`` -> 10 MiB
    (bytes per second); None when it is not a number."""
    t = text.strip().lower().rstrip("/s").rstrip("b").rstrip("i")
    if not t:
        return 0
    mult = 1
    if t[-1] in "kmgt":
        mult = 1024 ** ("kmgt".index(t[-1]) + 1)
        t = t[:-1].strip()
    try:
        v = float(t)
    except ValueError:
        return None
    if v < 0 or v != v:
        return None
    return int(v * mult)


# ---- the form ----------------------------------------------------------------------

class FormDialog(object):
    """A modal form. ``fields`` is a list of dicts:

    ``{"id", "kind": "text", "label", "value", "width"?}``
    ``{"id", "kind": "choice", "label", "value", "choices": [(value, label)]}``
    ``{"id", "kind": "check", "label", "value": bool}``
    ``{"id", "kind": "bits", "label", "value": int, "names": [...]}`` (a row of
    check boxes, the first name the highest bit; Left / Right move, Space toggles)

    ``lines`` are text lines above the fields (already safe, or made safe
    here). ``validate(values)`` returns an error text (the form stays open)
    or None. ``run()`` returns ``{id: value}`` or None when cancelled.
    Keys: Tab / Down / Up move between fields, Left / Right / Space change
    a choice, Space toggles a check, Enter accepts, Esc cancels."""

    def __init__(self, app, title, fields, lines=(), validate=None, hint=None, preview=None,
                 on_change=None):
        from console_ui.widgets import TextInput
        self.app = app
        #: ``preview(values) -> [(text, role)]``: lines drawn below the fields
        #: (a list that follows the fields while they are edited); PgUp / PgDn scroll it
        self.preview = preview
        self.preview_top = 0
        #: ``on_change(changed_id, values) -> {id: new value}``: fields that follow another
        self.on_change = on_change
        self.title = title
        self.lines = [vis(str(x)) for x in lines]
        self.fields = [dict(f) for f in fields]
        self.validate = validate
        self.hint = hint or "Enter: OK   Esc: cancel   Tab: next field   Space / Left / Right: change"
        self.error = None
        self.focus = 0
        self.inputs = {}
        for f in self.fields:
            if f["kind"] == "text":
                ti = TextInput(0, 0, w=10, value=str(f.get("value", "")))
                ti.caret = len(ti.value)
                self.inputs[f["id"]] = ti
            elif f["kind"] == "choice":
                vals = [c[0] for c in f["choices"]]
                f["index"] = vals.index(f["value"]) if f.get("value") in vals else 0
            elif f["kind"] == "check":
                f["value"] = bool(f.get("value"))
            elif f["kind"] == "bits":
                f["value"] = int(f.get("value", 0))
                f["pos"] = 0
        n = len(self.fields)
        while self.focus < n and self.fields[self.focus].get("disabled"):
            self.focus += 1
        if self.focus >= n:
            self.focus = 0

    # ---- values ------------------------------------------------------------------
    def values(self):
        out = {}
        for f in self.fields:
            k = f["kind"]
            if k == "text":
                out[f["id"]] = self.inputs[f["id"]].value
            elif k == "choice":
                out[f["id"]] = f["choices"][f["index"]][0]
            elif k in ("check", "bits"):
                out[f["id"]] = f["value"]
        return out

    def _apply(self, updates):
        for f in self.fields:
            if f["id"] not in updates:
                continue
            v = updates[f["id"]]
            if f["kind"] == "text":
                ti = self.inputs[f["id"]]
                ti.value, ti.caret, ti.sel_anchor = v, len(v), None
            elif f["kind"] == "choice":
                vals = [c[0] for c in f["choices"]]
                if v in vals:
                    f["index"] = vals.index(v)
            elif f["kind"] == "check":
                f["value"] = bool(v)
            elif f["kind"] == "bits":
                f["value"] = int(v)

    # ---- geometry and drawing ----------------------------------------------------
    def geom(self, scr):
        lw = max([len(f.get("label", "")) for f in self.fields] + [0])
        want = 2 * (lw + 2)
        for f in self.fields:
            if f["kind"] == "choice":
                want = max(want, lw + 4 + sum(len(c[1]) + 5 for c in f["choices"]))
        want = max(want, len(self.title) + 8, len(self.hint) + 4, 60)
        for ln in self.lines:
            want = max(want, min(len(ln) + 4, 100))
        w = max(30, min(scr.cols - 2, want))
        h = min(scr.rows - 1, len(self.lines) + len(self.fields) + 4 + (1 if self.error else 0))
        h = max(h, 5)
        if self.preview is not None:
            w = max(w, min(scr.cols - 2, 90))
            h = max(h, scr.rows - 3)
        return max(0, (scr.cols - w) // 2), max(0, (scr.rows - 1 - h) // 2), w, h, lw

    def draw(self, scr):
        app = self.app
        x, y, w, h, lw = self.geom(scr)
        scr.shadow(x, y, w, h)
        scr.box(x, y, w, h, "accent", "winBg2", "single")
        scr.fill(x + 1, y + 1, w - 2, h - 2, " ", "text", "winBg2")
        scr.text(x + 2, y, " %s " % self.title, "accent", "winBg2", 0, clip=w - 6)
        row = y + 1
        for ln in self.lines:
            if row >= y + h - 2:
                break
            scr.text(x + 2, row, ln, "text", "winBg2", 0, clip=w - 4, ellipsis=True)
            row += 1
        for i, f in enumerate(self.fields):
            if row >= y + h - 2:
                break
            foc = i == self.focus
            lab = f.get("label", "")
            dim = f.get("disabled")
            scr.text(x + 2, row, lab, "textMuted" if dim else ("accent" if foc else "textDim"),
                     "winBg2", 0, clip=lw)
            cx = x + 3 + lw
            cw = max(4, x + w - 2 - cx)
            k = f["kind"]
            if k == "text":
                ti = self.inputs[f["id"]]
                ti.x, ti.y, ti.w = cx, row, cw
                ti.draw(scr, app.palette, app, foc)
            elif k == "choice":
                cx2 = cx
                for j, (_v, text) in enumerate(f["choices"]):
                    sel = j == f["index"]
                    s = "(%s) %s" % ("•" if sel else " ", text)
                    role = "textMuted" if dim else (("accent" if foc else "text") if sel else "textDim")
                    scr.text(cx2, row, s, role, "winBg2", 0, clip=max(0, x + w - 2 - cx2))
                    cx2 += len(s) + 2
            elif k == "check":
                scr.text(cx, row, "[%s]" % ("x" if f["value"] else " "),
                         "textMuted" if dim else ("accent" if foc else "text"), "winBg2")
            elif k == "bits":
                cx2 = cx
                n = len(f["names"])
                for j, nm in enumerate(f["names"]):
                    on = bool(f["value"] >> (n - 1 - j) & 1)
                    s = "[%s] %s" % ("x" if on else " ", nm)
                    role = "selFg" if (foc and j == f["pos"]) else ("text" if on else "textDim")
                    bg = "selBg" if (foc and j == f["pos"]) else "winBg2"
                    scr.text(cx2, row, s, role, bg, 0, clip=max(0, x + w - 2 - cx2))
                    cx2 += len(s) + 2
            row += 1
        if self.preview is not None:
            plines = self.preview(self.values())
            room = max(0, y + h - 3 - row - 1)
            self.preview_top = max(0, min(self.preview_top, max(0, len(plines) - room)))
            scr.text(x + 2, row, "-" * (w - 4), "textMuted", "winBg2", 0, clip=w - 4)
            row += 1
            for text, role in plines[self.preview_top:self.preview_top + room]:
                scr.text(x + 2, row, vis(text), role, "winBg2", 0, clip=w - 4, ellipsis=True)
                row += 1
            self.preview_room = room
        if self.error:
            scr.text(x + 2, y + h - 3, vis(self.error), "danger", "winBg2", 0, clip=w - 4,
                     ellipsis=True)
        scr.text_center(x, y + h - 2, w, self.hint, "textMuted", "winBg2", 0, clip=w - 2,
                        ellipsis=True)

    # ---- keys --------------------------------------------------------------------
    def _step(self, d):
        n = len(self.fields)
        if not n:
            return
        i = self.focus
        for _ in range(n):
            i = (i + d) % n
            if not self.fields[i].get("disabled"):
                self.focus = i
                return

    def handle(self, ev):
        """One event; ``App._CONTINUE`` to go on, the values (a dict), or
        None (cancelled) to finish."""
        app = self.app
        cont = app._CONTINUE
        if isinstance(ev, tuple):
            if ev[0] == "PASTE" and self.fields:
                f = self.fields[self.focus]
                if f["kind"] == "text" and not f.get("disabled"):
                    text = "".join(c if c.isprintable() else " " for c in str(ev[1]))
                    self.inputs[f["id"]].on_paste(text, app)
            return cont
        if ev == "ENTER":
            vals = self.values()
            if self.validate is not None:
                self.error = self.validate(vals)
                if self.error:
                    return cont
            return vals
        if ev in ("ESCAPE", "CTRL_Q", "CTRL_C"):
            return None
        if self.preview is not None and ev in ("PGUP", "PGDN"):
            step = max(1, getattr(self, "preview_room", 10) - 1)
            self.preview_top = max(0, self.preview_top + (step if ev == "PGDN" else -step))
            return cont
        if not self.fields:
            return cont
        f = self.fields[self.focus]
        k = f["kind"]
        if ev in ("TAB", "DOWN"):
            self._step(1)
        elif ev in ("BACKTAB", "SHIFT_TAB", "UP"):
            self._step(-1)
        elif k == "choice" and ev in ("LEFT", "RIGHT", " "):
            f["index"] = (f["index"] + (-1 if ev == "LEFT" else 1)) % len(f["choices"])
            self.error = None
        elif k == "check" and ev == " ":
            f["value"] = not f["value"]
        elif k == "bits" and ev in ("LEFT", "RIGHT"):
            f["pos"] = (f["pos"] + (-1 if ev == "LEFT" else 1)) % len(f["names"])
        elif k == "bits" and ev == " ":
            f["value"] ^= 1 << (len(f["names"]) - 1 - f["pos"])
            self.error = None
        elif k == "text" and not f.get("disabled"):
            self.inputs[f["id"]].on_key(ev, app)
            self.error = None
        if self.on_change is not None and ev not in ("TAB", "DOWN", "UP", "BACKTAB", "SHIFT_TAB"):
            self._apply(self.on_change(f["id"], self.values()) or {})
        return cont

    def run(self):
        return self.app.modal(self.handle, self.draw)


def run_form(app, title, fields, lines=(), validate=None, hint=None, preview=None,
             on_change=None):
    """Show a ``FormDialog``; ``{id: value}`` or None. (A module-level entry
    so that tests can replace it.)"""
    return FormDialog(app, title, fields, lines, validate, hint, preview, on_change).run()
