"""
U10.1 (conmux plan): the editor's buffer (``console_ui/editbuf.py``): a
piece table over a ``ByteSource``, cached line counts, grouped undo / redo
and an operation log a replica replays.

Checked: a fuzz of random edits (insert, delete, replace, many spans at
once, undo, redo; at random places, next to multi-byte characters and
inside CRLF pairs) against a plain ``bytearray`` model after every
operation, whose exported log replayed on a fresh buffer over the same
original gives the same bytes, cursor, anchor, undo and redo depth, saved
mark and then the same undo stack; the log format (header, version byte,
varints, cursor merging, ``take`` for streaming, bad input); line counts
over pieces and over a counted original; pending reads of a fake remote
original (edits never wait, reads and counts report ``PENDING``, save and
replace-all jobs wait and go on); saving streams in chunks to a callable or
a writer with close / abort and keeps working while edits go on; the
replace-all job (literal, regex template, progress, cancel, one undo
group); and that the module imports no UI.
"""
import io
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from console_ui.bytesource import PENDING, BlockSource, ByteSource, BytesSource  # noqa: E402
from console_ui import editbuf  # noqa: E402
from console_ui.editbuf import (UNCOUNTED, BufferSource, EditBuffer, FileSink,  # noqa: E402
                                LineCountJob, OpLog, ReplaceAllJob, SaveJob, sniff)


