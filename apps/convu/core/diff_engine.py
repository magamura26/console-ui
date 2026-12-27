"""Bounded snapshots for DiffView. A limit failure leaves both files browsable."""

from collections import Counter

from .document import RELEASED, trouble

MAX_TEXT = 2 * 1024 * 1024


def snapshot(doc, limit):
    buf = getattr(doc, "buffer", None)
    if buf is not None:
        if buf.size > limit:
            raise ValueError("Buffer exceeds comparison limit")
        return buf.read(0, buf.size)
    source = doc.source
    source.refresh()
    if doc.partial:
        raise ValueError(RELEASED)
    size = source.size
    if size > limit:
        raise ValueError("File exceeds comparison limit")
    data = source.read(0, size)
    source.refresh()
    if data is None:
        raise ValueError(trouble(source) or "File is not fully available yet")
    if len(data) != size or source.size != size:
        raise ValueError("File changed during comparison")
    return data


def lines(data, encoding):
    if data.count(b"\n") > 20000:
        raise ValueError("Too many lines")
    parts = data.split(b"\n")
    if len(parts) > 20001 or (len(parts) == 20001 and parts[-1]):
        raise ValueError("Too many lines")
    result = []
    for i, raw in enumerate(parts):
        if len(raw) > 16384:
            raise ValueError("Line exceeds 16 KiB")
        last = i == len(parts) - 1
        if last and not raw:
            break
        # Escape our marker as well, so literal text cannot mask a change.
        text = raw.decode(encoding)
        result.append(
            "".join(c if c.isprintable() and c != "␛" else f"␛{ord(c):02x}" for c in text)
            + ("␛EOF" if last else "")
        )
    return result


def check_cost(a, b):
    # Bound candidate matches for repetitive input before SequenceMatcher runs.
    if a != b:
        ca, cb = Counter(a), Counter(b)
        if sum(n * cb[k] for k, n in ca.items()) > 1000000:
            raise ValueError("Too many repeated lines")
