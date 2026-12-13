"""Statistics (X7.12): what the server measures, and how ``conmux stats`` and
the client's statistics overlay show it.

The server keeps counters it has anyway (bytes read and fed per pane, frames
and frame bytes, history rows per tier, the flight-recorder ring) plus one
small ring of key-to-frame samples per client; it arms no timer and does no
work between requests. ``stats`` (the server command) reads them once per
request. Rates (bytes per second, feed time per second) are differences of
two samples: the overlay asks once a second while it is open and stops when
it is closed, ``conmux stats --interval SECS`` takes two samples SECS apart;
a single sample shows averages since the pane started.

    ring = Ring()                    # per client, on the server
    ring.add(seconds)
    ring.quantiles()                 # {"n", "p50", "p99", "max"} in microseconds

    lines = format_lines(sample, prev)     # text rows, no escape sequences

Imports no UI module and nothing of the server (the command line loads it).
"""
import json
import os
import select
import sys
import time
from array import array

from conmux import control
from conmux.safe import dumps, visible, write_text

__all__ = ["Ring", "quantiles", "rss_kb", "server_extra", "format_lines", "rates",
           "human", "cli"]

#: key-to-frame samples a client's ring holds
RING = 256


class Ring(object):
    """The last ``RING`` samples (seconds) in an ``array('d')``: adding one
    is a store and an increment."""

    __slots__ = ("a", "n")

    def __init__(self, size=RING):
        self.a = array("d", bytes(8 * size))
        self.n = 0

    def add(self, seconds):
        self.a[self.n % len(self.a)] = seconds
        self.n += 1

    def quantiles(self):
        return quantiles(self.a, self.n)


def quantiles(ring, n):
    """p50 / p99 / max in microseconds of the last samples of ``ring`` (an
    ``array('d')`` used as a ring, ``n`` samples added in all)."""
    k = min(n, len(ring))
    if not k:
        return {"n": 0, "p50": 0, "p99": 0, "max": 0}
    v = sorted(ring[:k])
    return {"n": k, "p50": round(v[k // 2] * 1e6, 1),
            "p99": round(v[min(k - 1, int(k * 0.99))] * 1e6, 1), "max": round(v[-1] * 1e6, 1)}


def rss_kb(pid="self"):
    """VmRSS of a process in kB from ``/proc`` (0 when it cannot be read)."""
    try:
        with open("/proc/%s/status" % pid) as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1])
    except OSError:
        pass
    return 0


# ---- the server's half ----------------------------------------------------------------

def server_extra(srv):
    """The parts of the ``stats`` result of this module: the monotonic time
    of the sample (rates divide by the difference of two of them), the
    clients with their key-to-frame samples, the PTY host's RSS."""
    clients = []
    for c in sorted(srv.clients.values(), key=lambda c: c.id):
        if not c.hello or c.closing:
            continue
        s = c.session
        clients.append({"id": c.id, "pid": c.pid, "mode": c.mode, "readonly": c.readonly,
                        "session": s.name if s is not None else None,
                        "size": list(c.size) if c.size else None,
                        "queued": c.writer.queued,
                        "key_us": c.keylat.quantiles()})
    host_pid = getattr(srv.ps.host, "host_pid", 0) or 0
    return {"t": round(time.monotonic(), 6), "client_stats": clients,
            "host": {"pid": host_pid, "rss_kb": rss_kb(host_pid) if host_pid else 0}}


# ---- reading a sample -------------------------------------------------------------------

def human(n):
    """A byte count as ``1.5K`` / ``2.3M`` (one decimal from 1000)."""
    n = float(n)
    for unit in ("", "K", "M", "G"):
        if abs(n) < 1000 or unit == "G":
            return ("%d" % n if unit == "" else "%.1f%s" % (n, unit))
        n /= 1024.0
    return "%d" % n


def _ms(seconds):
    return "%.2f" % (seconds * 1000.0)


def _us(v):
    return "%.1f ms" % (v / 1000.0) if v >= 1000 else "%d us" % v


def rates(cur, prev):
    """Per pane id: ``{"in": bytes/s, "feed": feed ms per second, "out":
    frame bytes/s, "basis": "interval" | "average"}``. With ``prev`` (an
    earlier sample of the same server) the differences over the time
    between them; without, the totals over the pane's age."""
    out = {}
    old = {}
    dt = 0.0
    if prev is not None and "t" in cur and "t" in prev and cur["t"] > prev["t"]:
        dt = cur["t"] - prev["t"]
        old = dict((p["id"], p) for p in prev.get("panes", ()))
    for p in cur.get("panes", ()):
        o = old.get(p["id"])
        if o is not None and dt:
            r = {"in": (p["bytes"] - o["bytes"]) / dt,
                 "feed": (p.get("feed_s", 0.0) - o.get("feed_s", 0.0)) * 1000.0 / dt,
                 "out": (p.get("frame_bytes", 0) - o.get("frame_bytes", 0)) / dt,
                 "basis": "interval"}
        else:
            age = max(p.get("age", 0.0), 1e-3)
            r = {"in": p["bytes"] / age, "feed": p.get("feed_s", 0.0) * 1000.0 / age,
                 "out": p.get("frame_bytes", 0) / age, "basis": "average"}
        out[p["id"]] = r
    return out


