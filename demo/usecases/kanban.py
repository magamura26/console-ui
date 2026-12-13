"""
kanban.py: a sprint board with cards you drag between columns.

``Board`` is a widget of this module. It draws three to four columns of
cards and handles the mouse and the keys itself:

* **Mouse.** ``on_click`` picks the card under the pointer; ``on_drag``
  lifts it: a ghost with a shadow follows the pointer and a bar shows where
  it will land; ``on_release`` drops it into the column under the pointer,
  at that place. Released outside the board, the card goes back where it
  was. A double click edits the title.
* **Keys.** The arrows move the selection; Shift+arrows (or ``<`` / ``>``
  between columns and ``[`` / ``]`` inside one) move the selected card;
  Enter edits the title through ``app.input_box``; ``n`` adds a card;
  Delete removes the card after ``app.confirm``.

Each column shows its count in a ``Badge``; a column with a WIP limit turns
its badge and rule yellow at the limit and red over it.

The cards live in ``self.state``, so a remount keeps the board as it was.
"""
import time

from console_ui import BOLD, i18n, markup
from console_ui.screen import display_width
from console_ui.widgets import Badge, Button, Widget
from console_ui.widgets_layout import Flex

from ..kit.page import DemoPage
from ..kit.widgets import Backdrop, Line, focus
from ..registry import PageInfo

__all__ = ["KanbanPage", "Board", "PAGE", "CARD_H"]

#: Rows of one card: top edge, two title rows, bottom edge.
CARD_H = 4
#: Rows above the first card in a column: title row and rule.
HEAD_H = 2

#: The columns: key, WIP limit (None: no limit).
COLUMNS = (("backlog", None), ("doing", 3), ("review", 2), ("done", None))

#: The cards at the start: column, title, tag, owner, points.
CARDS = (
    ("backlog", "Rotate the TLS certificates on the edge nodes", "ops", "AN", 3),
    ("backlog", "Dark mode for the settings page", "ux", "CH", 2),
    ("backlog", "Retry uploads after a dropped connection", "feat", "BE", 5),
    ("backlog", "Document the export API", "docs", "EL", 1),
    ("backlog", "Crash when a file name holds an emoji", "bug", "DM", 3),
    ("doing", "Search results as you type", "feat", "AN", 8),
    ("doing", "Login loops on an expired session", "bug", "FA", 2),
    ("doing", "Move the nightly jobs to the new scheduler", "ops", "GR", 5),
    ("review", "Keyboard shortcuts cheat sheet", "docs", "HI", 1),
    ("review", "Drag and drop in the file list", "ux", "CH", 3),
    ("done", "Upgrade the database to version 16", "ops", "IN", 5),
    ("done", "Faster start-up: lazy imports", "feat", "JO", 3),
    ("done", "Wrong totals in the CSV export", "bug", "BE", 2),
)

#: Theme role of each tag.
TAG_ROLES = {"bug": "danger", "feat": "success", "ops": "info", "ux": "warning",
             "docs": "secondary"}
_OWNERS = ("AN", "BE", "CH", "DM", "EL", "FA", "GR", "HI", "IN", "JO")


def t(key, **kw):
    return i18n.t("demo.kanban." + key, **kw)


def _wrap2(text, width):
    """``text`` in at most two rows of ``width``; the second ends in … when
    the text goes on."""
    if width <= 0:
        return ["", ""]
    words, rows, cur = text.split(), [], ""
    for i, word in enumerate(words):
        cand = (cur + " " + word).strip()
        if display_width(cand) <= width:
            cur = cand
            continue
        rows.append(cur)
        cur = word
        if len(rows) == 1 and i < len(words):
            rest = " ".join(words[i:])
            if display_width(rest) > width:
                rest = rest[:max(0, width - 1)].rstrip() + "…"
            return [rows[0] or rest[:width], rest if rows[0] else ""]
    rows.append(cur)
    rows += [""] * (2 - len(rows))
    return [r if display_width(r) <= width else r[:max(0, width - 1)] + "…" for r in rows[:2]]


