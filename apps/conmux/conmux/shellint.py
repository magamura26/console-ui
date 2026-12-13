"""Shell integration (X7.4): OSC 133 prompt marks and OSC 7 directories.

A shell that emits the marks lets conmux jump between prompts, select a
command's output and show the exit code and duration of the last command
on the pane's border. ``conmux shell-init bash|zsh`` prints the snippet a
user sources; conmux never edits an rc file. A pane whose shell sends no
marks has no ``ShellState`` and everything here answers "no marks".

The marks are the emulator's (``Vt.marks``: ``(absolute line, kind,
argument)``, kinds ``A`` prompt starts, ``B`` the command line starts, ``C``
its output starts, ``D`` it ended, the argument of D is the exit status).
The emulator keeps no time: ``ShellState.update`` notes the time of the
read in which a new mark appeared, so a duration is the time between the
reads that carried C and D (the shell runs the command in between).

Standard library only.
"""
import time

__all__ = ["SNIPPETS", "snippet", "print_snippet", "ShellState", "prompt_before", "prompt_after",
           "command_range", "status_of"]

BASH = r'''# conmux shell integration for bash: prompt marks (OSC 133) and the working
# directory (OSC 7). Source it from ~/.bashrc, after PS1 is set:
#     eval "$(conmux shell-init bash)"
# It does nothing outside a conmux pane (CONMUX unset) and runs once.
if [ -n "${BASH_VERSION-}" ] && [ -n "${CONMUX-}" ] && [ -z "${__conmux_si-}" ]; then
  __conmux_si=1
  __conmux_first=1
  __conmux_precmd() {
    local s=$?
    if [ -z "$__conmux_first" ]; then printf '\033]133;D;%s\007' "$s"; fi
    __conmux_first=
    local p=${PWD//%/%25}; p=${p// /%20}; p=${p//#/%23}; p=${p//\?/%3F}
    printf '\033]7;file://%s%s\007' "${HOSTNAME:-localhost}" "$p"
    return "$s"
  }
  PROMPT_COMMAND="__conmux_precmd${PROMPT_COMMAND:+;$PROMPT_COMMAND}"
  PS0="${PS0-}"$'\033]133;C\007'
  PS1=$'\\[\\033]133;A\\007\\]'"${PS1-}"$'\\[\\033]133;B\\007\\]'
fi
'''

ZSH = r'''# conmux shell integration for zsh: prompt marks (OSC 133) and the working
# directory (OSC 7). Source it from ~/.zshrc:
#     eval "$(conmux shell-init zsh)"
# It does nothing outside a conmux pane (CONMUX unset) and runs once.
if [[ -n "${ZSH_VERSION-}" && -n "${CONMUX-}" && -z "${__conmux_si-}" ]]; then
  __conmux_si=1
  __conmux_first=1
  autoload -Uz add-zsh-hook
  __conmux_precmd() {
    local s=$?
    [[ -z "$__conmux_first" ]] && print -rn -- $'\e]133;D;'"$s"$'\a'
    __conmux_first=
    local p=${PWD//\%/%25}; p=${p// /%20}; p=${p//\#/%23}; p=${p//\?/%3F}
    print -rn -- $'\e]7;file://'"${HOST:-localhost}${p}"$'\a'
    print -rn -- $'\e]133;A\a'
  }
  __conmux_preexec() { print -rn -- $'\e]133;C\a' }
  add-zsh-hook precmd __conmux_precmd
  add-zsh-hook preexec __conmux_preexec
  PS1="${PS1}%{"$'\e]133;B\a'"%}"
fi
'''

SNIPPETS = {"bash": BASH, "zsh": ZSH}


def snippet(shell):
    """The text to source for ``shell`` (``bash`` or ``zsh``); ValueError
    for another."""
    try:
        return SNIPPETS[shell]
    except KeyError:
        raise ValueError("no shell integration for %r (bash and zsh)" % (shell,))


def print_snippet(shell):
    """``conmux shell-init SHELL``: print the snippet to stdout (nothing is
    written anywhere); returns the exit status."""
    import sys
    try:
        sys.stdout.write(snippet(shell))
    except ValueError as e:
        sys.stderr.write("conmux: %s\n" % e)
        return 1
    sys.stdout.flush()
    return 0