class SynthSource(ByteSource):
    """``size`` bytes of a repeating pattern, generated on read."""

    def __init__(self, size, pattern=b"0123456789abcdef" * 4 + b"\n"):
        self._size = size
        self.pat = pattern
        self.bytes_read = 0

    def read(self, off, n):
        end = min(off + n, self._size)
        if off < 0 or off >= end:
            return b""
        L = len(self.pat)
        k = off % L
        d = (self.pat * ((end - off + k) // L + 2))[k:k + end - off]
        self.bytes_read += len(d)
        return d


def _remote(data, block=64):
    """A ``BlockSource`` over ``data`` whose fetches wait until
    ``deliver_all`` is called."""
    asked = []

    def fetch(off, n):
        asked.append((off, n))
        return None

    src = BlockSource(fetch, len(data), block_size=block, cache_blocks=4096)

    def deliver_all():
        while asked:
            off, n = asked.pop(0)
            src.deliver(off, data[off:off + n])

    src.deliver_all = deliver_all
    src.asked = asked
    return src


def _text(buf):
    d = buf.read(0, buf.size)
    assert d is not PENDING
    return d


ORIG = ("h\u00e9llo w\u00f6rld\r\nline two\n\u2211 third line\r\n\r\n"
        "tab\there \U0001F600 end\n").encode("utf-8") * 40


def _near_special(rng, model):
    """A position next to a multi-byte character or inside a CRLF pair,
    or anywhere."""
    if not model:
        return 0
    r = rng.random()
    if r < 0.3:
        idx = [i for i in range(len(model) - 1) if model[i] == 13 and model[i + 1] == 10]
        if idx:
            return rng.choice(idx) + rng.choice((0, 1, 2))
    elif r < 0.6:
        idx = [i for i in range(len(model)) if model[i] >= 0x80]
        if idx:
            return min(len(model), rng.choice(idx) + rng.choice((-1, 0, 1)))
    return rng.randint(0, len(model))


class FuzzTests(unittest.TestCase):
    INSERTS = (b"x", b"\r\n", b"\r", b"\n", "\u00e9".encode(), "\u2211\n".encode(),
               b"abc\ndef", b"\xf0\x9f", b"\x80")

    def _apply_model(self, model, spans, data):
        out = bytearray()
        prev = 0
        for i in range(len(spans) // 2):
            p, n = spans[2 * i], spans[2 * i + 1]
            out += model[prev:p]
            out += data if isinstance(data, bytes) else data[i]
            prev = p + n
        out += model[prev:]
        return out

    def _run(self, seed, steps=300, original=ORIG):
        rng = random.Random(seed)
        buf = EditBuffer(BytesSource(original))
        model = bytearray(original)
        undo, redo = [], []          # model snapshots per group
        open_ = False                # is there an open group to join?
        for step in range(steps):
            r = rng.random()
            before = bytes(model)
            new_group = rng.random() < 0.6
            if r < 0.30:
                p = _near_special(rng, model)
                d = rng.choice(self.INSERTS)
                c = rng.randint(0, len(model) + len(d))
                buf.edit(p, 0, d, cursor=c, anchor=rng.randint(0, len(model) + len(d)),
                         mode=rng.choice((0, 1)), new_group=new_group)
                model[p:p] = d
            elif r < 0.50 and model:
                p = _near_special(rng, model)
                p = min(p, len(model) - 1)
                n = rng.randint(1, min(40, len(model) - p))
                buf.edit(p, n, b"", new_group=new_group)
                del model[p:p + n]
            elif r < 0.62 and model:
                p = _near_special(rng, model)
                p = min(p, len(model) - 1)
                n = rng.randint(0, min(12, len(model) - p))
                d = bytes(rng.randrange(256) for _ in range(rng.randint(1, 6)))
                buf.edit(p, n, d, new_group=new_group)
                model[p:p + n] = d
            elif r < 0.72:
                spans = []
                pos = 0
                while len(spans) < 40:
                    pos += rng.randint(0, 80)
                    n = rng.randint(0, 4)
                    if pos + n > len(model):
                        break
                    spans += [pos, n]
                    pos += n
                if not spans:
                    continue
                if rng.random() < 0.5:
                    data = rng.choice(self.INSERTS + (b"",))
                else:
                    data = [rng.choice(self.INSERTS + (b"",)) for _ in range(len(spans) // 2)]
                if not buf.replace_many(spans, data, new_group=True):
                    continue
                model = self._apply_model(model, spans, data)
                undo.append(before)
                redo = []
                open_ = True
                self._check(buf, model, seed, step)
                continue
            elif r < 0.80:
                c = rng.randint(0, len(model))
                buf.set_cursor(c, rng.randint(0, len(model)), rng.choice((0, 1)))
                if rng.random() < 0.3:
                    buf.close_group()
                    open_ = False
                continue
            elif r < 0.84:
                buf.mark_saved()
                continue
            elif r < 0.93:
                ok = buf.undo()
                self.assertEqual(ok, bool(undo))
                if ok:
                    open_ = False
                    redo.append(bytes(model))
                    model = bytearray(undo.pop())
                self._check(buf, model, seed, step)
                continue
            else:
                ok = buf.redo()
                self.assertEqual(ok, bool(redo))
                if ok:
                    open_ = False
                    undo.append(bytes(model))
                    model = bytearray(redo.pop())
                self._check(buf, model, seed, step)
                continue
            # an edit: a new group, or joined to the open one
            if new_group or not open_:
                undo.append(before)
            open_ = True
            redo = []
            self.assertEqual(buf.undo_depth, len(undo), (seed, step))
            self._check(buf, model, seed, step)
        return buf, model

    def _check(self, buf, model, seed, step):
        self.assertEqual(buf.size, len(model), (seed, step))
        got = _text(buf)
        self.assertEqual(got, bytes(model), (seed, step))
        # a few windows read piecewise
        for a in (0, len(model) // 3, max(0, len(model) - 7)):
            self.assertEqual(buf.read(a, 50), bytes(model[a:a + 50]))
        self.assertEqual(buf.newlines_before(buf.size), model.count(b"\n"), (seed, step))

    def test_fuzz_against_a_bytearray_and_replay_the_log(self):
        for seed in range(12):
            buf, model = self._run(seed)
            # the undo depth the model expects is what the buffer has; the
            # replica must agree on everything
            rep = EditBuffer.from_log(BytesSource(ORIG), buf.log.export())
            self.assertEqual(_text(rep), _text(buf))
            self.assertEqual((rep.cursor, rep.anchor, rep.mode),
                             (buf.cursor, buf.anchor, buf.mode))
            self.assertEqual((rep.undo_depth, rep.redo_depth), (buf.undo_depth, buf.redo_depth))
            self.assertEqual((rep.saved_gid, rep.modified), (buf.saved_gid, buf.modified))
            # the same undo stack: undo everything on both, step by step
            while True:
                a, b = buf.undo(), rep.undo()
                self.assertEqual(a, b)
                self.assertEqual(_text(rep), _text(buf))
                self.assertEqual((rep.cursor, rep.anchor), (buf.cursor, buf.anchor))
                if not a:
                    break
            self.assertEqual(_text(buf), ORIG)
            # and redo it all again
            while buf.redo():
                self.assertTrue(rep.redo())
                self.assertEqual(_text(rep), _text(buf))
            self.assertFalse(rep.redo())

    def test_undo_matches_the_model_stack(self):
        # groups joined with new_group=False undo together
        rng = random.Random(7)
        buf = EditBuffer(BytesSource(ORIG))
        states = [ORIG]
        for g in range(30):
            for k in range(rng.randint(1, 4)):
                p = rng.randint(0, buf.size)
                buf.edit(p, min(3, buf.size - p), b"<%d.%d>" % (g, k), new_group=k == 0)
            states.append(_text(buf))
        self.assertEqual(buf.undo_depth, 30)
        for want in reversed(states[:-1]):
            self.assertTrue(buf.undo())
            self.assertEqual(_text(buf), want)
        self.assertFalse(buf.undo())

    def test_streamed_records_reach_the_same_state(self):
        rng = random.Random(3)
        buf = EditBuffer(BytesSource(ORIG))
        rep = EditBuffer(BytesSource(ORIG))
        for i in range(200):
            r = rng.random()
            if r < 0.6:
                p = rng.randint(0, buf.size)
                buf.edit(p, rng.randint(0, min(5, buf.size - p)), b"%d" % i,
                         new_group=rng.random() < 0.5)
            elif r < 0.7:
                buf.undo()
            elif r < 0.8:
                buf.redo()
            else:
                buf.set_cursor(rng.randint(0, buf.size))
            if rng.random() < 0.2:
                rep.apply_records(buf.log.take())
                self.assertEqual(_text(rep), _text(buf))
        rep.apply_records(buf.log.take())
        self.assertEqual(_text(rep), _text(buf))
        self.assertEqual((rep.cursor, rep.undo_depth, rep.redo_depth),
                         (buf.cursor, buf.undo_depth, buf.redo_depth))


class LogFormatTests(unittest.TestCase):
    def test_header_records_and_varints(self):
        buf = EditBuffer(BytesSource(b"x" * 300))
        buf.edit(200, 1, b"ab", new_group=True)
        log = buf.log.export()
        self.assertEqual(log[:4], b"CUEL")
        self.assertEqual(log[4], editbuf.LOG_VERSION)
        self.assertEqual(log[4], 1)
        self.assertEqual(log[5:7], b"\xac\x02")          # 300 as LEB128
        rec = log[7:]
        self.assertEqual(rec[0], len(rec) - 1)            # record length
        body = rec[1:]
        self.assertEqual(body[0], editbuf.OP_EDIT)
        self.assertEqual(body[1], 1)                      # new group
        self.assertEqual(body[2:4], b"\xc8\x01")          # pos 200
        self.assertEqual(body[4], 1)                      # deleted 1
        self.assertEqual(body[5], 2)                      # 2 bytes
        self.assertEqual(body[6:8], b"ab")
        self.assertEqual(body[8:11], b"\xca\x01\xca")     # cursor 202, anchor 202 (varint)

    def test_cursor_moves_merge_until_taken(self):
        buf = EditBuffer(BytesSource(b"0123456789"))
        buf.set_cursor(1)
        buf.set_cursor(2)
        buf.set_cursor(3, 1)
        self.assertEqual(len(buf.log), 1)
        taken = buf.log.take()
        buf.set_cursor(4)
        buf.set_cursor(5)
        self.assertEqual(len(buf.log), 2)
        rep = EditBuffer(BytesSource(b"0123456789"))
        rep.apply_records(taken)
        self.assertEqual((rep.cursor, rep.anchor), (3, 1))
        rep.apply_records(buf.log.take())
        self.assertEqual(rep.cursor, 5)
        self.assertEqual(buf.log.take(), b"")

    def test_bad_logs(self):
        buf = EditBuffer(BytesSource(b"abc"))
        buf.edit(0, 0, b"x")
        log = buf.log.export()
        with self.assertRaises(ValueError):
            EditBuffer.from_log(BytesSource(b"abcd"), log)       # another original size
        with self.assertRaises(ValueError):
            EditBuffer.from_log(BytesSource(b"abc"), log[:4] + b"\x02" + log[5:])
        with self.assertRaises(ValueError):
            EditBuffer.from_log(BytesSource(b"abc"), b"NOPE\x01\x03")
        with self.assertRaises(ValueError):
            EditBuffer.from_log(BytesSource(b"abc"), log[:-2])  # truncated
        with self.assertRaises(ValueError):
            EditBuffer(BytesSource(b"abc")).apply_records(b"\x01\x09")  # unknown op
        with self.assertRaises(ValueError):
            buf.edit(10, 0, b"x")

    def test_multi_record_constant_and_varied(self):
        buf = EditBuffer(BytesSource(b"a-b-c-d"))
        buf.replace_many([1, 1, 3, 1, 5, 1], b"+")
        self.assertEqual(_text(buf), b"a+b+c+d")
        buf.replace_many([0, 1, 2, 1], [b"AA", b""])
        self.assertEqual(_text(buf), b"AA+b+c+d"[:2] + b"+" + b"+c+d")
        rep = EditBuffer.from_log(BytesSource(b"a-b-c-d"), buf.log.export())
        self.assertEqual(_text(rep), _text(buf))
        self.assertTrue(buf.undo())
        self.assertEqual(_text(buf), b"a+b+c+d")
        self.assertTrue(buf.undo())
        self.assertEqual(_text(buf), b"a-b-c-d")
        with self.assertRaises(ValueError):
            buf.replace_many([3, 1, 1, 1], b"x")             # not ascending
        self.assertFalse(buf.replace_many([], b"x"))

    def test_modified_and_saved_mark(self):
        buf = EditBuffer(BytesSource(b"abc"))
        self.assertFalse(buf.modified)
        buf.edit(0, 0, b"1")
        self.assertTrue(buf.modified)
        buf.mark_saved()
        self.assertFalse(buf.modified)
        buf.edit(0, 0, b"2")
        self.assertTrue(buf.modified)
        buf.undo()
        self.assertFalse(buf.modified)
        buf.undo()
        self.assertTrue(buf.modified)
        buf.redo()
        self.assertFalse(buf.modified)
        rep = EditBuffer.from_log(BytesSource(b"abc"), buf.log.export())
        self.assertFalse(rep.modified)


class PieceTests(unittest.TestCase):
    def test_typing_at_the_end_grows_one_piece(self):
        buf = EditBuffer(BytesSource(b"hello"))
        for ch in b"world":
            buf.edit(buf.size, 0, bytes([ch]), new_group=False)
        self.assertEqual(buf.pieces, 2)
        self.assertEqual(_text(buf), b"helloworld")
        self.assertEqual(buf.undo_depth, 1)

    def test_many_pieces_split_into_blocks(self):
        buf = EditBuffer(BytesSource(b"." * 10000))
        rng = random.Random(1)
        model = bytearray(b"." * 10000)
        for i in range(3000):
            p = rng.randint(0, buf.size)
            buf.edit(p, 0, b"%x" % (i % 16))
            model[p:p] = b"%x" % (i % 16)
        self.assertGreater(len(buf._blen), 10)
        self.assertTrue(all(len(b) <= 2 * editbuf.BLOCK for b in buf._st))
        self.assertEqual(_text(buf), bytes(model))
        # delete across many blocks
        buf.edit(100, buf.size - 200, b"")
        del model[100:len(model) - 100]
        self.assertEqual(_text(buf), bytes(model))
        while buf.undo():
            pass
        self.assertEqual(_text(buf), b"." * 10000)

    def test_delete_everything_and_type_again(self):
        buf = EditBuffer(BytesSource(b"abc\n"))
        buf.edit(0, 4, b"")
        self.assertEqual(buf.size, 0)
        self.assertEqual(buf.read(0, 10), b"")
        self.assertEqual(buf.line_count(), 1)
        buf.edit(0, 0, b"x\ny")
        self.assertEqual(_text(buf), b"x\ny")
        self.assertEqual(buf.line_count(), 2)
        empty = EditBuffer(BytesSource(b""))
        empty.edit(0, 0, b"new")
        self.assertEqual(_text(empty), b"new")

    def test_edits_do_not_copy_the_original(self):
        src = SynthSource(1 << 30)
        buf = EditBuffer(src)
        buf.edit(buf.size, 0, b"tail")
        buf.edit(0, 10, b"")
        buf.edit(1 << 29, 5, b"MID")
        self.assertLess(src.bytes_read, 1 << 17)
        self.assertEqual(buf.read(buf.size - 4, 4), b"tail")
        self.assertEqual(len(buf.add), 7)


class LineCountTests(unittest.TestCase):
    def test_counts_and_line_starts_follow_edits(self):
        data = b"".join(b"line %d\r\n" % i for i in range(1, 501))
        buf = EditBuffer(BytesSource(data))
        self.assertEqual(buf.line_count(), 501)
        self.assertEqual(buf.line_start(1), 0)
        self.assertEqual(buf.line_start(3), data.index(b"line 3\r"))
        buf.edit(data.index(b"line 10\r"), 0, b"A\nB\nC\n")
        self.assertEqual(buf.line_count(), 504)
        self.assertEqual(buf.read(buf.line_start(11), 2), b"B\n")
        self.assertEqual(buf.read(buf.line_start(13), 7), b"line 10")
        self.assertEqual(buf.line_of(buf.line_start(13) + 3), 13)
        self.assertEqual(buf.line_start(10 ** 6), buf.line_start(504))

    def test_a_large_original_needs_the_count_job(self):
        line = b"0123456789abcdef" * 4 + b"\n"           # 65 bytes
        src = SynthSource(8 << 20, line)
        buf = EditBuffer(src)
        self.assertIs(buf.line_of(buf.size), UNCOUNTED)
        self.assertEqual(buf.line_of(1000), 1000 // 65 + 1)   # near the start: counted at once
        job = buf.count_job()
        self.assertIsInstance(job, LineCountJob)
        steps = 0
        while not job.step(0.0):
            steps += 1
        self.assertGreater(steps, 1)                          # in slices
        n = (8 << 20) // 65
        self.assertEqual(buf.newlines_before(buf.size), n)
        self.assertEqual(buf.line_start(n), (n - 1) * 65)
        # an edit in the middle keeps the counts it does not touch
        buf.edit(4 << 20, 0, b"\n\n")
        self.assertEqual(buf.newlines_before(buf.size), n + 2)
        self.assertEqual(buf.count_job().done, True)


class CountBudgetTests(unittest.TestCase):
    def test_a_query_reads_a_bounded_amount_and_the_job_does_the_rest(self):
        line = b"0123456789abcdef" * 4 + b"\n"
        src = SynthSource(64 << 20, line)
        buf = EditBuffer(src)
        rng = random.Random(4)
        for i in range(2000):
            buf.edit(rng.randint(0, buf.size), 0, b"\n")      # pieces of ~32 KiB
        src.bytes_read = 0
        self.assertIs(buf.line_of(buf.size - 10), UNCOUNTED)
        self.assertLessEqual(src.bytes_read, editbuf.COUNT_BUDGET + (1 << 16))
        job = buf.count_job()
        while not job.step(0.0):
            pass
        n = buf.newlines_before(buf.size)
        self.assertEqual(n, (64 << 20) // 65 + 2000)
        src.bytes_read = 0
        self.assertEqual(buf.line_of(buf.size), n + 1)
        self.assertEqual(src.bytes_read, 0)                 # all counted now
        # a later split of a counted piece uses the chunk counts
        buf.edit(40 << 20, 0, b"x")
        self.assertEqual(buf.newlines_before(buf.size), n)

    def test_the_job_survives_edits_between_slices(self):
        src = SynthSource(20 << 20, b"x" * 99 + b"\n")
        buf = EditBuffer(src)
        job = buf.count_job()
        job.step(0.0)
        buf.edit(15 << 20, 0, b"\n\n")
        buf.edit(100, 50, b"")
        while not job.step(0.0):
            pass
        self.assertEqual(buf.newlines_before(buf.size), (20 << 20) // 100 + 2)


class PendingTests(unittest.TestCase):
    def test_edits_never_wait_reads_report_pending(self):
        data = b"".join(b"r%04d\n" % i for i in range(400))
        src = _remote(data)
        buf = EditBuffer(src)
        buf.edit(100, 0, b"X")
        buf.edit(buf.size, 0, b"END")
        buf.edit(10, 30, b"")
        buf.undo()
        buf.redo()
        self.assertIs(buf.read(0, 50), PENDING)
        self.assertTrue(src.asked)
        self.assertIs(buf.newlines_before(buf.size), PENDING)
        while buf.read(0, buf.size) is PENDING:
            src.deliver_all()
        model = bytearray(data)
        model[100:100] = b"X"
        model += b"END"
        del model[10:40]
        self.assertEqual(_text(buf), bytes(model))
        self.assertEqual(buf.newlines_before(buf.size), model.count(b"\n"))

    def test_save_and_replace_all_wait_for_blocks(self):
        data = b"".join(b"key%d = value\n" % i for i in range(300))
        src = _remote(data, block=128)
        buf = EditBuffer(src)
        buf.edit(0, 0, b"# head\n")
        out = []
        job = buf.save_job(out.append, chunk=200)
        self.assertFalse(job.step(1.0))
        self.assertTrue(job.waiting)
        while not job.done:
            src.deliver_all()
            job.step(1.0)
        self.assertEqual(b"".join(out), b"# head\n" + data)
        rj = ReplaceAllJob(buf, needle=b"value", repl=b"v")
        rounds = 0
        while not rj.step(1.0):
            if rj.waiting:
                src.deliver_all()
            rounds += 1
        self.assertEqual(rj.count, 300)
        self.assertEqual(_text(buf), b"# head\n" + data.replace(b"value", b"v"))


class SaveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="conui-editbuf-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_streams_in_chunks_from_a_snapshot(self):
        orig = bytes(range(256)) * 400
        buf = EditBuffer(BytesSource(orig))
        buf.edit(5000, 100, b"<edit>")
        want = _text(buf)
        writes = []
        job = buf.save_job(writes.append, chunk=4096)
        job.step(0.0)
        buf.edit(0, 0, b"later")                 # editing goes on
        while not job.step(0.0):
            pass
        self.assertEqual(b"".join(writes), want)
        self.assertTrue(all(len(w) <= 4096 + 6 for w in writes))
        self.assertGreater(len(writes), 10)
        self.assertEqual(job.written, len(want))
        buf.mark_saved(job.gid)
        self.assertTrue(buf.modified)             # "later" came after the snapshot
        buf.undo()
        self.assertFalse(buf.modified)

    def test_writer_with_close_and_abort(self):
        class W(object):
            def __init__(self):
                self.data, self.closed, self.aborted = bytearray(), 0, 0

            def write(self, d):
                self.data += d

            def close(self):
                self.closed += 1

            def abort(self):
                self.aborted += 1

        buf = EditBuffer(BytesSource(b"abc\r\ndef\r\n"))
        w = W()
        job = buf.save(w)
        self.assertTrue(job.done)
        self.assertEqual((bytes(w.data), w.closed, w.aborted), (b"abc\r\ndef\r\n", 1, 0))

        class Full(W):
            def write(self, d):
                raise OSError(28, "No space left on device")

        f = Full()
        job = buf.save(f)
        self.assertTrue(job.done)
        self.assertIsInstance(job.error, OSError)
        self.assertEqual((f.closed, f.aborted), (0, 1))
        w2 = W()
        job = buf.save_job(w2, chunk=2)
        job.step(0.0)
        job.cancel()
        self.assertEqual(w2.aborted, 1)

    def test_file_sink_replaces_atomically(self):
        path = os.path.join(self.tmp, "f.txt")
        with open(path, "wb") as fh:
            fh.write(b"old\n")
        buf = EditBuffer(BytesSource(b"old\n"))
        buf.edit(0, 3, b"new")
        job = buf.save(FileSink(path))
        self.assertTrue(job.done and job.error is None)
        with open(path, "rb") as fh:
            self.assertEqual(fh.read(), b"new\n")
        self.assertEqual(os.listdir(self.tmp), ["f.txt"])
        sink = FileSink(path)
        sink.write(b"partial")
        sink.abort()
        with open(path, "rb") as fh:
            self.assertEqual(fh.read(), b"new\n")
        self.assertEqual(os.listdir(self.tmp), ["f.txt"])

    def _write(self, name, data=b"old\n", mode=None):
        path = os.path.join(self.tmp, name)
        with open(path, "wb") as fh:
            fh.write(data)
        if mode is not None:
            os.chmod(path, mode)
        return path

    def test_file_sink_temp_name_is_not_the_pid(self):
        path = self._write("f.txt")
        planted = "%s.tmp-%d" % (path, os.getpid())
        with open(planted, "wb") as fh:
            fh.write(b"planted")
        sink = FileSink(path)
        self.assertNotEqual(sink.tmp, planted)
        self.assertEqual(os.path.dirname(sink.tmp), os.path.dirname(os.path.realpath(path)))
        sink.write(b"new\n")
        sink.close()
        with open(planted, "rb") as fh:
            self.assertEqual(fh.read(), b"planted")
        with open(path, "rb") as fh:
            self.assertEqual(fh.read(), b"new\n")
        # two sinks on one path never share a temp file
        a, b = FileSink(path), FileSink(path)
        self.assertNotEqual(a.tmp, b.tmp)
        a.abort()
        b.abort()

    @unittest.skipIf(os.name == "nt", "POSIX file modes")
    def test_file_sink_keeps_private_mode_during_and_after(self):
        path = self._write("secret.txt", mode=0o600)
        sink = FileSink(path)
        sink.write(b"first")
        self.assertEqual(os.stat(sink.tmp).st_mode & 0o7777, 0o600)
        sink.write(b"second")
        sink.close()
        self.assertEqual(os.stat(path).st_mode & 0o7777, 0o600)
        # a looser target keeps its looser mode
        path2 = self._write("open.txt", mode=0o640)
        sink = FileSink(path2)
        sink.write(b"x")
        self.assertEqual(os.stat(sink.tmp).st_mode & 0o7777, 0o640)
        sink.close()
        self.assertEqual(os.stat(path2).st_mode & 0o7777, 0o640)

    @unittest.skipIf(os.name == "nt", "POSIX symlinks")
    def test_file_sink_writes_through_a_symlink(self):
        real = self._write("real.txt")
        link = os.path.join(self.tmp, "link.txt")
        os.symlink(real, link)
        sink = FileSink(link)
        self.assertEqual(os.path.dirname(sink.tmp), os.path.dirname(os.path.realpath(real)))
        sink.write(b"through\n")
        sink.close()
        self.assertTrue(os.path.islink(link))
        with open(real, "rb") as fh:
            self.assertEqual(fh.read(), b"through\n")

    @unittest.skipIf(os.name == "nt", "POSIX file modes")
    def test_file_sink_new_file_gets_umask_mode(self):
        old = os.umask(0o027)
        try:
            editbuf._UMASK = 0o027          # the sink reads the umask once at import
            path = os.path.join(self.tmp, "new.txt")
            sink = FileSink(path)
            sink.write(b"hi")
            self.assertEqual(os.stat(sink.tmp).st_mode & 0o7777, 0o600)
            sink.close()
            self.assertEqual(os.stat(path).st_mode & 0o7777, 0o666 & ~0o027)
        finally:
            os.umask(old)
            editbuf._UMASK = old

    @unittest.skipIf(os.name == "nt", "POSIX file modes")
    def test_file_sink_failed_mode_change_aborts_the_save(self):
        path = self._write("f.txt", mode=0o600)

        def boom(fd, mode):
            raise PermissionError(1, "Operation not permitted")

        real = os.fchmod
        os.fchmod = boom
        try:
            with self.assertRaises(OSError):
                FileSink(path)
        finally:
            os.fchmod = real
        self.assertEqual(os.listdir(self.tmp), ["f.txt"])

    def test_file_sink_failed_rename_keeps_the_original(self):
        path = self._write("f.txt")
        sink = FileSink(path)
        sink.write(b"new\n")
        real = os.replace

        def boom(src, dst):
            raise OSError(5, "Input/output error")

        os.replace = boom
        try:
            with self.assertRaises(OSError):
                sink.close()
        finally:
            os.replace = real
        sink.abort()
        with open(path, "rb") as fh:
            self.assertEqual(fh.read(), b"old\n")
        self.assertEqual(os.listdir(self.tmp), ["f.txt"])

    def test_file_sink_abort_leaves_nothing_behind(self):
        path = os.path.join(self.tmp, "never.txt")
        sink = FileSink(path)
        sink.write(b"partial")
        sink.abort()
        self.assertEqual(os.listdir(self.tmp), [])

    @unittest.skipUnless(os.name == "nt", "Windows rename over an open file")
    def test_file_sink_replaces_a_file_that_is_open(self):
        import ctypes
        from ctypes import wintypes
        path = self._write("held.txt")
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateFileW.restype = wintypes.HANDLE
        k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                    wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD,
                                    wintypes.HANDLE]
        # GENERIC_READ, FILE_SHARE_READ|WRITE|DELETE, OPEN_EXISTING
        h = k32.CreateFileW(path, 0x80000000, 7, None, 3, 0x80, None)
        self.assertNotEqual(h, wintypes.HANDLE(-1).value)
        try:
            sink = FileSink(path)
            sink.write(b"new\n")
            sink.close()
        finally:
            k32.CloseHandle(wintypes.HANDLE(h))
        with open(path, "rb") as fh:
            self.assertEqual(fh.read(), b"new\n")
        self.assertEqual(os.listdir(self.tmp), ["held.txt"])

    @unittest.skipUnless(os.name == "nt", "a file that is open and shares no delete")
    def test_file_sink_waits_a_moment_for_another_program(self):
        path = self._write("held.txt")
        sink = FileSink(path)
        sink.write(b"new\n")
        other = open(path, "rb")
        timer = threading.Timer(0.2, other.close)
        timer.start()
        try:
            sink.close()
        finally:
            timer.join()
        with open(path, "rb") as fh:
            self.assertEqual(fh.read(), b"new\n")
        self.assertEqual(os.listdir(self.tmp), ["held.txt"])
        # one that stays is an error in the end, and nothing is left over
        sink = FileSink(path)
        sink.PATIENCE = 0.1
        sink.write(b"later\n")
        with open(path, "rb") as other:
            with self.assertRaises(PermissionError):
                sink.close()
            sink.abort()
            self.assertEqual(other.read(), b"new\n")
        self.assertEqual(os.listdir(self.tmp), ["held.txt"])

    @unittest.skipUnless(os.name == "nt", "a file that is open and shares no delete")
    def test_a_failed_save_of_a_read_only_file_leaves_nothing(self):
        path = self._write("held.txt")
        with open(path, "rb") as fh:
            was = fh.read()
        os.chmod(path, 0o444)
        self.addCleanup(os.chmod, path, 0o666)
        sink = FileSink(path)
        sink.PATIENCE = 0.1
        sink.write(b"new\n")
        with open(path, "rb") as other:
            with self.assertRaises(PermissionError):
                sink.close()
            sink.abort()
            self.assertEqual(other.read(), was)
        self.assertEqual(os.listdir(self.tmp), ["held.txt"])
        self.assertFalse(os.stat(path).st_mode & 0o200)


class ReplaceAllTests(unittest.TestCase):
    def test_literal_in_slices_one_undo_group(self):
        data = b"".join(b"item %d: foo bar foo\n" % i for i in range(5000))
        buf = EditBuffer(BytesSource(data))
        job = ReplaceAllJob(buf, needle=b"foo", repl=b"QUUX", chunk=4096)
        n = 0
        while not job.step(0.0):
            n += 1
            self.assertEqual(_text(buf), data) if n % 500 == 0 else None
        self.assertGreater(n, 5)
        self.assertEqual(job.count, 10000)
        self.assertEqual(_text(buf), data.replace(b"foo", b"QUUX"))
        self.assertEqual(buf.undo_depth, 1)
        buf.undo()
        self.assertEqual(_text(buf), data)
        rep = EditBuffer.from_log(BytesSource(data), buf.log.export())
        self.assertEqual(_text(rep), data)
        self.assertEqual(rep.redo_depth, 1)
        rep.redo()
        self.assertEqual(_text(rep), data.replace(b"foo", b"QUUX"))

    def test_regex_template_and_matches_across_chunks(self):
        data = b"".join(b"%05d=%s;" % (i, b"x" * (i % 7)) for i in range(3000))
        buf = EditBuffer(BytesSource(data))
        rx = re.compile(rb"(\d+)=(x*);")
        job = ReplaceAllJob(buf, regex=rx, repl=rb"\2:\1|", template=True, chunk=4096)
        while not job.step(0.0):
            pass
        self.assertEqual(_text(buf), rx.sub(rb"\2:\1|", data))
        self.assertEqual(job.count, 3000)

    def test_cancel_and_change_leave_the_text(self):
        data = b"ab" * 100000
        buf = EditBuffer(BytesSource(data))
        job = ReplaceAllJob(buf, needle=b"b", repl=b"c", chunk=4096)
        job.step(0.0)
        self.assertGreater(job.progress, 0.0)
        job.cancel()
        self.assertEqual(_text(buf), data)
        self.assertEqual(buf.undo_depth, 0)
        job = ReplaceAllJob(buf, needle=b"b", repl=b"c", chunk=4096)
        job.step(0.0)
        buf.edit(0, 0, b"!")
        self.assertTrue(job.step(0.0))
        self.assertEqual(job.error, "changed")
        self.assertEqual(_text(buf), b"!" + data)


class SniffAndSourceTests(unittest.TestCase):
    def test_sniff(self):
        self.assertEqual(sniff(b"a\r\nb\r\nc\n")["newline"], "\r\n")
        self.assertTrue(sniff(b"a\r\nb\r\nc\n")["mixed"])
        self.assertFalse(sniff(b"a\nb\n")["mixed"])
        self.assertEqual(sniff("caf\u00e9 au lait".encode("latin-1"))["encoding"], "latin-1")
        self.assertEqual(sniff("caf\u00e9".encode() + b"\xe2\x82")["encoding"], "utf-8")
        self.assertEqual(sniff(b"\xef\xbb\xbfx")["bom"], 3)
        self.assertTrue(sniff(b"\xff\xfex\x00")["utf16"])
        self.assertTrue(sniff(b"\tif x:\n\t\ty\n  z\n")["tabs"])

    def test_buffer_source_forwards_and_reads(self):
        orig = BytesSource(b"abc")
        buf = EditBuffer(orig)
        bs = BufferSource(buf)
        seen = []
        bs.subscribe(lambda s, w: seen.append(w))
        buf.edit(1, 1, b"XYZ")
        self.assertEqual(bs.size, 5)
        self.assertEqual(bs.read(0, 10), b"aXYZc")
        orig.append(b"d")
        self.assertEqual(seen, ["size"])
        bs.close()


class ImportTests(unittest.TestCase):
    def test_editbuf_and_syntax_load_no_ui(self):
        env = dict(os.environ)
        env["PYTHONPATH"] = REPO + os.pathsep + env.get("PYTHONPATH", "")
        code = ("import sys, json, console_ui.editbuf, console_ui.syntax\n"
                "console_ui.syntax.get_language(filename='x.py').name\n"
                "print(json.dumps(sorted(m for m in sys.modules if m.startswith('console_ui'))))")
        out = subprocess.run([sys.executable, "-c", code], cwd=REPO, env=env,
                             capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        loaded = set(json.loads(out.stdout))
        self.assertTrue({"console_ui.bytesource", "console_ui.editbuf",
                         "console_ui.syntax"} <= loaded, loaded)
        ui = {"console_ui." + m for m in ("app", "widgets", "screen", "themes", "menus",
                                          "forms", "transport", "keyboard", "i18n")}
        self.assertFalse(loaded & ui, sorted(loaded & ui))


if __name__ == "__main__":
    unittest.main()
