"""
Goldens of the emulator's conformance corpus (conmux plan U3.7).

    python3 tests/vt_corpus/make_golden.py            write NAME.golden.json
    python3 tests/vt_corpus/make_golden.py --show X   print the screens of X

Each ``NAME.raw`` (recorded by record.sh at 100x30) has a golden with the
grid at its checkpoints: just before the program leaves the alternate
screen for the last time (what the user was looking at), and at the end.
A golden holds the text of every row, the style runs of every row and the
cursor; ``tests/test_conui_vt_corpus.py`` compares. The goldens were made by
the emulator and then checked: read by eye, and the text, the cursor and
the number of history lines compared with tmux 3.2a fed the same bytes, at
94 cut points over the ten streams (2026-12-11, all equal).
"""
import glob
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(HERE)))

COLS, ROWS = 100, 30


def names():
    return sorted(os.path.basename(f)[:-4] for f in glob.glob(os.path.join(HERE, "*.raw")))


def raw(name):
    with open(os.path.join(HERE, name + ".raw"), "rb") as f:
        return f.read()


def checkpoints(data):
    """Byte offsets at which the grid is pinned."""
    cuts = [len(data)]
    c = data.rfind(b"\x1b[?1049l")
    if c > 0:
        cuts.insert(0, c)
    return cuts


def _colour(c):
    if not c:
        return "-"
    if c & 0x02000000:
        return "#%06x" % (c & 0xffffff)
    return "i%d" % (c & 0xff)


def grid_of(v, at):
    """The pinned view of a pane: plain data, the same on every platform."""
    cols = v.cols
    styles = []
    for r in v._rows:
        runs = []
        for sid in r[1][:cols]:
            fg, bg, at_, ul, link = v.styles[sid]
            key = [_colour(fg), _colour(bg), at_]
            if ul or link:
                key += [_colour(ul), v.links[link]]
            if runs and runs[-1][1:] == key:
                runs[-1][0] += 1
            else:
                runs.append([1] + key)
        if runs and runs[-1][1:] == ["-", "-", 0]:
            runs.pop()
        styles.append(runs)
    return {
        "at": at, "size": [v.cols, v.rows], "cursor": list(v.cursor()),
        "alt": v.modes.alt_screen, "top": v.top, "title": v.title,
        "lines": [t.rstrip(" ") for t in v.text()],
        "styles": styles,
    }


def golden_path(name):
    return os.path.join(HERE, name + ".golden.json")


def make(name):
    from console_ui.vt import Vt
    data = raw(name)
    out = []
    for cut in checkpoints(data):
        v = Vt(COLS, ROWS)
        v.feed(data[:cut])
        out.append(grid_of(v, cut))
    return out


def dump(grids):
    # one row per line: the file is read by eye and diffed
    parts = []
    for g in grids:
        head = dict((k, g[k]) for k in ("at", "size", "cursor", "alt", "top", "title"))
        body = ['  "lines": [\n' + ",\n".join(
            "    " + json.dumps(t, ensure_ascii=False) for t in g["lines"]) + "\n  ]",
            '  "styles": [\n' + ",\n".join(
                "    " + json.dumps(r, ensure_ascii=False) for r in g["styles"]) + "\n  ]"]
        parts.append("{\n  " + json.dumps(head, ensure_ascii=False)[1:-1] + ",\n"
                     + ",\n".join(body) + "\n}")
    return "[\n" + ",\n".join(parts) + "\n]\n"


def main(argv):
    if argv[:1] == ["--show"]:
        for g in make(argv[1]):
            print("---- %s at %d, cursor %r, top %d" % (argv[1], g["at"], g["cursor"], g["top"]))
            for t in g["lines"]:
                print("|" + t)
        return
    for name in names():
        text = dump(make(name))
        with open(golden_path(name), "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        print("%-10s %d checkpoints, %d bytes" % (name, len(json.loads(text)), len(text)))


if __name__ == "__main__":
    main(sys.argv[1:])