def pane_rows(cur, prev=None):
    """One dict per pane for a table: the sample's numbers and the rates."""
    rate = rates(cur, prev)
    rings = (cur.get("recorder") or {}).get("rings", {})
    rows = []
    for p in cur.get("panes", ()):
        h = p.get("history") or {}
        sp = p.get("spill") or {}
        ring = rings.get(str(p["id"]))
        rows.append({
            "id": p["id"], "size": p.get("size"), "dead": p.get("dead"),
            "title": p.get("title", ""), "bytes": p["bytes"], "feeds": p.get("feeds", 0),
            "feed_ms_total": p.get("feed_s", 0.0) * 1000.0,
            "frames": p.get("frames", 0), "frame_bytes": p.get("frame_bytes", 0),
            "warm": h.get("warm_rows", 0), "cold": h.get("cold_rows", 0),
            "disk": sp.get("lines", 0),
            "ring_fill": ring["fill"] if ring else None,
            "rate": rate[p["id"]]})
    return rows


def format_lines(cur, prev=None, local=None):
    """The sample as text rows (no escape sequences; pane titles made
    visible). ``local``: this client's own key-to-frame samples, seconds,
    from its ack tracking (the overlay passes them)."""
    out = []
    srv = cur.get("rss_kb", 0)
    host = cur.get("host") or {}
    up = cur.get("uptime", 0)
    out.append("server pid %s   RSS %s   up %s   clients %s   sessions %s   panes %s" % (
        cur.get("pid"), human(srv * 1024), _dur(up), cur.get("clients"), cur.get("sessions"),
        len(cur.get("panes", ()))))
    if host.get("pid"):
        out.append("PTY host pid %s   RSS %s" % (host["pid"], human(host.get("rss_kb", 0) * 1024)))
    else:
        out.append("PTY host: none (panes run in the server)")
    out.append("frames %s (full %s)   frame bytes %s   passes %s   timers %s   errors %s" % (
        cur.get("frames", 0), cur.get("full_frames", 0), human(cur.get("frame_bytes", 0)),
        cur.get("passes"), cur.get("timers"), cur.get("errors", 0)))
    basis = "per second over the last %.1f s" % (cur["t"] - prev["t"]) if (
        prev is not None and "t" in cur and "t" in prev and cur["t"] > prev["t"]) \
        else "averages since each pane started"
    out.append("")
    out.append("Panes (%s)" % basis)
    out.append("%5s %9s %9s %9s %9s %8s %8s %8s %6s" % (
        "pane", "in B/s", "feed ms/s", "out B/s", "in total", "warm", "cold", "disk", "ring"))
    for r in pane_rows(cur, prev):
        ring = "-" if r["ring_fill"] is None else "%d%%" % round(r["ring_fill"] * 100)
        out.append("%5d %9s %9.2f %9s %9s %8d %8d %8d %6s%s" % (
            r["id"], human(r["rate"]["in"]), r["rate"]["feed"], human(r["rate"]["out"]),
            human(r["bytes"]), r["warm"], r["cold"], r["disk"], ring,
            "  (dead)" if r["dead"] else ""))
    out.append("      history rows: warm = memory, cold = compressed memory, disk = spill file")
    out.append("")
    out.append("Key to frame (server: INPUT read to frame cut, last samples)")
    out.append("%6s %-8s %-10s %9s %9s %9s %6s" % ("client", "mode", "session", "p50", "p99", "max", "n"))
    for c in cur.get("client_stats", ()):
        k = c.get("key_us") or {}
        out.append("%6s %-8s %-10s %9s %9s %9s %6s%s" % (
            c["id"], c.get("mode"), visible(str(c.get("session") or "-"))[:10],
            _us(k.get("p50", 0)) if k.get("n") else "-", _us(k.get("p99", 0)) if k.get("n") else "-",
            _us(k.get("max", 0)) if k.get("n") else "-", k.get("n", 0),
            "  read-only" if c.get("readonly") else ""))
    if local is not None:
        out.append("")
        if local:
            s = sorted(local)
            n = len(s)
            out.append("This client, key sent to frame received: p50 %s  p99 %s  (%d samples)" % (
                _us(s[n // 2] * 1e6), _us(s[min(n - 1, int(n * 0.99))] * 1e6), n))
        else:
            out.append("This client, key sent to frame received: no keys sent yet")
    return [visible(x) for x in out]


def _dur(secs):
    secs = int(secs)
    if secs < 60:
        return "%ds" % secs
    if secs < 3600:
        return "%dm%02ds" % (secs // 60, secs % 60)
    return "%dh%02dm" % (secs // 3600, (secs % 3600) // 60)


# ---- the command line --------------------------------------------------------------------

def cli(server, as_json, interval):
    """``conmux stats [--json] [--interval SECS]``."""
    def go(c):
        first = c.command("stats")
        prev = None
        if interval:
            # one wait on the connection's own socket: nothing arrives
            # unasked, so this is a plain timed wait
            select.select([c.sock], [], [], interval)
            prev, first = first, c.command("stats")
        if as_json:
            doc = dict(first)
            doc["rates"] = dict((str(k), v) for k, v in rates(first, prev).items())
            write_text(sys.stdout, dumps(doc) + "\n")
        else:
            write_text(sys.stdout, "\n".join(format_lines(first, prev)) + "\n")
        return 0
    return control._run(server, go)
