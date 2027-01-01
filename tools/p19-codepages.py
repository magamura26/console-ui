"""Writes rust/connav-core/src/find/codepages.rs from Python's own codecs.

    python tools/p19-codepages.py rust/connav-core/src/find/codepages.rs
"""
import sys

HEAD = '''//! The upper halves of the single-byte encodings the viewer knows
//! (`ENCODINGS` of `console_ui/widgets_view.py`), as code points. Generated
//! by a script from the codecs of Python (`bytes([b]).decode(name)`): not
//! written by hand, and not to be changed by hand. The lower half of each
//! is ASCII. A byte the encoding gives no character is U+FFFD.
'''

out = [HEAD]
for name, const in (("latin-1", "LATIN1"), ("cp1250", "CP1250"), ("cp437", "CP437")):
    assert all(bytes([b]).decode(name) == chr(b) for b in range(128)), name
    points = [ord(bytes([b]).decode(name, "replace")) for b in range(128, 256)]
    out.append("\n/// `%s`, bytes 0x80 to 0xFF.\n#[rustfmt::skip]\npub const %s: [u16; 128] = [\n" % (name, const))
    for at in range(0, 128, 8):
        out.append("    " + " ".join("0x%04X," % p for p in points[at:at + 8]) + "\n")
    out.append("];\n")
with open(sys.argv[1], "w", encoding="utf-8", newline="\n") as f:
    f.write("".join(out))
