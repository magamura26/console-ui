"""Bounded read-only archive access. No member is extracted to disk."""

import os
import stat
import tarfile
import zipfile
from pathlib import PureWindowsPath
from console_ui.bytesource import BytesSource

LIMIT = 8 * 1024 * 1024


def looks_like_archive(sample):
    """Whether the first bytes are those of a ZIP or an uncompressed TAR."""
    if sample[:4] in (b"PK\x03\x04", b"PK\x05\x06"):
        return True
    try:
        # The header carries a checksum, so other data does not pass.
        tarfile.TarInfo.frombuf(sample[:512], "utf-8", "surrogateescape")
    except (tarfile.HeaderError, ValueError):
        return False
    return True


def allowed(name, size):
    p = PureWindowsPath(name)
    return bool(p.parts) and not p.anchor and ".." not in p.parts and 0 <= size <= LIMIT


def member(path, choose):
    if not os.path.isfile(path) or os.path.getsize(path) > 64 * 1024 * 1024:
        raise ValueError("Choose a regular archive up to 64 MiB")
    zipped = zipfile.is_zipfile(path)
    if not zipped and not str(path).lower().endswith(".tar"):
        raise ValueError("Expected ZIP or uncompressed TAR")
    with zipfile.ZipFile(path) if zipped else tarfile.open(path, "r:") as archive:
        entries = []
        for i, item in enumerate(archive.infolist() if zipped else archive):
            if i >= 4096:
                raise ValueError("Archive exceeds 4096 entries")
            if zipped:
                kind = stat.S_IFMT(item.external_attr >> 16)
                if item.is_dir() or kind not in (0, stat.S_IFREG) or item.flag_bits & 1:
                    continue
                name, size = item.filename, item.file_size
            else:
                if not item.isfile() or item.issparse():
                    continue
                name, size = item.name, item.size
            if allowed(name, size):
                entries.append((name, item))
        if not entries:
            raise ValueError("No readable regular members up to 8 MiB")
        idx = choose([n for n, _ in entries])
        if idx is None:
            return
        name, item = entries[idx]
        with archive.open(item) if zipped else archive.extractfile(item) as stream:
            data = stream.read(LIMIT + 1)
        if len(data) > LIMIT:
            raise ValueError("Member exceeds 8 MiB")
        return f"{path}!/{name}", BytesSource(data)
