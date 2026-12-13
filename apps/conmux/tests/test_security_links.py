"""X4.2 security checklist: OSC 8 links open only for http, https and file,
and only after the URL was shown (``conmux.links``, the helper every place
that opens or shows a pane's link goes through)."""
import unittest

from conmux import links


class Links(unittest.TestCase):
    def test_scheme_allow_list_and_url_shown_first(self):
        for url in ("http://example.org", "https://example.org/a?b=c#d",
                    "HTTPS://Example.org/", "file:///home/u/notes.txt", "file://host/x"):
            self.assertTrue(links.allowed(url), url)
        for url in ("javascript:alert(1)", "data:text/html,<b>x</b>", "ssh://host",
                    "mailto:a@b", "vbscript:x", "ms-settings:", "x-man-page://ls",
                    "http:/x", "https://", "http:///x", "http://?q", "//example.org",
                    "example.org", "", "http://a b", "http://a\x1b]0;x\x07b",
                    "https://a\nb", "http://a\x9bb", "https://x/" + "a" * links.MAX_URL,
                    None, 42, b"http://x"):
            self.assertFalse(links.allowed(url), repr(url))
        # shown: control characters escaped, long URLs cut
        self.assertEqual(links.shown("http://a\x1b]0;x\x07b"), "http://a\\x1b]0;x\\x07b")
        self.assertEqual(len(links.shown("https://x/" + "a" * 500)), 200)
        # opened only after confirm saw the URL as shown; refused never opens
        events = []

        def confirm(text):
            events.append(("confirm", text))
            return True

        def opener(url):
            events.append(("open", url))
        self.assertEqual(links.open_link("https://example.org/x", confirm, opener),
                         "https://example.org/x")
        self.assertEqual(events, [("confirm", "https://example.org/x"),
                                  ("open", "https://example.org/x")])
        events[:] = []
        with self.assertRaises(links.Refused) as cm:
            links.open_link("javascript:alert(1)", confirm, opener)
        self.assertIn("http, https, file", cm.exception.reason)
        self.assertEqual(events, [])
        with self.assertRaises(links.Refused):
            links.open_link("https://example.org/", lambda text: False, opener)
        self.assertEqual(events, [])


if __name__ == "__main__":
    unittest.main()
