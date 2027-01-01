"""The helper process that draws SVG files for ``console_ui._svg``.

    python -I -S -B -X utf8 _svg_helper.py <file of the module console_ui_svg>

An SVG can come from anywhere. What it can do to the compiled code that draws
it, it does to this process: it has no window, no terminal and no network, a
bound for its memory, and the app ends it when it takes too long.

This file is run, not imported, there: it needs the standard library alone.
The app imports it for the frames and the numbers below, which both sides need.

Frames, all numbers little endian. The app asks on stdin:

    0  4  b"SVG?"
    4  u32  number of the request, as the app counts them
    8  u32  what is wanted: 1 the size of the picture, 2 a box, 3 a part
    12 u32  width in pixels, of the box or of the part
    16 u32  height
    20 u32  bytes of the file, which come after this head
    24 f64  x, y, width, height of the part, in the units of the picture
    56 f64  seconds the drawing may take
    64      the file

and gets on stdout:

    0  4  b"SVG="
    4  u32  number of the request, 0 for the first frame of all
    8  u32  0: drawn. 1 and up: refused, by the place in ``REASONS``.
            ``READY``: the module is loaded. ``BROKEN``: it cannot be
    12 u32  width of the picture; ``READY``: the interface of the module;
            ``DAMAGED``: the line of the file
    16 u32  height of the picture; ``DAMAGED``: the column
    20 u32  1: text is not drawn, 2: pictures inside it are not drawn
    24 f64  own width and height of the picture
    40      width * height * 4 bytes, red, green, blue, alpha, when drawn

No text goes back: what the module says is one of ``REASONS``.
"""
import os
import struct
import sys

ASK, ANSWER = b"SVG?", b"SVG="
REQUEST = struct.Struct("<4s5I5d")
REPLY = struct.Struct("<4s5I2d")
OWN, BOX, PART = 1, 2, 3
NO_TEXT, NO_PICTURES = 1, 2

#: What this process may have at most. In MiB: 768 for the layers of a picture
#: (``MAX_LAYERS`` in ``rust/conui-svg/src/cost.rs``), 192 for fonts
#: (``MAX_FONT_BYTES``), 128 for its pixels, twice for a moment, 512 for the
#: trees and outlines made of a file, 192 for the interpreter, the file, the
#: stack of 64 and what lies between them.
MEMORY = (768 + 192 + 128 + 512 + 192) << 20

_BOUND = "SVG is past a bound: "
#: Everything the module says of a file (``rust/conui-svg/src``). The place in
#: this list, from 1 on, is what goes over the pipe.
REASONS = (
    "SVG cannot be drawn",
    "SVG takes too long to draw",
    "SVG is damaged",
    "SVG is not UTF-8 text",
    "SVG has no size",
    "SVG has no such part",
    "SVG refers to itself",
    "SVG is asked for at a size past the bound",
    _BOUND + "more than 8 MiB",
    _BOUND + "more than 600000 nodes",
    _BOUND + "elements too deep inside one another",
    _BOUND + "more than 250000 elements",
    _BOUND + "its references grow to too many elements",
    _BOUND + "its references grow to too many attributes",
    _BOUND + "its references grow to too many copies",
    _BOUND + "its references grow too large",
    _BOUND + "its style sheet takes too long",
    _BOUND + "its entities grow too large",
    _BOUND + "its sizes grow too large",
    _BOUND + "its outlines have too many points",
    _BOUND + "its elements inherit too much",
    _BOUND + "the name of an entity is too long",
    _BOUND + "too many name spaces",
    _BOUND + "too many attributes in one element",
    _BOUND + "too many references",
    _BOUND + "too many references in one value",
    _BOUND + "too many colours in one gradient",
    _BOUND + "too much text",
    _BOUND + "a number in it is too large",
    _BOUND + "a name in it is too long",
    _BOUND + "a style in it takes too long",
    _BOUND + "a filter in it has too many steps",
    _BOUND + "a filter in it draws another element",
    _BOUND + "a matrix in a filter is too large",
    _BOUND + "it takes too long to draw",
    _BOUND + "it takes too much memory to draw",
    _BOUND + "something in it is too large or too far out",
)
UNKNOWN, LATE, DAMAGED = 1, 2, 3
READY, BROKEN = 1000, 1001


