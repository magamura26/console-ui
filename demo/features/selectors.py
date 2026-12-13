"""
selectors.py: every selection widget, all feeding one sentence.

The page configures a made-up server order. Server: ``Segmented`` (size),
``RadioGroup`` (region), ``Select`` (system), ``Checkbox`` (IPv6),
``Toggle`` (auto-renew), ``ListBox`` (billing). Software: a
``SearchInput`` filtering a ``HighlightListBox`` of images by fuzzy match
(the letters in order, gaps allowed; the matched letters are marked) and a
``CheckList`` of add-ons. Network: a lazy ``Tree`` (a branch is read the
first time it opens; the caption counts what was read) and a
``CheckTable`` of firewall rules.

The box at the bottom is one sentence built from every current selection,
recomposed at each tick: ``Checkbox``, ``RadioGroup``, ``Toggle`` and
``Select`` have no change callback, so the page reads them all there.
The selections live in ``self.state`` and survive a remount.
"""
import string

from console_ui import BOLD, i18n
from console_ui.screen import display_width
from console_ui.widgets import Checkbox, CheckTable, Label, ListBox, RadioGroup, Select, Toggle
from console_ui.widgets import Widget
from console_ui.widgets_data import Tree
from console_ui.widgets_ext import HighlightListBox, SearchInput
from console_ui.widgets_input import CheckList
from console_ui.widgets_layout import Flex, Grid, Segmented

from demo.kit.page import DemoPage
from demo.kit.widgets import Backdrop, Line
from demo.registry import PageInfo

__all__ = ["SelectorsPage", "Sentence", "fuzzy", "PAGE"]

SIZES = ("S", "M", "L", "XL")
REGIONS = ("Frankfurt", "Virginia", "Tokyo", "São Paulo")
SYSTEMS = ("Debian 12", "Ubuntu 24.04", "Alpine 3.20", "FreeBSD 14")
IMAGES = ("nginx", "postgres", "redis", "mariadb", "grafana", "prometheus", "node-exporter",
          "traefik", "keycloak", "gitea", "minio", "rabbitmq", "elasticsearch", "memcached",
          "haproxy", "wordpress")
#: The network tree: VPC -> subnets -> hosts.
NETWORK = (
    ("vpc-main", "10.0.0.0/16", (
        ("public", "10.0.1.0/24", (("web-1", "10.0.1.10"), ("web-2", "10.0.1.11"))),
        ("private", "10.0.2.0/24", (("app-1", "10.0.2.20"), ("app-2", "10.0.2.21"),
                                    ("queue", "10.0.2.30"))),
        ("data", "10.0.3.0/24", (("db-1", "10.0.3.40"), ("db-2", "10.0.3.41"))))),
    ("vpc-lab", "10.9.0.0/16", (
        ("lab-a", "10.9.1.0/24", (("ci", "10.9.1.5"),)),
        ("lab-b", "10.9.2.0/24", (("scratch", "10.9.2.7"),)))))
RULES = ((22, "tcp", "ssh"), (80, "tcp", "http"), (443, "tcp", "https"),
         (5432, "tcp", "postgres"), (51820, "udp", "wireguard"))

DEFAULTS = {"size": 2, "region": 0, "system": 0, "ipv6": True, "renew": False, "billing": 1,
            "query": "", "image": "postgres", "addons": [0, 1], "subnet": "public",
            "ports": [22, 443]}


def fuzzy(query, text):
    """Indices in ``text`` of the letters of ``query``, in order and case
    ignored (gaps allowed), or None when they are not all there. An empty
    query matches with no letters marked."""
    at, out = 0, []
    low = text.lower()
    for ch in query.lower():
        if ch == " ":
            continue
        at = low.find(ch, at)
        if at < 0:
            return None
        out.append(at)
        at += 1
    return out


class Node:
    """A tree node: a VPC, a subnet or a host. Opaque to ``Tree``."""

    def __init__(self, kind, name, addr, kids=(), parent=None):
        self.kind, self.name, self.addr = kind, name, addr
        self.kids, self.parent = kids, parent

    def label(self):
        return "%s  %s" % (self.name, self.addr)