# --------------------------------------------------------------------------- #
class Board(Widget):
    """The board; see the module text. ``page.state["columns"]`` holds the
    model: ``[{"key", "wip", "cards": [card dict]}]``."""

    kind = "board"
    stretch = "both"
    min_wh = (20, HEAD_H + CARD_H)

    def __init__(self, page):
        super().__init__(0, 0, 60, 20)
        self.page = page
        self.drag = None            # {"from": (c, i), "grab": (dx, dy), "at": (lx, ly), "moved"}
        self.badges = []
        self._clicked = None        # (card id, time) of the last click

    # ---- model -----------------------------------------------------------------
    @property
    def columns(self):
        return self.page.state["columns"]

    @property
    def sel(self):
        return self.page.state["sel"]

    @sel.setter
    def sel(self, value):
        self.page.state["sel"] = value

    def selected(self):
        c, i = self.sel
        cards = self.columns[c]["cards"] if 0 <= c < len(self.columns) else []
        return cards[i] if 0 <= i < len(cards) else None

    def clamp(self):
        c, i = self.sel
        c = max(0, min(c, len(self.columns) - 1))
        n = len(self.columns[c]["cards"])
        sel = (c, max(0, min(i, n - 1)))
        if sel != self.sel:
            # sel is a property: every assignment counts as a change for
            # idle_repaint="auto", and draw() clamps on every frame
            self.sel = sel

    # ---- geometry ----------------------------------------------------------------
    def spans(self):
        """``[(x offset, width)]`` of the columns, a one-cell gap between."""
        n = len(self.columns)
        gap = 1
        room = max(0, self.w - gap * (n - 1))
        out, x = [], 0
        for k in range(n):
            cw = room // n + (1 if k < room % n else 0)
            out.append((x, cw))
            x += cw + gap
        return out

    def slots(self):
        """Cards that fit in a column below its head."""
        return max(1, (self.h - HEAD_H) // CARD_H)

    def tops(self):
        """First card shown per column: the selected card is always shown."""
        tops = self.page.state.setdefault("tops", {})
        out = []
        sc, si = self.sel
        for c, col in enumerate(self.columns):
            key = col["key"]
            top = tops.get(key, 0)
            n, vis = len(col["cards"]), self.slots()
            if c == sc:
                top = min(top, si)
                top = max(top, si - vis + 1)
            top = max(0, min(top, max(0, n - vis)))
            tops[key] = top
            out.append(top)
        return out

    def column_at(self, lx):
        """Column under board-local column ``lx`` (a gap goes to the left
        one), or None outside the board."""
        if not 0 <= lx < self.w:
            return None
        for c, (x, cw) in enumerate(self.spans()):
            if lx < x + cw + 1:
                return c
        return len(self.columns) - 1

    def card_at(self, lx, ly):
        """``(column, index)`` of the card under board-local ``(lx, ly)``."""
        c = self.column_at(lx)
        if c is None or ly < HEAD_H:
            return None
        x, cw = self.spans()[c]
        if not x <= lx < x + cw:
            return None
        k = (ly - HEAD_H) // CARD_H
        if k >= self.slots():
            return None
        i = self.tops()[c] + k
        return (c, i) if i < len(self.columns[c]["cards"]) else None

    def insert_at(self, c, ly):
        """Where a card dropped at row ``ly`` of column ``c`` goes."""
        n = len(self.columns[c]["cards"])
        k = (ly - HEAD_H + CARD_H // 2) // CARD_H
        return max(0, min(n, self.tops()[c] + k))

    # ---- moving cards --------------------------------------------------------------
    def move(self, src, dst_col, dst_idx):
        """Move the card at ``src`` to ``dst_idx`` of ``dst_col`` (an index in
        the column as it is before the move). Returns the new position."""
        sc, si = src
        cards = self.columns[sc]["cards"]
        if not 0 <= si < len(cards):
            return None
        card = cards.pop(si)
        if dst_col == sc and dst_idx > si:
            dst_idx -= 1
        dest = self.columns[dst_col]["cards"]
        dst_idx = max(0, min(dst_idx, len(dest)))
        dest.insert(dst_idx, card)
        self.sel = (dst_col, dst_idx)
        self.page.moved(card, sc, dst_col)
        return self.sel

    # ---- keys ------------------------------------------------------------------------
    def on_key(self, key, app):
        page = self.page
        self.clamp()
        c, i = self.sel
        n = len(self.columns)
        if key in ("LEFT", "RIGHT"):
            nc = max(0, min(n - 1, c + (1 if key == "RIGHT" else -1)))
            self.sel = (nc, i)
            self.clamp()
            return True
        if key in ("UP", "DOWN"):
            self.sel = (c, i + (1 if key == "DOWN" else -1))
            self.clamp()
            return True
        if key in ("HOME", "END"):
            self.sel = (c, 0 if key == "HOME" else len(self.columns[c]["cards"]) - 1)
            self.clamp()
            return True
        if self.selected() is not None:
            if key in ("SHIFT_LEFT", "SHIFT_RIGHT", "<", ">"):
                d = 1 if key in ("SHIFT_RIGHT", ">") else -1
                nc = c + d
                if 0 <= nc < n:
                    self.move((c, i), nc, min(i, len(self.columns[nc]["cards"])))
                return True
            if key in ("SHIFT_UP", "SHIFT_DOWN", "[", "]"):
                d = 1 if key in ("SHIFT_DOWN", "]") else -1
                ni = i + d
                if 0 <= ni < len(self.columns[c]["cards"]):
                    self.move((c, i), c, ni + (1 if d > 0 else 0))
                return True
            if key == "ENTER":
                page.edit(app)
                return True
            if key in ("DELETE", "BACKSPACE"):
                page.remove(app)
                return True
        if key in ("n", "N", "INSERT"):
            page.add(app)
            return True
        return False

    # ---- mouse -----------------------------------------------------------------------
    def on_click(self, app, lx, ly, btn=0):
        self.drag = None
        if btn:
            return
        hit = self.card_at(lx, ly)
        if hit is None:
            c = self.column_at(lx)
            if c is not None:
                self.sel = (c, self.sel[1])
                self.clamp()
            self._clicked = None
            return
        self.sel = hit
        card = self.selected()
        c, i = hit
        x = self.spans()[c][0]
        y = HEAD_H + (i - self.tops()[c]) * CARD_H
        self.drag = {"from": hit, "grab": (lx - x, ly - y), "at": (lx, ly), "moved": False}
        now = time.monotonic()
        last = self._clicked
        twice = (last is not None and last[0] == card["id"]
                 and now - last[1] <= getattr(app, "DOUBLE_CLICK_SECS", 0.4))
        self._clicked = None if twice else (card["id"], now)
        if twice:
            self.drag = None
            self.page.edit(app)

    def on_drag(self, app, lx, ly):
        if self.drag is None:
            return
        self.drag["at"] = (lx, ly)
        self.drag["moved"] = True
        self._clicked = None

    def on_release(self, app, lx, ly):
        drag, self.drag = self.drag, None
        if drag is None or not drag["moved"]:
            return
        inside = 0 <= lx < self.w and 0 <= ly < self.h
        if not inside:
            self.page.note(app, t("note.back"))
            return                                  # back where it was
        c = self.column_at(lx)
        self.move(drag["from"], c, self.insert_at(c, ly))

    def on_wheel(self, d, app):
        c, i = self.sel
        self.sel = (c, i + d)
        self.clamp()
        return True

    # ---- drawing -----------------------------------------------------------------------
    def wip_role(self, col):
        wip, n = col["wip"], len(col["cards"])
        if wip is None:
            return None
        return "danger" if n > wip else "warning" if n == wip else None

    def draw(self, scr, t_, app, focused):
        x, y, w, h = self.x, self.y, self.w, self.h
        if w < 1 or h < 1:
            return
        self.clamp()
        with scr.clip(x, y, w, h):
            scr.fill(x, y, w, h, " ", "text", "winBg")
            spans, tops, vis = self.spans(), self.tops(), self.slots()
            drag = self.drag if (self.drag and self.drag["moved"]) else None
            target = None
            if drag is not None:
                lx, ly = drag["at"]
                if 0 <= lx < w and 0 <= ly < h:
                    tc = self.column_at(lx)
                    target = (tc, self.insert_at(tc, ly))
            while len(self.badges) < len(self.columns):
                self.badges.append(Badge(0, 0, "  0  ", role="textDim", solid=True))
            for c, (cx, cw) in enumerate(spans):
                col = self.columns[c]
                ax = x + cx
                warn = self.wip_role(col)
                over = target is not None and target[0] == c
                scr.fill(ax, y, cw, h, " ", "text", "winBg2")
                # head: title, count badge, rule
                title = t("col." + col["key"])
                n = len(col["cards"])
                count = ("%d/%d" % (n, col["wip"])) if col["wip"] else "%d" % n
                badge = self.badges[c]
                badge.text_ = count
                badge.role = warn or ("accent" if over else "textMuted")
                bw = display_width(count) + 2
                badge.x, badge.y, badge.w = ax + cw - bw - 1, y, bw
                scr.text(ax + 1, y, title, "accent" if over else "title", "winBg2", BOLD,
                         clip=max(0, cw - bw - 3), ellipsis=True)
                if cw >= bw + 4:
                    badge.draw(scr, t_, app, False)
                rule_role = warn or ("accent" if over else "border")
                scr.hline(ax, y + 1, cw, "━" if (warn or over) else "─", rule_role, "winBg2")
                top = tops[c]
                more = (" ▲%d" % top if top > 0 else "") + (
                    " ▼%d" % (n - top - vis) if top + vis < n else "")
                if more and cw > len(more) + 4:
                    scr.text(ax + cw - len(more) - 1, y + 1, more + " ", "textDim", "winBg2")
                for k in range(vis):
                    i = top + k
                    if i >= n:
                        break
                    cy = y + HEAD_H + k * CARD_H
                    lifted = drag is not None and drag["from"] == (c, i)
                    self.draw_card(scr, ax, cy, cw, col["cards"][i],
                                   on=(c, i) == self.sel, focused=focused, ghost_slot=lifted)
                if not n and h > HEAD_H + 1:
                    scr.text(ax + 2, y + HEAD_H + 1, t("empty"), "textMuted", "winBg2",
                             clip=max(0, cw - 3), ellipsis=True)
                if over:
                    k = target[1] - top
                    if 0 <= k <= vis:
                        by = y + HEAD_H + k * CARD_H - (1 if k else 0)
                        by = max(y + HEAD_H, min(by, y + h - 1))
                        scr.hline(ax + 1, by, max(0, cw - 2), "▔" if k else "▁", "accent",
                                  "winBg2")
            if drag is not None:
                lx, ly = drag["at"]
                gx, gy = drag["grab"]
                sc, si = drag["from"]
                cw = spans[sc][1]
                card = self.columns[sc]["cards"][si] if si < len(self.columns[sc]["cards"]) \
                    else None
                if card is not None:
                    px, py = x + lx - gx, y + ly - gy
                    scr.shadow(px, py, cw, CARD_H)
                    self.draw_card(scr, px, py, cw, card, on=True, focused=True, lifted=True)

    def draw_card(self, scr, x, y, w, card, on=False, focused=False, ghost_slot=False,
                  lifted=False):
        if w < 6:
            return
        if ghost_slot:
            scr.box(x + 1, y, w - 2, CARD_H, "border", "winBg2", "single")
            scr.text_center(x + 1, y + 1, w - 2, t("ghost"), "textMuted", "winBg2",
                            clip=max(0, w - 4), ellipsis=True)
            return
        edge = "accent" if (on and focused) or lifted else ("borderFocus" if on else "border")
        bg = "winBg"
        scr.box(x, y, w, CARD_H, edge, bg, "round")
        tag = card["tag"]
        head = " #%d " % card["id"]
        scr.text(x + 2, y, head, "textDim", bg, 0, clip=max(0, w - 4))
        tx = x + 2 + display_width(head)
        if tx + len(tag) + 2 < x + w - 1:
            scr.text(tx, y, " %s " % tag, TAG_ROLES.get(tag, "text"), bg, BOLD)
        rows = _wrap2(card["title"], w - 4)
        for r, text in enumerate(rows):
            scr.text(x + 2, y + 1 + r, text, "text" if not on else "accent", bg,
                     BOLD if on else 0, clip=max(0, w - 4), ellipsis=True)
        foot = " %s · %s " % (card["who"], t("pts", n=card["pts"]))
        if display_width(foot) + 3 < w:
            scr.text(x + w - 2 - display_width(foot), y + CARD_H - 1, foot, "textMuted", bg)


# --------------------------------------------------------------------------- #
class KanbanPage(DemoPage):
    """The sprint board; see the module text."""

    title = "@demo.kanban.title"
    help = "@demo.kanban.help"
    min_size = (60, 16)

    app = None
    board = None

    def setup(self, app):
        st = self.state
        if st.get("ready"):
            return
        cols = [{"key": key, "wip": wip, "cards": []} for key, wip in COLUMNS]
        by_key = {c["key"]: c for c in cols}
        for n, (key, title, tag, who, pts) in enumerate(CARDS, 1):
            by_key[key]["cards"].append({"id": 100 + n, "title": title, "tag": tag,
                                         "who": who, "pts": pts})
        st.update(ready=True, columns=cols, sel=(1, 0), next_id=100 + len(CARDS) + 1,
                  note="", tops={})

    def content(self, app):
        self.app = app
        self.setup(app)
        self.board = Board(self)
        self.heading = Line(role="text")
        self.summary = Line(role="textDim", align="right")
        add = Button(0, 0, t("add"), variant="primary", on_activate=self.add)
        top = Flex(orientation="h", gap=2, children=[self.heading, self.summary, add],
                   sizes=[36, "1fr", "auto"])
        self.footer = Line(role="textMuted")
        self.root = Flex(orientation="v", fill=True, pad=(0, 1), gap=1,
                         children=[top, self.board, self.footer], sizes=[1, "1fr", 1])
        self.sync()
        self.root.x, self.root.y, self.root.w, self.root.h = app.page_rect()
        self.root.layout()
        return [Backdrop(), self.root]

    def enter(self, app):
        focus(app, self.board)

    # ---- what the board calls ----------------------------------------------------
    def moved(self, card, src, dst):
        if src != dst:
            cols = self.state["columns"]
            self.note(self.app, t("note.moved", id=card["id"],
                                  to=t("col." + cols[dst]["key"])))
            col = cols[dst]
            if col["wip"] is not None and len(col["cards"]) > col["wip"]:
                self.note(self.app, t("note.wip", col=t("col." + col["key"]),
                                      n=col["wip"]), "warning")
        self.sync()

    def note(self, app, text, role="info"):
        self.state["note"] = text
        self.state["note_role"] = role
        if role == "warning" and app is not None:
            app.toast(text, "warning")
        self.sync()

    def edit(self, app):
        card = self.board.selected()
        if card is None:
            return False
        text = app.input_box(t("edit.title", id=card["id"]), t("edit.prompt"),
                             value=card["title"])
        if text is None or not text.strip():
            return False
        card["title"] = text.strip()
        self.note(app, t("note.edited", id=card["id"]))
        return True

    def add(self, app):
        board = self.board
        c, _i = board.sel
        text = app.input_box(t("add.title", col=t("col." + self.state["columns"][c]["key"])),
                             t("edit.prompt"))
        if text is None or not text.strip():
            return False
        st = self.state
        card = {"id": st["next_id"], "title": text.strip(), "tag": "feat",
                "who": _OWNERS[st["next_id"] % len(_OWNERS)], "pts": 1}
        st["next_id"] += 1
        cards = st["columns"][c]["cards"]
        cards.append(card)
        board.sel = (c, len(cards) - 1)
        self.note(app, t("note.added", id=card["id"]))
        focus(app, board)
        return True

    def remove(self, app):
        board = self.board
        card = board.selected()
        if card is None:
            return False
        if not app.confirm(t("del.title"), t("del.text", id=card["id"], title=card["title"])):
            return False
        c, i = board.sel
        del self.state["columns"][c]["cards"][i]
        board.clamp()
        self.note(app, t("note.deleted", id=card["id"]))
        return True

    # ---- what the page shows ---------------------------------------------------------
    def sync(self):
        st = self.state
        cols = st["columns"]
        cards = [card for col in cols for card in col["cards"]]
        done = cols[-1]["cards"]
        pts = sum(card["pts"] for card in cards)
        done_pts = sum(card["pts"] for card in done)
        self.heading.set_text("[accent::b]%s[-]  [textDim]%s[-]" % (
            markup.escape(t("sprint")), markup.escape(t("team"))))
        self.summary.set_text(markup.escape(t("summary", n=len(cards), pts=pts,
                                              done=done_pts)))
        note = st.get("note")
        role = st.get("note_role", "info")
        keys = markup.escape(t("keys"))
        self.footer.set_text(("[%s]%s[-]   [textMuted]%s[-]" % (role, markup.escape(note), keys))
                             if note else keys)


PAGE = PageInfo("kanban", order=40, title="@demo.kanban.title", blurb="@demo.kanban.blurb",
                factory=KanbanPage, tags=("kanban", "board", "drag", "drop", "cards",
                                          "custom widget", "mouse"))
