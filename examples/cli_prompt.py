"""
cli_prompt.py — a log-search style command line built on console_ui.prompt.

    python examples/cli_prompt.py

A small REPL with history (kept in ``~/.conui_logq_history``), completion
of commands, index names and fields, a masked token prompt, validation, a
yes / no question and a pick list. It talks to no server: the "search"
results are made up, so it runs anywhere. Commands::

    search <spl>          run a (pretend) search, e.g.  search index=main error
    indexes               list the known indexes
    set earliest=<time>   set the time range (-15m, -24h, -7d, ...)
    token                 enter the API token (masked, never echoed)
    export                pick an output format for the last result
    history               show the history;  clear  forgets it (asks first)
    help, quit            (Ctrl+D on an empty line quits too)

Keys are readline's: Up / Down walk the history, Ctrl+R searches it, Tab
completes (twice: lists the candidates), Ctrl+A / Ctrl+E / Ctrl+K / Ctrl+U /
Ctrl+W / Ctrl+Y edit. Rebind them in the config file under the app block
``logq``: ``{"apps": {"logq": {"keys": {"prompt.search": "CTRL_S"}}}}``.
"""
import os
import random
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from console_ui.prompt import History, choose, confirm, prompt  # noqa: E402

APP = "logq"
INDEXES = ["main", "_internal", "_audit", "summary", "web", "security", "os"]
FIELDS = ["host", "source", "sourcetype", "status", "uri", "clientip", "user"]
COMMANDS = ["search", "indexes", "set", "token", "export", "history", "clear",
            "help", "quit"]
SPL = ["stats", "count", "by", "table", "sort", "head", "where", "eval", "timechart",
       "earliest=", "latest="]
TIME = re.compile(r"^-?\d+[smhdw]$|^now$|^0$")


def completer(text, caret):
    """Candidates for the word before the caret: a command first, then
    ``index=<name>``, ``earliest=<time>``, field names and SPL words."""
    before = text[:caret]
    start = len(before) - len(before.split(" ")[-1])
    word = before[start:]
    if start == 0:
        return [c for c in COMMANDS if c.startswith(word)]
    if word.startswith("index="):
        return ["index=" + i for i in INDEXES if ("index=" + i).startswith(word)]
    if word.startswith("earliest="):
        return [word.split("=")[0] + "=" + t for t in ("-15m", "-1h", "-24h", "-7d")
                if (word.split("=")[0] + "=" + t).startswith(word)]
    words = ["index="] + FIELDS + SPL
    return [w for w in words if w.startswith(word)]


def check_line(text):
    """Validation: refuse what cannot run (Enter stays on the line)."""
    cmd = text.split(" ", 1)[0]
    if not text.strip():
        return None
    if cmd not in COMMANDS:
        return "unknown command %r (Tab lists them)" % cmd
    if cmd == "search" and not text[6:].strip():
        return "search needs a query, e.g. search index=main error"
    if cmd == "set":
        m = re.match(r"^set (earliest|latest)=(\S+)$", text)
        if not m or not TIME.match(m.group(2)):
            return "set earliest=<-15m|-24h|-7d|now>"
    return None


def fake_search(spl, earliest):
    rnd = random.Random(spl)
    hosts = ["web-01", "web-02", "db-01", "idx-03"]
    rows = [(rnd.choice(hosts), rnd.choice(["200", "404", "500", "302"]), rnd.randint(1, 900))
            for _ in range(rnd.randint(3, 6))]
    print("  %d events  (%s, earliest=%s)" % (sum(r[2] for r in rows), spl, earliest))
    print("  %-10s %-6s %6s" % ("host", "status", "count"))
    for r in rows:
        print("  %-10s %-6s %6d" % r)
    return rows


def main():
    hist = History(os.path.join(os.path.expanduser("~"), ".conui_%s_history" % APP))
    state = {"earliest": "-24h", "token": None, "last": None}
    print("logq - a console_ui.prompt demo (no server; results are made up). "
          "Type help.")
    while True:
        try:
            line = prompt("logq> ", history=hist, completer=completer,
                          validate=check_line, keys=APP)
        except KeyboardInterrupt:
            continue                       # Ctrl+C: a fresh line, like a shell
        except EOFError:
            break
        cmd, _sp, rest = line.strip().partition(" ")
        if not cmd:
            continue
        if cmd == "quit":
            break
        if cmd == "help":
            print(__doc__.split("Commands::", 1)[1].split("Keys are", 1)[0].rstrip())
        elif cmd == "indexes":
            print("  " + "  ".join(INDEXES))
        elif cmd == "set":
            key, _eq, val = rest.partition("=")
            state[key] = val
            print("  %s = %s" % (key, val))
        elif cmd == "token":
            try:
                tok = prompt("API token: ", mask="*",
                             validate=lambda t: None if len(t) >= 8 else "at least 8 characters")
            except (KeyboardInterrupt, EOFError):
                print("  token unchanged")
                continue
            state["token"] = tok
            print("  token set (%d characters)" % len(tok))
        elif cmd == "search":
            if state["token"] is None:
                print("  (no token: pretending anyway)")
            state["last"] = fake_search(rest, state["earliest"])
        elif cmd == "export":
            if not state["last"]:
                print("  nothing to export: run a search first")
                continue
            try:
                fmt = choose("Export as:", [("table (text)", "table"), ("CSV", "csv"),
                                            ("JSON", "json")])
            except (KeyboardInterrupt, EOFError):
                continue
            if fmt == "csv":
                print("host,status,count")
                for r in state["last"]:
                    print("%s,%s,%d" % r)
            elif fmt == "json":
                print("[" + ", ".join('{"host": "%s", "status": "%s", "count": %d}' % r
                                      for r in state["last"]) + "]")
            else:
                fake_search("(last result)", state["earliest"])
        elif cmd == "history":
            for i, e in enumerate(hist.items[-20:], 1):
                print("  %3d  %s" % (i, e))
        elif cmd == "clear":
            try:
                if confirm("Forget %d history entries?" % len(hist), default=False):
                    del hist.items[:]
                    hist.save()
                    print("  history cleared")
            except (KeyboardInterrupt, EOFError):
                pass
    print("bye")


if __name__ == "__main__":
    main()
