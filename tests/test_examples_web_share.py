"""
Tests for examples/wsproto.py (RFC 6455 handshake + framing, pure functions
and the socket Reader) and smoke tests for the two web_share servers: open a
socket, perform the handshake, send the browser's resize message and
receive the first frame bytes. The pty server test is skipped where a pty
cannot be created.
"""
import json
import os
import socket
import struct
import sys
import threading
import types
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "examples"))

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

import web_page  # noqa: E402
import wsproto  # noqa: E402


class TestHandshake(unittest.TestCase):
    def test_rfc_example_accept_key(self):
        self.assertEqual(wsproto.accept_key("dGhlIHNhbXBsZSBub25jZQ=="),
                         "s3pPLMBiTxaQ9kYGzzhZRbK+xOo=")

    def test_parse_request_and_response(self):
        req, accept = wsproto.client_handshake("h", "/ws", key="dGhlIHNhbXBsZSBub25jZQ==")
        method, path, headers = wsproto.parse_request(req)
        self.assertEqual((method, path), ("GET", "/ws"))
        self.assertEqual(headers["upgrade"], "websocket")
        resp = wsproto.handshake_response(headers)
        self.assertTrue(resp.startswith(b"HTTP/1.1 101"))
        self.assertIn(b"Sec-WebSocket-Accept: " + accept.encode(), resp)

    def test_non_upgrade_is_none(self):
        self.assertIsNone(wsproto.handshake_response({"host": "x"}))
        self.assertIsNone(wsproto.handshake_response({"upgrade": "websocket"}))


class TestFrames(unittest.TestCase):
    def _rt(self, payload, opcode, mask=None):
        frame = wsproto.encode_frame(payload, opcode, mask=mask)
        fin, op, got, used = wsproto.decode_frame(frame)
        self.assertTrue(fin)
        self.assertEqual(op, opcode)
        self.assertEqual(used, len(frame))
        return got

    def test_small_medium_large_lengths(self):
        self.assertEqual(self._rt(b"hi", wsproto.OP_TEXT), b"hi")
        mid = b"x" * 300
        self.assertEqual(self._rt(mid, wsproto.OP_BINARY), mid)
        big = b"y" * 70000
        self.assertEqual(self._rt(big, wsproto.OP_BINARY), big)
        # header shapes
        self.assertEqual(wsproto.encode_frame(b"hi")[:2], b"\x81\x02")
        self.assertEqual(wsproto.encode_frame(mid, wsproto.OP_BINARY)[:4], b"\x82\x7e" + struct.pack(">H", 300))
        self.assertEqual(wsproto.encode_frame(big, wsproto.OP_BINARY)[1], 127)

    def test_str_payload_is_utf8(self):
        self.assertEqual(self._rt("héllo", wsproto.OP_TEXT), "héllo".encode("utf-8"))

    def test_masked_client_frame_is_unmasked(self):
        frame = wsproto.encode_frame(b"masked payload", wsproto.OP_TEXT, mask=b"\x01\x02\x03\x04")
        self.assertTrue(frame[1] & 0x80)
        self.assertNotIn(b"masked", frame)
        self.assertEqual(wsproto.decode_frame(frame)[2], b"masked payload")

    def test_partial_frame_is_none(self):
        frame = wsproto.encode_frame(b"abcdef")
        for cut in range(len(frame)):
            self.assertIsNone(wsproto.decode_frame(frame[:cut]), cut)
        self.assertIsNone(wsproto.decode_frame(b""))

    def test_close_frame(self):
        fin, op, payload, _ = wsproto.decode_frame(wsproto.close_frame(1001, "bye"))
        self.assertEqual(op, wsproto.OP_CLOSE)
        self.assertEqual(payload, b"\x03\xe9bye")

    def test_reader_joins_fragments_answers_pings_and_reports_close(self):
        a, b = socket.socketpair()
        try:
            r = wsproto.Reader(b)
            a.sendall(wsproto.encode_frame(b"he", wsproto.OP_TEXT, fin=False))
            a.sendall(wsproto.encode_frame(b"ping!", wsproto.OP_PING))
            a.sendall(wsproto.encode_frame(b"llo", wsproto.OP_CONT, fin=True))
            self.assertEqual(r.next(), (wsproto.OP_TEXT, b"hello"))
            pong = a.recv(64)
            self.assertEqual(wsproto.decode_frame(pong)[1:3], (wsproto.OP_PONG, b"ping!"))
            a.sendall(wsproto.close_frame())
            self.assertEqual(r.next()[0], wsproto.OP_CLOSE)
            a.close()
            self.assertEqual(wsproto.Reader(b).next(), (wsproto.OP_CLOSE, b""))
        finally:
            b.close()


class TestPage(unittest.TestCase):
    def test_render_fills_placeholders(self):
        html = web_page.render("#123456", 100, 34)
        self.assertNotIn("__", html.replace("__proto__", ""))
        self.assertIn("#123456", html)
        self.assertIn("MIN_COLS = 100", html)
        self.assertIn("registerOscHandler(11", html)
        self.assertIn("cdnjs.cloudflare.com", html)
        resp = web_page.http_page()
        self.assertTrue(resp.startswith(b"HTTP/1.1 200 OK"))
        body = resp.split(b"\r\n\r\n", 1)[1]
        self.assertIn(b"Content-Length: %d" % len(body), resp)


