# console-ui-svg

The optional module for SVG pictures in
[console-ui](https://pypi.org/project/console-ui/), a text-mode UI framework
for the terminal. console-ui works without it; an SVG file is then shown as
its text, and the `Image` widget says `SVG needs the module console-ui-svg`.

There is nothing to import or configure. console-ui starts a helper process
when the first SVG is opened, whichever core it runs on, and that process loads
the module. It ends with the app or after 5 minutes without an SVG. A file that
breaks it costs one picture and not the app.

## What it draws

Shapes, paths, text, gradients, patterns, clip paths, masks, filters and style
sheets, at the size that is asked for: an SVG is drawn again for a larger
picture, not enlarged. Text is drawn with the fonts of the system. Pictures
inside an SVG are left out, and scripts, animation and links do nothing.

## Files from anywhere

Nothing an SVG names is opened or looked up: no file, no address, no font and
no style sheet. Every step has a bound (bytes, elements, nesting, pixels,
memory, work and time), and a file past one of them is refused with a line that
says which. So is a file with a filter that draws another element of it
(`feImage` with the name of one). Each step that grows faster than the file is
counted before it is made, so the answer does not depend on the machine.
The process has a bound for its memory besides, on Windows and Linux. macOS
does not enforce one, so there the count is all.

## What it is made of

The drawing is the crate [resvg](https://github.com/linebender/resvg) with the
crates it needs, all compiled into the one module. `rust/README.md` in the
repository lists them with their licences, and the wheel holds the licence
texts (`licenses/THIRD-PARTY.txt`).

## Build

From the repository, with Rust and maturin: `tools/build-svg.sh`, on Windows
`tools\build-svg.ps1`.

## Versions

A release carries the number of the console-ui release it belongs to.
console-ui checks a marker (`SVG_ABI`); a module with another one is not used,
and the line in the place of the picture names both numbers.

## Licence

LGPL-3.0-or-later. The crates it is made of have licences of their own, see
above.