def status_of(mark):
    """The exit status in a D mark ``(line, "D", argument)``, or None."""
    arg = mark[2] if len(mark) > 2 else None
    if arg in (None, ""):
        return None
    try:
        return int(str(arg).split(";")[0])
    except ValueError:
        return None


class ShellState(object):
    """What the server knows about the commands of one pane, from its marks.

    ``update(vt, now)`` looks at the marks that arrived since the last call
    and returns the events they make: ``("C", now)`` a command started,
    ``("D", now, status, secs)`` it ended (``secs``: None when the start was
    not seen). ``last`` is the last finished command: ``{"status", "secs",
    "line0", "line1"}`` (lines of its output); ``running`` is the time of
    the C mark of a command that has not ended, else None.
    """

    __slots__ = ("seen", "running", "last", "finished", "marks")

    def __init__(self):
        self.seen = None            # the last mark processed (identity)
        self.running = None
        self.last = None
        self.finished = 0
        self.marks = 0              # marks processed

    def update(self, vt, now=None):
        marks = vt.marks
        if not marks or marks[-1] is self.seen:
            return ()
        now = time.monotonic() if now is None else now
        i = len(marks)
        last = self.seen
        while i > 0 and marks[i - 1] is not last:
            i -= 1
        new = marks[i:]
        self.seen = marks[-1]
        out = []
        for m in new:
            self.marks += 1
            kind = m[1]
            if kind == "C":
                self.running = now
                out.append(("C", now))
            elif kind == "D" and self.running is not None:
                secs = now - self.running
                self.running = None
                self.finished += 1
                self.last = {"status": status_of(m), "secs": secs}
                out.append(("D", now, self.last["status"], secs))
        return out


# ---- questions over the marks (pure) -----------------------------------------------------
def prompt_before(marks, line):
    """The line of the last prompt (A mark) strictly before ``line``, or None."""
    best = None
    for m in marks:
        if m[1] == "A" and m[0] < line and (best is None or m[0] > best):
            best = m[0]
    return best


def prompt_after(marks, line):
    """The line of the first prompt strictly after ``line``, or None."""
    best = None
    for m in marks:
        if m[1] == "A" and m[0] > line and (best is None or m[0] < best):
            best = m[0]
    return best


def _groups(marks):
    """The marks cut into prompt cycles, in the order they arrived: a cycle
    starts at an ``A`` mark and holds what follows up to the next ``A``
    (its B, C and D: a shell emits the D of a command just before the A of
    the next prompt, so each D lands in its own cycle). Marks before the
    first A belong to no cycle. Each entry is ``(index in marks, mark)``.
    Positions are by order, never by line: an empty output puts C, D and
    the next A on one line."""
    out = []
    for i, m in enumerate(marks):
        if m[1] == "A":
            out.append([(i, m)])
        elif out:
            out[-1].append((i, m))
    return out


def command_range(marks, line, end_line):
    """The command whose prompt cycle holds ``line``: the last prompt at or
    before it up to the next one. A prompt cycle with no C mark (a prompt
    waiting for a command) stands for the command before it. Returns
    ``{"prompt", "c_line", "d", "status", "running"}``: the line of its C
    mark, the index in ``marks`` of its D mark (None while it runs) and the
    exit status. The lines of a finished command's output are cut by
    ``conmux.scriptsrv.output_range`` from that index (the one place that
    knows where the output ends, also behind ``capture-pane
    --last-output``); a running one lasts to ``end_line``. None when
    ``line`` is above every prompt or no command with output is there."""
    groups = _groups(marks)
    k = None
    for i, g in enumerate(groups):
        if g[0][1][0] <= line:
            k = i
    while k is not None and k >= 0:
        r = _cycle(groups[k])
        if r is not None:
            return r
        k -= 1
    return None


def _cycle(group):
    c = d = None
    for i, m in group[1:]:
        if m[1] == "C" and c is None:
            c = m
        elif m[1] == "D" and c is not None and d is None:
            d = (i, m)
    if c is None:
        return None
    return {"prompt": group[0][1][0], "c_line": c[0], "d": d[0] if d else None,
            "status": status_of(d[1]) if d else None, "running": d is None}