# --------------------------------------------------------------------------- #
def _ws_connect(port, cols, rows):
    """Connect, handshake, send a resize control; return the socket."""
    s = socket.create_connection(("127.0.0.1", port), timeout=5)
    req, accept = wsproto.client_handshake("127.0.0.1:%d" % port, "/ws")
    s.sendall(req)
    resp = wsproto.read_http_request(s)
    assert resp.startswith(b"HTTP/1.1 101"), resp
    assert accept.encode() in resp
    s.sendall(wsproto.encode_frame(json.dumps({"type": "resize", "cols": cols, "rows": rows}),
                                   wsproto.OP_BINARY, mask=b"\x11\x22\x33\x44"))
    return s


def _first_binary(reader):
    while True:
        op, payload = reader.next()
        if op in (wsproto.OP_BINARY, wsproto.OP_CLOSE):
            return op, payload


def _pty_available():
    try:
        import pty  # noqa: F401
        m, s = os.openpty()
        os.close(m); os.close(s)
        return True
    except Exception:  # noqa: BLE001
        return False


@unittest.skipUnless(_pty_available(), "no pty on this platform")
class TestWebSharePty(unittest.TestCase):
    def test_handshake_then_first_frame_from_the_pty(self):
        import web_share
        prog = ("import os, shutil, sys; ts = shutil.get_terminal_size((0, 0)); "
                "sys.stdout.write('SIZE %dx%d' % (ts.columns, ts.lines)); sys.stdout.flush(); "
                "sys.stdin.read(1)")
        srv = web_share.Server("127.0.0.1", 0, [sys.executable, "-c", prog],
                               min_cols=40, min_rows=12).start()
        try:
            s = _ws_connect(srv.port, 90, 30)
            try:
                r = wsproto.Reader(s)
                op, payload = _first_binary(r)
                self.assertEqual(op, wsproto.OP_BINARY)
                self.assertIn(b"SIZE 90x30", payload)      # TIOCSWINSZ before exec
                # the child's stdin.read(1) sits in a canonical-mode tty: send a line
                s.sendall(wsproto.encode_frame("q\n", wsproto.OP_TEXT, mask=b"\x01\x02\x03\x04"))
                while True:
                    op, _ = r.next()
                    if op == wsproto.OP_CLOSE:
                        break
            finally:
                s.close()
        finally:
            srv.close()

    def test_size_floor_applies(self):
        import web_share
        self.assertEqual(web_share.clamp_size({"cols": 10, "rows": 5}, 80, 24), (80, 24))
        self.assertEqual(web_share.clamp_size({"cols": "x"}, 80, 24), (80, 24))
        self.assertEqual(web_share.clamp_size({"cols": 120, "rows": 40}, 80, 24), (120, 40))
        self.assertIsNone(web_share.parse_control(b"nope"))


class TestWebShareInproc(unittest.TestCase):
    def _factory(self):
        from console_ui.app import App
        from console_ui.widgets import Label

        def build():
            app = App()
            app.tick_interval = 0.05
            app.add(Label(2, 2, "INPROC"))
            return app
        return build

    def test_handshake_first_frame_resize_and_quit(self):
        import web_share_inproc as wsi
        srv = wsi.Server("127.0.0.1", 0, self._factory(), min_cols=40, min_rows=12).start()
        try:
            s = _ws_connect(srv.port, 70, 20)
            try:
                r = wsproto.Reader(s)
                op, payload = _first_binary(r)
                self.assertEqual(op, wsproto.OP_BINARY)
                self.assertTrue(payload.startswith(b"\x1b[?1049h"))     # RawMode enter bytes
                # collect until the frame with the label shows up
                seen = payload
                while b"INPROC" not in seen:
                    op, payload = _first_binary(r)
                    self.assertEqual(op, wsproto.OP_BINARY)
                    seen += payload
                # Ctrl+Q as the browser would send it -> app quits -> close frame
                s.sendall(wsproto.encode_frame("\x11", wsproto.OP_TEXT, mask=b"\x05\x06\x07\x08"))
                while True:
                    op, _ = r.next()
                    if op == wsproto.OP_CLOSE:
                        break
            finally:
                s.close()
        finally:
            srv.close()

    def test_transport_decodes_bytes_and_bg_reply(self):
        import web_share_inproc as wsi
        a, b = socket.socketpair()
        try:
            t = wsi.WebSocketTransport(b, 50, 10)
            t.feed_bytes(b"\x1b]11;rgb:1010/2020/3030\x1b\\ab\x1b[A\x1b")
            self.assertEqual(t.read_events(0.1), ["a", "b", "UP"])
            self.assertEqual(t.bg_color(), "#102030")
            t.feed_bytes(b"", flush=True)
            self.assertEqual(t.read_events(0.1), ["ESCAPE"])
            t.resize(60, 12)
            self.assertEqual(t.read_events(0.1), [("RESIZE", 60, 12, None)])
            self.assertEqual(t.size(), (60, 12))
            t.write("fr"); t.write("ame"); t.flush()
            self.assertEqual(wsproto.decode_frame(a.recv(64))[1:3], (wsproto.OP_BINARY, b"frame"))
            t.wake()
            self.assertEqual(t.read_events(0.1), [])
        finally:
            a.close(); b.close()


if __name__ == "__main__":
    unittest.main()
