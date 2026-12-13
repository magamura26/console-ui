"""F4.2 swap journals and operation-log records (runs on Windows too, but
the file locks): every record ``editbuf`` writes passes the checks and
replays to the same buffer; malformed records (truncated, trailing bytes,
spans outside the text, cursors outside it, unknown ops, oversized
inserts, varints not in minimal form) are refused before they touch a
replica and the replica is unchanged; a journal is read up to its last
whole frame, whatever happened to its tail; ``apply_checked`` stops at the
first record that does not apply."""
import os
import random
import re
import shutil
import tempfile
import unittest
import zlib

from console_ui.bytesource import BytesSource
from console_ui.editbuf import EditBuffer, ReplaceAllJob

from conmux import edit_journal as J

TEXT = b"".join(b"line %03d of the original\n" % i for i in range(200))


def driven_buffer(seed=1, steps=300):
    """A buffer edited at random (edits, multi, undo, redo, cursor moves,
    saves, replace-all) and its log."""
    rnd = random.Random(seed)
    buf = EditBuffer(BytesSource(TEXT))
    for _ in range(steps):
        k = rnd.random()
        n = buf.size
        if k < 0.45:
            pos = rnd.randint(0, n)
            dl = rnd.randint(0, min(20, n - pos))
            data = bytes(rnd.choice(b"abc\n ") for _ in range(rnd.randint(0, 8)))
            buf.edit(pos, dl, data, new_group=rnd.random() < 0.5)
        elif k < 0.55 and n > 40:
            a = sorted(rnd.sample(range(0, n - 4), 3))
            spans = []
            prev = -1
            for p in a:
                if p > prev:
                    spans += [p, 1]
                    prev = p + 1
            if rnd.random() < 0.5:
                buf.replace_many(spans, b"XY")
            else:
                buf.replace_many(spans, [b"q" * (i + 1) for i in range(len(spans) // 2)])
        elif k < 0.65:
            buf.undo()
        elif k < 0.72:
            buf.redo()
        elif k < 0.9:
            c = rnd.randint(0, n)
            buf.set_cursor(c, rnd.randint(0, n), rnd.randint(0, 1))
        elif k < 0.93:
            buf.mark_saved()
        else:
            job = ReplaceAllJob(buf, needle=b"line", repl=b"LINE")
            while not job.step(1.0):
                pass
    return buf


def text(buf):
    return buf.read(0, buf.size)


def state(buf):
    return (text(buf), buf.cursor, buf.anchor, buf.mode, buf.undo_depth, buf.redo_depth,
            buf.modified)


class Records(unittest.TestCase):
    def test_every_record_editbuf_writes_passes_and_replays(self):
        for seed in range(1, 6):
            src = driven_buffer(seed)
            data = b"".join(src.log.records())
            rep = EditBuffer(BytesSource(TEXT))
            k, spans, err = J_apply(rep, data)
            self.assertIsNone(err, seed)
            self.assertEqual(k, len(spans))
            self.assertEqual(state(rep), state(src), seed)
            # and undo all the way gives the same texts on both
            while src.undo():
                self.assertTrue(rep.undo())
                self.assertEqual(text(rep), text(src))
            self.assertFalse(rep.undo())

    def test_malformed_records_are_refused(self):
        buf = EditBuffer(BytesSource(b"0123456789"))

        def edit(pos, dl, data, c, a=None, m=0, flags=1, extra=b""):
            body = bytearray((1, flags))
            for v in (pos, dl, len(data)):
                J._uv(body, v)
            body += data
            J._uv(body, c)
            J._uv(body, c if a is None else a)
            body.append(m)
            return bytes(body) + extra
        ok = edit(10, 0, b"ab", 12)
        J.check_record(buf, ok)
        bad = [
            edit(11, 0, b"", 11),                       # past the end
            edit(5, 6, b"", 5),                         # span past the end
            edit(0, 0, b"ab", 13),                      # cursor past the new end (12)
            edit(0, 0, b"ab", 2, 13),                   # anchor past it
            edit(0, 0, b"ab", 2, m=2),                  # bad mode
            edit(0, 0, b"ab", 2, flags=2),              # bad flags
            edit(0, 0, b"ab", 2, extra=b"\x00"),        # trailing byte
            ok[:-1],                                    # truncated cursor
            ok[:4],                                     # truncated insert
            b"\x01\x01\x80\x00\x00\x00\x00\x00\x00",    # varint not minimal
            b"\x09",                                    # unknown op
            b"\x03\x00",                                # undo with a byte after it
            b"",                                        # empty
            b"\x05\x0b\x00\x00",                        # cursor past the end
            b"\x02\x00\x00",                            # multi with no span
            b"\x02\x02\x01\x02ab\x08\x05\x00\x00\x00",  # multi span past the end
            b"\x06" + b"\xff" * 11,                     # saved varint too long
        ]
        for body in bad:
            with self.subTest(body=body):
                with self.assertRaises(ValueError):
                    J.check_record(buf, body)
        huge = bytearray((1, 1, 0, 0))
        J._uv(huge, J.MAX_INSERT + 1)
        with self.assertRaises(ValueError):
            J.record_info(bytes(huge))

    def test_apply_checked_stops_at_the_first_bad_record_and_says_where(self):
        src = driven_buffer(7, 60)
        recs = src.log.records()
        bad = bytes([len(b"\x05\xff\xff\x7f\x00\x00")]) + b"\x05\xff\xff\x7f\x00\x00"
        data = b"".join(recs[:10]) + bad + b"".join(recs[10:])
        rep = EditBuffer(BytesSource(TEXT))
        k, spans, err = J_apply(rep, data)
        self.assertEqual(k, 10)
        self.assertIsInstance(err, ValueError)
        ref = EditBuffer(BytesSource(TEXT))
        ref.apply_records(b"".join(recs[:10]))
        self.assertEqual(state(rep), state(ref))
        with self.assertRaises(ValueError):
            J.split_records(b"\x05ab")                  # length past the end
        with self.assertRaises(ValueError):
            J.split_records(b"")

    def test_fuzzed_records_never_raise_anything_but_value_error(self):
        rnd = random.Random(3)
        recs = driven_buffer(11, 120).log.records()
        for _ in range(4000):
            r = bytearray(rnd.choice(recs))
            for _ in range(rnd.randint(1, 3)):
                op = rnd.randint(0, 2)
                if op == 0 and r:
                    r[rnd.randrange(len(r))] = rnd.getrandbits(8)
                elif op == 1:
                    del r[rnd.randint(0, len(r)):]
                else:
                    r.insert(rnd.randint(0, len(r)), rnd.getrandbits(8))
            buf = EditBuffer(BytesSource(TEXT))
            before = state(buf)
            try:
                k, spans, err = J_apply(buf, bytes(r))
            except ValueError:
                self.assertEqual(state(buf), before)
                continue
            if err is not None:
                self.assertEqual(k, 0)
                self.assertEqual(state(buf), before)


def J_apply(buf, data):
    from conmux.edit_server import apply_checked
    return apply_checked(buf, data)


class Files(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="conmux-j-")
        self.addCleanup(shutil.rmtree, self.dir, True)

    def meta(self):
        return {"v": 1, "path": "/x/a.txt", "key": "/x/a.txt", "size": len(TEXT),
                "mtime_ns": 123, "dev": 1, "ino": 2, "gen": 1, "created": 1.5,
                "server": "t", "pid": 9}

    def blob(self, frames):
        return J.encode_header(self.meta()) + b"".join(J.frame(f) for f in frames)

    def test_round_trip_and_every_cut(self):
        recs = driven_buffer(5, 80).log.records()
        frames = [b"".join(recs[i:i + 7]) for i in range(0, len(recs), 7)]
        data = self.blob(frames)
        meta, got, info = J.read_journal(data)
        self.assertEqual(meta, self.meta())
        self.assertEqual([p for _o, p in got], frames)
        self.assertFalse(info["cut"])
        hl = len(J.encode_header(self.meta()))
        ends = [hl]
        for f in frames:
            ends.append(ends[-1] + 8 + len(f))
        for cut in range(hl, len(data)):
            _m, got, info = J.read_journal(data[:cut])
            whole = max(i for i, e in enumerate(ends) if e <= cut)
            self.assertEqual(len(got), whole, cut)
            self.assertEqual(info["end"], ends[whole])
            self.assertEqual(info["cut"], cut != ends[whole])
        # a flipped bit in a frame: cut there
        b = bytearray(data)
        b[ends[3] + 9] ^= 0x10
        _m, got, info = J.read_journal(bytes(b))
        self.assertEqual(len(got), 3)
        self.assertTrue(info["cut"])
        self.assertIn("checksum", info["why"])
        # a frame of garbage with a right checksum: cut there too
        junk = b"\x05\x09\x09\x09\x09\x09"
        _m, got, info = J.read_journal(data[:ends[2]] + J.frame(junk) + data[ends[2]:])
        self.assertEqual(len(got), 2)
        self.assertIn("malformed", info["why"])

    def test_headers_that_are_not_ours(self):
        good = J.encode_header(self.meta())
        for bad in (b"", b"CMSWAP1\n", b"XXXXXXX\n" + good[8:], good[:-1],
                    good[:-4] + b"\0\0\0\0", J.MAGIC + b"\x04\x00\x00\x00null" +
                    (zlib.crc32(b"null") & 0xFFFFFFFF).to_bytes(4, "little")):
            with self.assertRaises(J.JournalError):
                J.read_journal(bad)
        m = self.meta()
        m["v"] = 2
        with self.assertRaises(J.JournalError):
            J.read_journal(J.encode_header(m))

    @unittest.skipUnless(hasattr(os, "pread"), "POSIX files")
    def test_journal_file_append_restart_lock(self):
        from conmux import paths
        path = os.path.join(self.dir, "x.cmswap")
        j = J.Journal.create(path, self.meta(), paths.open_private)
        self.addCleanup(j.close)
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        recs = driven_buffer(2, 30).log.records()
        j.append(b"".join(recs[:5]))
        j.append(b"".join(recs[5:]))
        _m, frames, info = J.read_journal(J.read_all(j.fd))
        self.assertEqual(b"".join(p for _o, p in frames), b"".join(recs))
        self.assertEqual(info["end"], j.end)
        fd2 = os.open(path, os.O_RDWR)
        try:
            self.assertFalse(J.Journal.lock(fd2))      # another description: locked
        finally:
            os.close(fd2)
        j.restart(self.meta())
        _m, frames, _i = J.read_journal(J.read_all(j.fd))
        self.assertEqual(frames, [])
        j.close(remove=True)
        self.assertFalse(os.path.exists(path))


class Source(unittest.TestCase):
    def test_server_side_modules_import_no_ui(self):
        import subprocess
        import sys
        code = ("import sys\nimport conmux.edit_server, conmux.edit_journal\n"
                "bad = [m for m in ('console_ui.app', 'console_ui.widgets', 'console_ui.menus',"
                " 'console_ui.themes', 'console_ui.i18n', 'console_ui.transport',"
                " 'console_ui.widgets_edit', 'console_ui.widgets_view') if m in sys.modules]\n"
                "print(bad)\nsys.exit(1 if bad else 0)\n")
        env = dict(os.environ)
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        env["PYTHONPATH"] = os.pathsep.join([os.path.dirname(os.path.dirname(here)), here])
        r = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_no_sleep_no_timer_thread(self):
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for name in ("edit_server.py", "edit_journal.py", "client_edit.py", "client_view.py"):
            with open(os.path.join(here, "conmux", name), encoding="utf-8") as f:
                src = f.read()
            self.assertNotRegex(src, r"time\.sleep|threading\.Timer|Thread\(", name)
            self.assertIsNone(re.search(r"\bpoll\(", src), name)


if __name__ == "__main__":
    unittest.main()
