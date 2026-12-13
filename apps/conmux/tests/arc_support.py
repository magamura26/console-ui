"""Test helpers for archives (F5), Linux only: build archives (also
hostile ones) under a fresh temp directory.

    t = ArcTree()                        # a temp dir, removed by t.close()
    src = t.sample()                     # a tree with odd names, links, a sparse file
    p = t.tar(src, "tar.gz")             # pack it with tarfile
    p = t.zipw([(b"a/b", b"data", 0o100644)])   # with archives.ZipWriter (raw names)
"""
import gzip
import hashlib
import io
import os
import shutil
import stat
import struct
import tarfile
import tempfile
import zlib

from conmux import archives as A

T0 = 1700000000 * 10 ** 9


def sha(data):
    return hashlib.sha256(data).hexdigest()


def file_sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(1 << 20)
            if not b:
                return h.hexdigest()
            h.update(b)


def tree_digest(root):
    """``{rel bytes: ("f", sha, mode) | ("d", mode) | ("l", target)}`` of a
    tree (no symbolic link followed)."""
    out = {}
    broot = os.fsencode(root)
    for dirpath, dirs, files in os.walk(broot):
        for n in dirs + files:
            p = os.path.join(dirpath, n)
            rel = os.path.relpath(p, broot)
            st = os.lstat(p)
            if stat.S_ISLNK(st.st_mode):
                out[rel] = ("l", os.readlink(p))
            elif stat.S_ISDIR(st.st_mode):
                out[rel] = ("d", stat.S_IMODE(st.st_mode))
            elif stat.S_ISREG(st.st_mode):
                out[rel] = ("f", file_sha(p), stat.S_IMODE(st.st_mode))
            else:
                out[rel] = ("?", stat.S_IFMT(st.st_mode))
    return out


class ArcTree(object):
    def __init__(self, prefix="conmux-arc-"):
        self.root = tempfile.mkdtemp(prefix=prefix, dir="/tmp")
        self.broot = os.fsencode(self.root)

    def close(self):
        for dirpath, dirs, files in os.walk(self.root):
            for d in dirs:
                try:
                    os.chmod(os.path.join(dirpath, d), 0o700, follow_symlinks=False)
                except (OSError, NotImplementedError):
                    pass
        shutil.rmtree(self.root, ignore_errors=True)

    def path(self, *parts):
        return os.path.join(self.broot, *[os.fsencode(p) for p in parts])

    def write(self, rel, data, mode=None):
        p = self.path(rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(data)
        if mode is not None:
            os.chmod(p, mode)
        return p

    def sample(self, name="src"):
        """A tree with names holding spaces, quotes, a newline and bytes
        that are not UTF-8, an empty directory, symbolic links, a sparse
        file and a file of a few hundred KiB."""
        top = self.path(name)
        os.makedirs(top)
        self.write(name + "/plain.txt", b"hello\n" * 100)
        self.write(name + "/with space 'and' \"quotes\".txt", b"quoted\n")
        self.write(name + "/new\nline", b"newline name\n")
        p = os.path.join(top, b"bad-\xff\xfe-utf8")
        with open(p, "wb") as f:
            f.write(b"raw bytes name\n")
        os.makedirs(os.path.join(top, b"empty dir"))
        os.makedirs(os.path.join(top, b"sub", b"deeper"))
        self.write(name + "/sub/deeper/data.bin", os.urandom(300000))
        self.write(name + "/sub/mode.sh", b"#!/bin/sh\n", 0o750)
        os.symlink(b"sub/deeper/data.bin", os.path.join(top, b"link-rel"))
        os.symlink(b"/nonexistent/target", os.path.join(top, b"link-dangling"))
        sp = os.path.join(top, b"sparse.img")
        with open(sp, "wb") as f:
            f.seek(5 << 20)
            f.write(b"end of sparse\n")
        return top

    def tar(self, src, fmt, name=None, arcname=None):
        mode = {"tar": "w", "tar.gz": "w:gz", "tar.bz2": "w:bz2", "tar.xz": "w:xz"}[fmt]
        p = self.path(name or ("arc." + fmt))
        with tarfile.open(p, mode, format=tarfile.PAX_FORMAT, encoding="utf-8",
                          errors="surrogateescape") as t:
            t.add(os.fsdecode(src), arcname or os.fsdecode(os.path.basename(src)))
        return p

    def tar_members(self, members, fmt="tar", name=None):
        """A tar from ``[(name bytes, type, data or link, mode)]`` where type
        is a tarfile type constant."""
        mode = {"tar": "w", "tar.gz": "w:gz", "tar.bz2": "w:bz2", "tar.xz": "w:xz"}[fmt]
        p = self.path(name or ("m." + fmt))
        with tarfile.open(p, mode, format=tarfile.PAX_FORMAT, encoding="utf-8",
                          errors="surrogateescape") as t:
            for nm, typ, data, md in members:
                ti = tarfile.TarInfo(os.fsdecode(nm))
                ti.type = typ
                ti.mode = md
                ti.mtime = T0 // 10 ** 9
                if typ in (tarfile.SYMTYPE, tarfile.LNKTYPE):
                    ti.linkname = os.fsdecode(data)
                    t.addfile(ti)
                elif typ == tarfile.REGTYPE:
                    ti.size = len(data)
                    t.addfile(ti, io.BytesIO(data))
                else:
                    t.addfile(ti)
        return p

    def zipw(self, members, name="w.zip"):
        """A zip from ``[(name bytes, data, mode)]`` through ZipWriter."""
        p = self.path(name)
        with open(p, "wb") as f:
            z = A.ZipWriter(f)
            for nm, data, md in members:
                z.add_bytes(nm, data, md, T0, 8 if len(data) > 64 else 0)
            z.close()
        return p

    def gz(self, data, name="single.txt.gz"):
        p = self.path(name)
        with gzip.open(p, "wb") as f:
            f.write(data)
        return p


def raw_zip(entries, comment=b""):
    """Bytes of a zip whose central directory says what ``entries`` say:
    ``[(name, data, central_overrides)]``; overrides may set ``hoff`` (point
    at another member's local header), ``usize``, ``csize``, ``flag``,
    ``method``. Deflated data unless ``method`` 0."""
    out = bytearray()
    cds = []
    for name, data, ov in entries:
        method = ov.get("method", 8)
        comp = data
        if method == 8:
            c = zlib.compressobj(9, zlib.DEFLATED, -15)
            comp = c.compress(data) + c.flush()
        crc = zlib.crc32(data)
        hoff = len(out)
        out += struct.pack("<4sHHHHHIIIHH", b"PK\x03\x04", 20, ov.get("flag", 0), method, 0, 0x5021,
                           crc, len(comp), len(data), len(name), 0) + name + comp
        cds.append((name, method, crc, ov.get("csize", len(comp)), ov.get("usize", len(data)),
                    ov.get("hoff", hoff), ov.get("flag", 0), ov.get("mode", 0o100644)))
    cd_off = len(out)
    for name, method, crc, csize, usize, hoff, flag, mode in cds:
        out += struct.pack("<4sHHHHHHIIIHHHHHII", b"PK\x01\x02", 0x031E, 20, flag, method, 0, 0x5021,
                           crc, csize, usize, len(name), 0, 0, 0, 0, mode << 16, hoff) + name
    cd_size = len(out) - cd_off
    out += struct.pack("<4sHHHHIIH", b"PK\x05\x06", 0, 0, len(cds), len(cds), cd_size, cd_off,
                       len(comment)) + comment
    return bytes(out)
