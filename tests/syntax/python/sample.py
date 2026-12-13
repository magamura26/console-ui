#!/usr/bin/env python3
# Sample for the python definition: every state and rule.
"""Module docstring.

Spans several lines with an escaped \""" inside and a trailing note.
"""
import os, sys
from collections import OrderedDict as OD

__all__ = ["Widget", "main"]
LIMIT = 0x1F + 0b101 - 0o17 + 1_000_000
RATIO = 3.14e-2 * .5 + 2. + 10e3 + 4j + 1.5J


@decorator.with_args(1, key="v")
class Widget(Base, metaclass=Meta):
    '''Class docstring in single quotes.'''
    count: int = 0

    def __init__(self, name, *args, **kwargs):
        """One-line docstring."""
        super().__init__(*args, **kwargs)
        self.name = name  # trailing comment
        self.items = [x ** 2 for x in range(10) if x % 2 == 0]

    async def fetch(self, url: str) -> bytes:
        async with self.session.get(url) as resp:
            data = await resp.read()
        return data if data is not None else b"\x00\xff"

    @property
    def size(self):
        try:
            return len(self.items) // 2
        except (KeyError, ValueError) as exc:
            raise RuntimeError("bad: %s" % exc) from None
        finally:
            pass


def plain(text='it\'s', other="say \"hi\"\n\t\x41\u00e9\101 done"):
    raw = r"C:\path\n" + R'\d+\.\d*' + rb"\x00" + br'raw\'quote'
    byt = b'bytes\n' + B"more" + u"unicode\N{BULLET}\U0001F600"
    mixed = "tail with backslash and no close
    triple = """first line
    second \n escape with "quotes" inside
    last"""
    other = '''single
    triple''' + r"""raw
    \n triple"""
    return raw, byt, mixed, triple, other


def fmt(name, width=8, value=3.5):
    a = f"hello {name!r:>{width}} and {{literal}} {value:.2f}\n"
    b = f'{name.upper()} {width + 1} {(lambda y: y * 2)(3)} {{{value}}}'
    c = rf"\d{width} {name}\w" + fr'{width}\s'
    d = f"""multi {name}
    line {value:>{width}.{width}} {data["k"]} {[1, 2][0]} {{x}}
    done\n"""
    e = F"{x if x else 'none'} {d['a']:<10}"
    g = rf'''raw {name}
    \n{width}'''
    return a + b + c + d + e + g


lookup = {"a": 1, 'b': 2.5, "c": [True, False, None, ...], "d": (NotImplemented,)}
if __name__ == "__main__" and not len(sys.argv) > 1 or os.name in ("nt", "posix"):
    while True:
        for k, v in sorted(lookup.items(), key=lambda kv: kv[0]):
            print(k, v, sep=": ", file=sys.stderr)
            assert isinstance(v, (int, float)), "x"
            if v is None:
                continue
            elif v < 0:
                break
            else:
                del lookup[k]
        else:
            x = y = 0; x += 1; y -= x @ y // 3 >> 1
        break
    global_value = lambda: (yield)
    with open(__file__, "rb") as fh:
        text = fh.read().decode("utf-8", errors="replace")
    z = x.type.print + obj.int(3) if x != y else self.cls
