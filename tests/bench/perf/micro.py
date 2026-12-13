"""Detailed micro table: ns per call of the screen primitives and of the
whole-buffer operations (best and median of 7 timeit repeats).

    python -m tests.bench.perf micro"""
import random
import statistics
import timeit

from . import kit as pk


def main(argv=None):
    from console_ui import screen as S
    from console_ui.app import App
    app = App(transport=pk.CountT(200, 60))
    pal = app.palette
    scr = S.Screen(200, 60)
    scr.color_mode = "truecolor"
    scr.render(pal)
    blind = S.Screen(200, 60)
    blind.begin_frame()
    role = "accent" if "accent" in pal else list(pal)[0]
    g = dict(S=S, App=App, app=app, pal=pal, scr=scr, blind=blind, role=role,
             A80="x" * 80, U80="é" * 80, W40="漢" * 40,
             cache={("a", "b", 0): "x"})

    def bench(label, stmt, ops=1):
        t = timeit.Timer(stmt, globals=g)
        n, _ = t.autorange()
        runs = t.repeat(7, max(1, n))
        per = [r / max(1, n) / ops * 1e9 for r in runs]
        print("%-52s %12.1f %12.1f" % (label, min(per), statistics.median(per)))

    print(pk.env_line())
    print("%-52s %12s %12s" % ("op", "ns best", "ns median"))
    bench("Screen.put ascii, compare mode, unchanged", "scr.put(10, 5, 'a', 'text', 'bg', 0)")
    bench("Screen.put ascii, compare mode, alternating",
          "scr.put(10, 5, 'a', 'text', 'bg', 0); scr.put(10, 5, 'b', 'text', 'bg', 0)", ops=2)
    bench("Screen.put ascii, frame (blind) mode", "blind.put(10, 5, 'a', 'text', 'bg', 0)")
    bench("Screen.put '·' (non-ascii narrow), blind", "blind.put(10, 5, '·', 'text', 'bg', 0)")
    bench("Screen.put wide '漢', blind", "blind.put(10, 5, '漢', 'text', 'bg', 0)")
    bench("Screen._put1 blind", "blind._put1(1005, 'a', 'text', 'bg', 0)")
    bench("Screen.text 80 ascii, compare, unchanged", "scr.text(5, 7, A80, 'text', 'bg')")
    bench("Screen.text 80 ascii, blind", "blind.text(5, 7, A80, 'text', 'bg')")
    bench("Screen.text 80 'é' (narrow non-ascii), blind", "blind.text(5, 7, U80, 'text', 'bg')")
    bench("Screen.text 40 wide CJK (80 cells), blind", "blind.text(5, 7, W40, 'text', 'bg')")
    bench("Screen.text 80 ascii clip=40 ellipsis, blind",
          "blind.text(5, 7, A80, 'text', 'bg', clip=40, ellipsis=True)")
    g.update(A200="".join(chr(32 + (i * 7) % 95) for i in range(200)),
             H200="".join("▀" if i % 3 else " " for i in range(200)),
             FG200=["#%06x" % (i * 1234) for i in range(200)],
             BG200=["#%06x" % (i * 4321) for i in range(200)])
    bench("Screen.cells 200 ascii, fg/bg per cell, blind, per cell",
          "blind.cells(0, 5, A200, FG200, BG200)", ops=200)
    bench("Screen.cells 200 '▀'/' ', fg/bg per cell, blind, per cell",
          "blind.cells(0, 5, H200, FG200, BG200)", ops=200)
    bench("Screen.cells 200 ascii, fg/bg per cell, compare, per cell",
          "scr.cells(0, 5, A200, FG200, BG200)", ops=200)
    bench("Screen.put x200 ascii, fg/bg per cell, blind, per cell",
          "for i in range(200): blind.put(i, 5, 'a', FG200[i], BG200[i], 0)", ops=200)
    bench("Screen.fill 200x60, compare, unchanged", "scr.fill(0, 0, 200, 60, ' ', 'text', 'bg')")
    bench("Screen.fill 200x60, compare, alternating ch",
          "scr.fill(0, 0, 200, 60, '.', 'text', 'bg'); scr.fill(0, 0, 200, 60, ' ', 'text', 'bg')",
          ops=2)
    bench("Screen.fill 200x60, blind", "blind.fill(0, 0, 200, 60, ' ', 'text', 'bg')")
    bench("Screen.box 40x12, blind", "blind.box(3, 3, 40, 12)")
    bench("Screen.box 40x12 join=True, blind", "blind.box(3, 3, 40, 12, join=True)")
    bench("resolve_color(pal, role)", "S.resolve_color(pal, role)")
    bench("resolve_color(pal, '~'+role) shaded", "S.resolve_color(pal, '~' + role)")
    bench("resolve_color(pal, '#a1b2c3') hex", "S.resolve_color(pal, '#a1b2c3')")
    bench("hex_to_rgb('#a1b2c3')", "S.hex_to_rgb('#a1b2c3')")
    bench("display_width(ascii 80)", "S.display_width(A80)")
    bench("display_width('é'*80) cached", "S.display_width(U80)")
    bench("segments('é'*80), per code point", "S.segments(U80)", ops=80)
    bench("Screen.fit ascii 80 -> 40", "S.Screen.fit(A80, 40)")
    bench("Screen.fit 'é'*80 -> 40", "S.Screen.fit(U80, 40)")
    bench("clean(ascii 80)", "S.clean(A80)")
    bench("SGR build truecolor fg+bg uncached",
          "'\\x1b[0;%s;%sm' % ('38;2;%d;%d;%d' % S.resolve_color(pal, role), "
          "'48;2;%d;%d;%d' % S.resolve_color(pal, 'bg'))")
    bench("SGR cache hit (dict.get of tuple key)", "cache.get(('a', 'b', 0))")
    bench("nearest_256 cached", "S.nearest_256((10, 20, 30))")

    # whole-buffer operations, per cell
    full = S.Screen(200, 60)
    full.color_mode = "truecolor"
    rng = random.Random(1)
    rl = [r for r in pal if isinstance(pal[r], str) and pal[r].startswith("#")][:12]
    for i in range(len(full.ch)):
        full.ch[i] = rng.choice("ab ·─")
        full.fg[i] = rng.choice(rl)
        full.bg[i] = rl[(i // 200) % 3]
    full.render(pal)

    def keyframe():
        full._prev = None
        return full.render(pal)

    def keyframe_verbose():
        full._prev = None
        full.lean = False
        try:
            return full.render(pal)
        finally:
            del full.lean

    n = 12000
    ch0, fg0, bg0, at0 = list(full.ch), list(full.fg), list(full.bg), list(full.at)
    d0 = bytearray(n)
    fg1 = list(fg0)
    for x in range(0, n, 200):
        fg1[x + 5] = "zz"
    g.update(full=full, keyframe=keyframe, keyframe_verbose=keyframe_verbose, ch0=ch0,
             fg0=fg0, fg1=fg1, bg0=bg0, at0=at0, d0=d0)
    bench("render() keyframe 200x60 random roles, per cell", "keyframe()", ops=n)
    bench("render() verbose keyframe 200x60, per cell", "keyframe_verbose()", ops=n)
    bench("render() no-change 200x60 (whole call)", "full.render(pal)")
    print("  keyframe bytes lean %d verbose %d" % (len(keyframe().encode()),
                                                   len(keyframe_verbose().encode())))
    bench("App._settle_dirty 200x60 unchanged (whole call)",
          "App._settle_dirty(full, ch0, fg0, bg0, at0, d0)")
    bench("App._settle_dirty 200x60, 1 cell per row differs",
          "App._settle_dirty(full, ch0, fg1, bg0, at0, d0)")
    bench("snapshot 4 lists + dirty (compose prologue)",
          "ch0[:] = full.ch; fg0[:] = full.fg; bg0[:] = full.bg; at0[:] = full.at; "
          "d0[:] = full._dirty")
    app._desktop_template(full)
    g["full"] = full
    bench("App._draw_desktop 200x60", "app._draw_desktop(full)")
    print("# calibration end %.2f ms" % pk.calib())
    return 0
