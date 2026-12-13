"""
web_page.py — the xterm.js page both web_share servers serve inline.

Wire protocol (both directions over one WebSocket):

* server -> browser: **binary** frames = raw terminal bytes (UTF-8 ANSI),
  written straight into xterm.js.
* browser -> server: **text** frames = keyboard / mouse / reply bytes as
  xterm.js produces them (``term.onData``); **binary** frames = JSON control
  messages, today only ``{"type": "resize", "cols": N, "rows": N}``.

The page answers OSC 11 (``ESC ] 11 ; ? ST``) itself with the xterm.js theme
background, so ``App.intro_fade`` fades in from the page colour; it also
reports resizes through the fit addon and forwards everything else as-is,
so SGR mouse, alt-screen, bracketed paste and focus events all work
unchanged.
"""

XTERM_CSS = "https://cdnjs.cloudflare.com/ajax/libs/xterm/5.3.0/xterm.min.css"
XTERM_JS = "https://cdnjs.cloudflare.com/ajax/libs/xterm/5.3.0/xterm.min.js"
FIT_JS = "https://cdnjs.cloudflare.com/ajax/libs/xterm-addon-fit/0.8.0/xterm-addon-fit.min.js"

PAGE = r"""<!doctype html>
<html><head><meta charset="utf-8"><title>conui</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="stylesheet" href="__CSS__">
<style>
  html, body { margin: 0; height: 100%; background: __BG__; }
  #term { position: absolute; inset: 0; padding: 4px; }
  #status { position: fixed; right: 8px; bottom: 4px; font: 12px monospace; color: #888; }
</style></head>
<body><div id="term"></div><div id="status"></div>
<script src="__JS__"></script>
<script src="__FIT__"></script>
<script>
(function () {
  var BG = "__BG__", MIN_COLS = __MIN_COLS__, MIN_ROWS = __MIN_ROWS__;
  var term = new Terminal({
    allowProposedApi: true, cursorBlink: false, scrollback: 0,
    fontFamily: "Menlo, Consolas, 'DejaVu Sans Mono', monospace", fontSize: 15,
    theme: { background: BG, foreground: "#d0d0d0" }
  });
  var fit = new FitAddon.FitAddon();
  term.loadAddon(fit);
  term.open(document.getElementById("term"));
  var status = document.getElementById("status");
  var proto = location.protocol === "https:" ? "wss://" : "ws://";
  var ws = new WebSocket(proto + location.host + "/ws");
  ws.binaryType = "arraybuffer";
  var open = false;

  function hex4(c) { return (c * 257).toString(16).padStart(4, "0"); }
  function bgReply() {
    var m = /^#?([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})$/i.exec(BG);
    if (!m) return "\x1b]11;rgb:0000/0000/0000\x1b\\";
    return "\x1b]11;rgb:" + hex4(parseInt(m[1], 16)) + "/" + hex4(parseInt(m[2], 16)) +
           "/" + hex4(parseInt(m[3], 16)) + "\x1b\\";
  }
  // OSC 11 query from the app: answer with the page background.
  term.parser.registerOscHandler(11, function (data) {
    if (data === "?" && open) ws.send(bgReply());
    return true;
  });
  // OSC 2 (title) and 52 (clipboard) are honoured locally.
  term.parser.registerOscHandler(2, function (data) { document.title = data; return true; });
  term.parser.registerOscHandler(52, function (data) {
    var i = data.indexOf(";");
    if (i < 0 || !navigator.clipboard) return true;
    try { navigator.clipboard.writeText(atob(data.slice(i + 1))); } catch (e) {}
    return true;
  });

  function sendResize() {
    fit.fit();
    var cols = Math.max(term.cols, MIN_COLS), rows = Math.max(term.rows, MIN_ROWS);
    if (cols !== term.cols || rows !== term.rows) term.resize(cols, rows);
    if (open) ws.send(new TextEncoder().encode(JSON.stringify({type: "resize", cols: cols, rows: rows})));
    status.textContent = cols + "x" + rows;
  }
  ws.onopen = function () { open = true; sendResize(); term.focus(); };
  ws.onmessage = function (ev) {
    if (ev.data instanceof ArrayBuffer) term.write(new Uint8Array(ev.data));
    else term.write(ev.data);
  };
  ws.onclose = function () { open = false; status.textContent = "disconnected"; };
  term.onData(function (d) { if (open) ws.send(d); });
  term.onBinary(function (d) { if (open) ws.send(d); });
  window.addEventListener("resize", sendResize);
  sendResize();
})();
</script></body></html>
"""


def render(bg="#101014", min_cols=80, min_rows=24):
    """The page with the background colour and size floors filled in."""
    return (PAGE.replace("__CSS__", XTERM_CSS).replace("__JS__", XTERM_JS)
            .replace("__FIT__", FIT_JS).replace("__BG__", bg)
            .replace("__MIN_COLS__", str(int(min_cols)))
            .replace("__MIN_ROWS__", str(int(min_rows))))


def http_page(bg="#101014", min_cols=80, min_rows=24):
    """A complete HTTP/1.1 200 response carrying the page."""
    body = render(bg, min_cols, min_rows).encode("utf-8")
    head = ("HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\n"
            "Content-Length: %d\r\nConnection: close\r\n\r\n" % len(body))
    return head.encode("ascii") + body