class Sentence(Widget):
    """A box of word-wrapped, styled text: ``chunks`` is ``[(text, role)]``
    with role None for plain words. Too long for the box: the last row ends
    in ``…``."""

    stretch = "both"
    min_wh = (6, 3)

    def __init__(self, title=""):
        super().__init__(0, 0, 40, 5, focusable=False)
        self.title = title
        self.chunks = []

    def words(self):
        """``[(word, role)]`` with the spaces kept on the word before them."""
        out = []
        for text, role in self.chunks:
            for part in text.replace("\n", " ").split(" "):
                out.append((part, role))
                out.append((" ", None))
            if out and out[-1][0] == " ":
                out.pop()
        return out

    def rows(self, width):
        rows, cur, used = [], [], 0
        for word, role in self.words():
            ww = display_width(word)
            if word == " ":
                if cur and used + 1 <= width:
                    cur.append((word, role))
                    used += 1
                continue
            if used + ww > width and cur:
                while cur and cur[-1][0] == " ":
                    cur.pop()
                rows.append(cur)
                cur, used = [], 0
            cur.append((word, role))
            used += ww
        if cur:
            rows.append(cur)
        return rows

    def plain(self):
        return "".join(text for text, _role in self.chunks)

    def draw(self, scr, t, app, focused):
        self.draw_frame(scr, self.title)
        dx, dy, cw, ch = self.frame_inset()
        x0, y0 = self.x + dx + 1, self.y + dy
        width = max(1, cw - 2)
        rows = self.rows(width)
        for r, row in enumerate(rows[:ch]):
            x = x0
            last = r == ch - 1 and len(rows) > ch
            for word, role in row:
                fg = role or "text"
                scr.text(x, y0 + r, word, fg, "winBg", BOLD if role else 0,
                         clip=max(0, x0 + width - x))
                x += display_width(word)
            if last:
                scr.put(min(x, x0 + width - 1), y0 + r, "…", "textDim", "winBg")


