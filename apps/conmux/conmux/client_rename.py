"""Multi-rename (F7.3, Shift+F6 is one file, Ctrl+M here is many): the
selected files renamed by a pattern, with a live preview that shows
conflicts; nothing is renamed until the dialog is confirmed, then one
``rename`` job does it (``conmux.jobops_write``).

The pattern (``plan``)::

    name mask       [N] the old name without its extension, [N2-5] its
                    characters 2 to 5 (1-based; [N3-] from 3 on, [N-3] up to
                    3), [E] the old extension (without the dot), [C] a
                    counter (start, step and width are fields), [P] the name
                    of the folder, [[] and []] a literal bracket;
                    any other text is kept as it is (default "[N]")
    extension mask  the same for the extension ("[E]"); an empty result
                    leaves the dot out
    search/replace  applied to the whole new name; plain text or, with the
                    regular-expression box, a Python regular expression with
                    \\1 and \\g<name> in the replacement
    case            of the name part and of the extension, each: keep,
                    lower, UPPER, Title, First letter

A new name is refused (shown in red, the dialog does not close) when it is
empty, holds a "/" or a NUL, is "." or "..", is over 255 bytes, is the same
as another new name, or is the name of a file that exists and is not itself
being renamed. The job checks again when it runs.

Names are data: they are drawn through ``client_forms.vis``.
"""
import posixpath
import re

from conmux import client_forms as CF
from conmux import fm_model as M

__all__ = ["plan", "multi_rename", "CASES"]

CASES = [("keep", "keep"), ("lower", "lower"), ("upper", "UPPER"), ("title", "Title"),
         ("first", "First")]
_TOKEN = re.compile(r"\[(?:(\[)|(\])|([NE])(\d*)(-?)(\d*)|(C)|(P))\]")


def split_name(name):
    """``(base, ext)``: the extension is what follows the last dot, unless
    the name starts with that dot (".bashrc" has none)."""
    i = name.rfind(".")
    if i <= 0:
        return name, ""
    return name[:i], name[i + 1:]


def _slice(text, a, dash, b):
    """``[N2-5]`` -> characters 2..5; ``[N2]`` -> character 2; ``[N-3]`` ->
    the first 3; ``[N2-]`` -> from the 2nd."""
    if not a and not dash and not b:
        return text
    if not dash:
        i = int(a) if a else 1
        return text[i - 1:i] if i >= 1 else ""
    lo = int(a) if a else 1
    hi = int(b) if b else len(text)
    return text[max(0, lo - 1):max(0, hi)]


def expand(mask, base, ext, counter, parent):
    def sub(m):
        if m.group(1):
            return "["
        if m.group(2):
            return "]"
        if m.group(3):
            src = base if m.group(3) == "N" else ext
            return _slice(src, m.group(4), m.group(5), m.group(6))
        if m.group(7):
            return counter
        return parent
    return _TOKEN.sub(sub, mask)


def _case(text, how):
    if how == "lower":
        return text.lower()
    if how == "upper":
        return text.upper()
    if how == "title":
        return " ".join(w[:1].upper() + w[1:].lower() for w in text.split(" "))
    if how == "first":
        return text[:1].upper() + text[1:].lower()
    return text


def valid_name(name):
    """None when ``name`` can be a file name, else why not."""
    if not name:
        return "empty name"
    if "/" in name or "\0" in name:
        return "a name cannot hold / or NUL"
    if name in (".", ".."):
        return "'.' and '..' are not names"
    if len(M.s2b(name)) > 255:
        return "name over 255 bytes"
    return None


def plan(names, parent_name, existing, mask="[N]", ext_mask="[E]", search="", replace="",
         regex=False, icase=False, case="keep", ext_case="keep", start=1, step=1, width=1):
    """``(rows, error)``: ``rows`` is a list ``(old, new, status)`` in the
    order of ``names``; status "same" (unchanged), "ok", "dup" (two new
    names equal), "exists" (a file of that name is there and stays),
    "invalid" (``new`` is not a name; the reason is in ``error`` of the
    row: ``(old, new, status, why)`` for those). ``error`` is a problem of
    the pattern as a whole (a bad regular expression), else None."""
    rx = None
    if search:
        try:
            rx = re.compile(search if regex else re.escape(search), re.IGNORECASE if icase else 0)
        except re.error as e:
            return [], "regular expression: %s" % e
    out = []
    n = start
    for old in names:
        base, ext = split_name(old)
        counter = ("%0*d" % (max(1, width), n))
        n += step
        nb = expand(mask, base, ext, counter, parent_name)
        ne = expand(ext_mask, base, ext, counter, parent_name)
        full = nb + ("." + ne if ne else "")
        if rx is not None:
            try:
                full = rx.sub(replace if regex else replace.replace("\\", "\\\\"), full)
            except (re.error, IndexError) as e:
                return [], "replacement: %s" % e
        if case != "keep" or ext_case != "keep":
            b2, e2 = split_name(full)
            if full.rfind(".") > 0:
                full = _case(b2, case) + "." + _case(e2, ext_case)
            else:
                full = _case(full, case)
        out.append([old, full, None, None])
    renaming = {r[0] for r in out}
    seen = {}
    for r in out:
        seen[r[1]] = seen.get(r[1], 0) + 1
    for r in out:
        old, new = r[0], r[1]
        why = valid_name(new)
        if why:
            r[2], r[3] = "invalid", why
        elif new == old:
            r[2] = "same"
        elif seen[new] > 1:
            r[2] = "dup"
        elif new in existing and new not in renaming:
            r[2] = "exists"
        else:
            r[2] = "ok"
    return [tuple(r) for r in out], None


