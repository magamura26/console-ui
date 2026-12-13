"""X7.1 with F3: a file-manager pane may float; its own key table keeps working
there and the prefix key still reaches the registry; the pane sinks back."""
import unittest

from tests import support
from tests.fake_server import compose, row_text
from tests.support import LINUX

if LINUX:
    from conmux import proto as P
    from conmux.client_x7c import CLIENT_CAPS
    from tests.multi_support import MultiTest
else:
    MultiTest = unittest.TestCase


@unittest.skipUnless(LINUX, "Linux only")
class FmFloat(MultiTest):
    name = "ff"

    def test_a_file_manager_pane_floats_and_sinks(self):
        from console_ui.transport import PipeTransport
        from conmux.client_app import STATUS_ROWS, ClientApp
        from conmux.client_conn import Connection
        from conmux.client_fm import FmView
        a = self.raw((120, 40))
        sh = self.new(a, ["sh", "-c", "exec cat"])
        app = ClientApp(transport=PipeTransport(120, 40), cfg={})
        conn = Connection.connect(self.srv.socket)
        conn.handshake(size=app.client_size(), session=None, status_rows=STATUS_ROWS,
                       caps=P.CAP_FS | CLIENT_CAPS)
        app.conn = conn
        self.addCleanup(app.stop)
        app.start()
        self.wait_app(app, lambda: app.layout is not None and app.fm.available, "the layout")
        res = a.ok("fm-new", {"cwd": self.env.root, "env": [], "pane": sh, "dir": "h"})
        fmp = res["pane"]
        self.wait_app(app, lambda: fmp in app.views, "the file-manager pane", others=(a,))
        a.ok("float-pane", {"pane": fmp})
        self.wait_app(app, lambda: fmp in app.layout.float_rects, "it to float", others=(a,))
        v = app.views[fmp]
        self.assertIsInstance(v, FmView)
        r = app.layout.float_rects[fmp]
        self.assertEqual((v.x, v.y, v.w, v.h), (r[0] + 1, r[1] + 1, r[2] - 2, r[3] - 2))
        self.assertEqual(app.active_pane, fmp)
        self.assertIsNotNone(app.fm.active_ctl())               # its own key table is live
        scr = compose(app)
        self.assertEqual(row_text(scr, r[1], r[0], r[0] + 1), "╭")
        # the prefix key still reaches the registry from inside the file-manager pane
        app.handle_key("CTRL_B")
        app.handle_key(";")                                      # hide the floating layer
        self.wait_app(app, lambda: app.layout.floats_hidden, "the layer to hide", others=(a,))
        self.assertEqual(app.active_pane, sh)
        app.handle_key("CTRL_B")
        app.handle_key(";")
        self.wait_app(app, lambda: not app.layout.floats_hidden and fmp in app.layout.float_rects,
                      "the layer to show", others=(a,))
        # sink it back
        a.ok("sink-pane", {"pane": fmp})
        self.wait_app(app, lambda: fmp in app.layout.rects and not app.layout.floating,
                      "it to sink", others=(a,))
        self.assertIsInstance(app.views[fmp], FmView)


if __name__ == "__main__":
    unittest.main()