def refusal(said):
    """``(code, line, column)`` for what the module says."""
    if said in REASONS:
        return REASONS.index(said) + 1, 0, 0
    if said.startswith(REASONS[DAMAGED - 1]):
        # "... at 3:14"; what stands before that may quote the file
        line, colon, column = said.rpartition(" at ")[2].partition(":")
        if colon and all(n.isascii() and n.isdigit() and len(n) < 9 for n in (line, column)):
            return DAMAGED, int(line), int(column)
        return DAMAGED, 0, 0
    return UNKNOWN, 0, 0


def _reply(number, code, w=0, h=0, flags=0, own=(0.0, 0.0), pixels=b""):
    out = sys.stdout.buffer
    out.write(REPLY.pack(ANSWER, number, code, w, h, flags, *own))
    out.write(pixels)
    out.flush()


def _draw(module, request, data):
    _ask, number, kind, w, h, _size, *part, seconds = request
    try:
        got = module.draw(data, None if kind == OWN else (w, h),
                          tuple(part) if kind == PART else None, seconds)
        if isinstance(got, str):
            code, line, column = refusal(got)
            return _reply(number, code, line, column)
        w, h, pixels, own_w, own_h, no_text, no_pictures = got
        if len(pixels) != w * h * 4:
            raise ValueError
    except BaseException:
        # a panic of compiled code is no Exception
        return _reply(number, UNKNOWN)
    _reply(number, 0, w, h, NO_TEXT * bool(no_text) | NO_PICTURES * bool(no_pictures),
           (own_w, own_h), pixels)


def _work(module, jobs):
    try:
        while True:
            _draw(module, *jobs.get())
    finally:
        os._exit(1)                     # the app is gone, or an answer is half out


def _load(path):
    """The module, from the place where the app found it. That folder does not
    get into ``sys.path``: nothing else in it is anybody's module here."""
    from importlib.util import module_from_spec, spec_from_file_location
    spec = spec_from_file_location("console_ui_svg", path,
                                   submodule_search_locations=[os.path.dirname(path)])
    module = sys.modules[spec.name] = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _confine():
    """Bounds this process sets for itself, before it reads anything. On
    Windows the app did it from outside, by a job object."""
    if os.name == "nt":
        import msvcrt
        # A crash ends this process and shows no window.
        msvcrt.SetErrorMode(msvcrt.SEM_FAILCRITICALERRORS | msvcrt.SEM_NOGPFAULTERRORBOX)
        return
    import resource
    for what, most in (("RLIMIT_AS", MEMORY), ("RLIMIT_CORE", 0)):
        try:
            hard = resource.getrlimit(getattr(resource, what))[1]
            if hard != resource.RLIM_INFINITY:
                most = min(most, hard)
            resource.setrlimit(getattr(resource, what), (most, most))
        except (AttributeError, ValueError, OSError):
            # macOS knows a bound for the memory and refuses to set it. There
            # the module's own count is the only one. Elsewhere: no bound, no
            # drawing.
            if most and sys.platform != "darwin":
                raise


def main():
    from queue import SimpleQueue
    from threading import Thread
    try:
        _confine()
        module = _load(sys.argv[1])
        abi = module.SVG_ABI
        if type(abi) is not int or not 0 <= abi < 1 << 32:
            raise ValueError(abi)
    except BaseException:
        return _reply(0, BROKEN, h=os.getpid())
    jobs = SimpleQueue()
    Thread(target=_work, args=(module, jobs), daemon=True).start()
    _reply(0, READY, abi, os.getpid())
    # This thread sees the end of the app while the other one draws.
    read = sys.stdin.buffer.read
    while True:
        head = read(REQUEST.size)
        if len(head) != REQUEST.size:
            break
        request = REQUEST.unpack(head)
        data = read(request[5])
        if request[0] != ASK or len(data) != request[5]:
            break
        jobs.put((request, data))
        del data
    os._exit(0)


if __name__ == "__main__":
    main()