def preview_lines(rows, error):
    if error:
        return [(error, "danger")]
    out = []
    for old, new, status, why in rows:
        text = "%s  ->  %s" % (CF.vis(old), CF.vis(new))
        if status == "same":
            out.append((text + "   (unchanged)", "textMuted"))
        elif status == "ok":
            out.append((text, "text"))
        else:
            out.append(("%s   %s" % (text, {"dup": "CONFLICT: same as another new name",
                                             "exists": "CONFLICT: a file of that name exists",
                                             "invalid": "INVALID: %s" % why}[status]),
                        "danger"))
    return out


def multi_rename(ctl):
    """Ctrl+M on a file-manager pane (Commands > Multi-rename)."""
    from conmux import client_jobs as CJ
    app = ctl.app
    lst = ctl.target()
    jobs = ctl.jobs_of(lst)                     # F7.8: the job host of the panel's host
    if app.readonly:
        app.toast("read-only: no jobs", "warning", 3)
        return
    if not jobs.available:
        app.toast("the server has no job host (no CAP_JOBS)", "warning", 3)
        return
    st = ctl.state(lst)
    src = lst.source
    if st.path is None or src is None or not hasattr(src, "names") or ctl.is_placeholder(lst):
        return
    if getattr(src, "root", None) is not None:
        app.toast("multi-rename works in a folder, not in a list of results", "warning", 3)
        return

    def got_names(names):
        if not names:
            app.toast("nothing selected", "warning", 2)
            return

        def got_existing(ok, existing):
            if not ok:
                app.toast("multi-rename: %s" % CF.vis(CJ._err(existing)), "danger", 4)
                return
            _dialog(ctl, lst, st.path, names, set(existing))
        src.names("*", got_existing)
    CJ.selection_names(ctl, lst, got_names)


def _dialog(ctl, lst, parent, names, existing):
    from conmux import client_jobs as CJ
    app = ctl.app
    jobs = ctl.jobs_of(lst)
    parent_name = posixpath.basename(M.b2s(parent).rstrip("/")) or "/"
    fields = [
        {"id": "mask", "kind": "text", "label": "Name mask:", "value": "[N]"},
        {"id": "ext_mask", "kind": "text", "label": "Extension mask:", "value": "[E]"},
        {"id": "search", "kind": "text", "label": "Search for:", "value": ""},
        {"id": "replace", "kind": "text", "label": "Replace with:", "value": ""},
        {"id": "regex", "kind": "check", "label": "Regular expression:", "value": False},
        {"id": "icase", "kind": "check", "label": "Ignore case:", "value": False},
        {"id": "case", "kind": "choice", "label": "Name case:", "value": "keep", "choices": CASES},
        {"id": "ext_case", "kind": "choice", "label": "Extension case:", "value": "keep",
         "choices": CASES},
        {"id": "start", "kind": "text", "label": "Counter start:", "value": "1"},
        {"id": "step", "kind": "text", "label": "Counter step:", "value": "1"},
        {"id": "width", "kind": "text", "label": "Counter width:", "value": "1"},
    ]

    def compute(v):
        def num(key, lo, hi):
            t = v[key].strip()
            if not t.lstrip("-").isdigit() or not lo <= int(t) <= hi:
                return None
            return int(t)
        start, step, width = num("start", 0, 10 ** 9), num("step", -10 ** 6, 10 ** 6), num("width", 1, 12)
        if start is None or step is None or width is None:
            return [], "the counter fields are numbers (width 1 to 12)"
        return plan(names, parent_name, existing, v["mask"], v["ext_mask"], v["search"],
                    v["replace"], v["regex"], v["icase"], v["case"], v["ext_case"], start, step,
                    width)

    def preview(v):
        rows, err = compute(v)
        return preview_lines(rows, err)

    def validate(v):
        rows, err = compute(v)
        if err:
            return err
        bad = sum(1 for r in rows if r[2] in ("dup", "exists", "invalid"))
        if bad:
            return "%d conflict(s): fix them first" % bad
        if not any(r[2] == "ok" for r in rows):
            return "nothing would be renamed"
        return None
    lines = ["Rename %d item(s) in %s" % (len(names), CF.vis(M.b2s(parent))),
             "[N] name  [E] extension  [C] counter  [P] folder  [N2-5] characters"]
    jobs.dialog = True
    try:
        vals = CF.run_form(app, "Multi-rename", fields, lines, validate, preview=preview)
    finally:
        jobs.dialog = False
        jobs.maybe_dialog()
    if vals is None:
        return
    rows, err = compute(vals)
    if err:
        return
    todo = [r for r in rows if r[2] == "ok"]
    base = M.b2s(parent).rstrip("/")
    spec = {"op": "rename", "sources": ["%s/%s" % (base, r[0]) for r in todo],
            "options": {"names": ["%s/%s" % (base, r[1]) for r in todo]}}
    jobs.start(spec, {"pane": ctl.pane, "parent": M.b2s(parent), "names": [r[0] for r in todo],
                      "renamed": {r[0]: r[1] for r in todo}})