class SelectorsPage(DemoPage):
    """The selection widgets; see the module text."""

    title = "@demo.selectors.title"
    help = "@demo.selectors.help"
    min_size = (76, 20)
    tick_interval = 0.1

    app = None
    w = None
    sentence = tree_note = None

    def setting(self, key):
        value = self.state.get(key)
        if value is None and key not in self.state:
            value = DEFAULTS[key]
            self.state[key] = list(value) if isinstance(value, list) else value
        return self.state[key]

    # ---- the page -----------------------------------------------------------
    def content(self, app):
        self.app = app
        t = i18n.t
        s = self.setting
        w = self.w = {}
        w["size"] = Segmented(0, 0, list(SIZES), s("size"))
        w["region"] = RadioGroup(0, 0, list(REGIONS), s("region"))
        w["system"] = Select(0, 0, list(SYSTEMS), s("system"), w=18)
        w["ipv6"] = Checkbox(0, 0, t("demo.selectors.ipv6"), checked=s("ipv6"))
        w["renew"] = Toggle(0, 0, on=s("renew"))
        bills = [t("demo.selectors.bill.hourly"), t("demo.selectors.bill.monthly"),
                 t("demo.selectors.bill.yearly")]
        w["billing"] = ListBox(0, 0, bills, s("billing"), w=18, h=5)
        w["query"] = SearchInput(0, 0, w=20, value=s("query"),
                                 placeholder=t("demo.selectors.search.hint"),
                                 on_change=lambda value, app: self.refilter())
        w["image"] = HighlightListBox(0, 0, [], w=20, h=6, render=self.render_image)
        w["addons"] = CheckList(0, 0, [t("demo.selectors.addon.backups"),
                                       t("demo.selectors.addon.monitoring"),
                                       t("demo.selectors.addon.ip"),
                                       t("demo.selectors.addon.ddos"),
                                       t("demo.selectors.addon.private")],
                                checked=set(s("addons")))
        self.loaded = 0
        self.roots = [Node("vpc", name, cidr, subnets) for name, cidr, subnets in NETWORK]
        w["subnet"] = Tree(0, 0, 20, 6, roots=self.roots, children=self.children_of,
                           label=Node.label)
        w["ports"] = CheckTable(0, 0, [{"title": t("demo.selectors.col.port"), "w": 6,
                                        "align": "right"},
                                       {"title": t("demo.selectors.col.proto"), "w": 6},
                                       {"title": t("demo.selectors.col.service"), "w": 10}],
                                [list(r) for r in RULES], w=30, h=8, header="border")
        for row in w["ports"].rows:
            if row[0] in s("ports"):
                w["ports"]._set_check(row, True)
        for key, widget in w.items():
            widget.tooltip = t("demo.selectors.tip." + key)
        self.refilter(keep=s("image"))
        self.pick(s("subnet"))

        def row(key, widget, size="auto"):
            return Flex(children=[Label(0, 0, t("demo.selectors.lab." + key), role="textDim"),
                                  widget], sizes=[9, "1fr"], gap=1), size

        rows = [row("size", w["size"]), row("region", w["region"]),
                row("system", w["system"]), row("network", w["ipv6"]),
                row("renew", w["renew"]), row("billing", w["billing"], "1fr")]
        server = Flex(orientation="v", frame="box", title=t("demo.selectors.group.server"),
                      pad=(0, 1), children=[r for r, _s in rows], sizes=[s_ for _r, s_ in rows])
        software = Flex(orientation="v", frame="box", title=t("demo.selectors.group.software"),
                        pad=(0, 1), children=[w["query"], w["image"], w["addons"]],
                        sizes=[1, "1fr", "auto"])
        self.tree_note = Line(role="textDim")
        network = Flex(orientation="v", frame="box", title=t("demo.selectors.group.network"),
                       pad=(0, 1), children=[self.tree_note, w["subnet"], w["ports"]],
                       sizes=[1, "1fr", "auto"])
        self.sentence = Sentence(t("demo.selectors.order"))
        self.compose()
        root = Grid(fill=True, pad=(0, 1), gap=(0, 1), columns=[32, "1fr", "1fr"],
                    rows=["1fr", 5], children=[server, software, network, self.sentence],
                    cells=[[0, 0], [0, 1], [0, 2], [1, 0, 1, 3]],
                    variants=[(118, 0, {"columns": [36, "1fr", "1fr"]}),
                              (118, 34, {"columns": [36, "1fr", "1fr"], "rows": ["1fr", 6]})])
        return [Backdrop(), root]

    # ---- the image list -----------------------------------------------------
    def render_image(self, item):
        """HighlightListBox ``render``: the letters the query matched marked."""
        hits = set(fuzzy(self.w["query"].value, item) or ())
        out, run, role = [], "", None
        for i, ch in enumerate(item):
            want = "hotkey" if i in hits else None
            if want != role and run:
                out.append((run, role))
                run = ""
            run += ch
            role = want
        if run:
            out.append((run, role))
        return out

    def refilter(self, keep=None):
        """Show the images the query matches, best first (fewest gaps, then
        earliest), keeping the highlight on the same image when it stays."""
        box = self.w["image"]
        query = self.w["query"].value
        if keep is None and box.items:
            keep = box.items[box.sel] if 0 <= box.sel < len(box.items) else None
        scored = []
        for n, name in enumerate(IMAGES):
            hits = fuzzy(query, name)
            if hits is not None:
                spread = (hits[-1] - hits[0]) if hits else 0
                scored.append((spread, hits[0] if hits else 0, n, name))
        box.items = [name for *_k, name in sorted(scored)]
        box.sel = box.items.index(keep) if keep in box.items else 0
        box.top = 0

    # ---- the tree -----------------------------------------------------------
    def children_of(self, node):
        """Tree ``children``: called once per node, the first time it opens."""
        self.loaded += 1
        kind = {"vpc": "subnet", "subnet": "host"}.get(node.kind)
        return [Node(kind, kid[0], kid[1], kid[2] if len(kid) > 2 else (), node)
                for kid in (node.kids or ())]

    @staticmethod
    def path_to(name):
        """Names from the VPC down to the node called ``name``, or []."""
        for vpc, _cidr, subnets in NETWORK:
            if vpc == name:
                return [vpc]
            for sub, _addr, hosts in subnets:
                if sub == name:
                    return [vpc, sub]
                for host, _ip in hosts:
                    if host == name:
                        return [vpc, sub, host]
        return []

    def pick(self, name):
        """Open the branches down to the node called ``name`` and select it."""
        tree = self.w["subnet"]
        path = self.path_to(name)
        for step in path[:-1]:
            for node, _depth, _mark in tree.rows():
                if node.name == step:
                    tree.expand(node)
                    break
        for i, (node, _depth, _mark) in enumerate(tree.rows()):
            if path and node.name == path[-1]:
                tree.sel = i
                return True
        return False

    # ---- reading the widgets ------------------------------------------------
    def read(self):
        w = self.w
        image = w["image"]
        node = w["subnet"].selected()
        return {"size": w["size"].sel, "region": w["region"].sel, "system": w["system"].sel,
                "ipv6": bool(w["ipv6"].checked), "renew": bool(w["renew"].on),
                "billing": w["billing"].sel, "query": w["query"].value,
                "image": image.items[image.sel] if 0 <= image.sel < len(image.items) else "",
                "addons": sorted(w["addons"].checked),
                "subnet": node.name if node is not None else "",
                "ports": [row[0] for row in w["ports"].values()]}

    def compose(self):
        """The sentence from every selection, as chunks for ``Sentence``."""
        t = i18n.t
        w = self.w
        v = self.read()
        node = w["subnet"].selected()
        on, off = t("demo.selectors.on"), t("demo.selectors.off")
        addons = w["addons"].values()
        rules = w["ports"].values()
        if node is None:
            net = t("demo.selectors.none")
        elif node.kind == "host":
            net = t("demo.selectors.host", name=node.name, addr=node.addr,
                    subnet=node.parent.name)
        elif node.kind == "subnet":
            net = t("demo.selectors.subnet", name=node.name, cidr=node.addr)
        else:
            net = t("demo.selectors.vpc", name=node.name)
        values = {
            "size": SIZES[v["size"]], "region": REGIONS[v["region"]],
            "system": SYSTEMS[v["system"]],
            "image": v["image"] or t("demo.selectors.noimage"),
            "billing": w["billing"].items[v["billing"]].lower(),
            "addons": t("demo.selectors.and").join(addons) if addons else t("demo.selectors.none"),
            "ipv6": on if v["ipv6"] else off, "renew": on if v["renew"] else off,
            "network": net,
            "ports": ", ".join("%s/%s" % (r[0], r[1]) for r in rules)
                     if rules else t("demo.selectors.none")}
        chunks = []
        for literal, field, _spec, _conv in string.Formatter().parse(t("demo.selectors.sentence")):
            if literal:
                chunks.append((literal, None))
            if field:
                chunks.append((values.get(field, field), "accent"))
        self.sentence.chunks = chunks
        self.tree_note.set_text(i18n.plural("demo.selectors.tree.note", self.loaded))
        return v

    def tick(self, app, now):
        if self.w is None:
            return
        v = self.compose()
        for key, value in v.items():
            self.state[key] = value
        # compose() assigns the sentence and the note: a new text is a
        # widget write, which repaints by itself.
        return False


PAGE = PageInfo("selectors", order=40, title="@demo.selectors.title",
                blurb="@demo.selectors.blurb", factory=SelectorsPage,
                tags=("checkbox", "radio", "toggle", "select", "checklist", "listbox",
                      "fuzzy", "search", "segmented", "tree", "lazy", "checktable"))
