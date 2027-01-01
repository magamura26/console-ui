# Building the Rust libraries of @RELEASE@

This folder holds the Python source, the Rust source, every crate the Rust
source uses (`rust/vendor`), and the tests. The libraries can be built from it
on a machine without a network. convu and conmux also run without them, in pure
Python, only slower. connav needs its library.

## Check the files

```sh
sha256sum -c --quiet SHA256SUMS
```

No output means every file is as it was packed. The crates are unchanged copies
from crates.io. While building, cargo checks each of their files against
`.cargo-checksum.json` in the folder of the crate, and the `package` value
there against `rust/Cargo.lock`. That value is the SHA-256 crates.io publishes
for the `.crate` file, so a reviewer can fetch the file and compare.

## Needed

- `rustc` @OLDEST_RUST@ or newer, and `cargo`. This is the oldest version the
  crates accept. The version tried is the one named below.
- A C compiler as linker, for example `gcc`, found as `cc`. For connav it also
  compiles the C and assembly of the crate `ring`.
- Python 3.9 or newer. Its headers are not needed, nor are pip and maturin.

The delivered binaries are for `@TARGET@` with glibc @GLIBC@ or newer. They
were built with:

@TOOLS@

## Build

```sh
sh build-from-source.sh                      # for python3
sh build-from-source.sh --python PATH        # for another Python
```

The script runs `cargo build --release --locked --offline` in `rust/` and puts
the library into `console_ui_core/`, under the name the chosen Python loads.
With connav it also builds the engine `_core` and the program `_askpass` into
`apps/connav/`. It then loads each library once. A library fits one Python version: for a second
one, run the script again.

Unpack in a folder of your own, not in `/tmp`: cargo also reads
`.cargo/config.toml` in every folder above. The script stops when other users
can write in one of them.

A library built here needs at least the glibc of the machine it was built on.
Build on the oldest system it will run on.

## Your build and the delivered one

A rebuild behaves the same. Its bytes are not necessarily the same: they depend
on the compiler, the linker and the folder of the build. Compare the behaviour,
not the hash.

## Tests

The kernels in plain Rust, and the library in Python (add `CONUI_CORE=rust` or
`CONUI_CORE=py` to choose one side):

```sh
(cd rust && cargo test --locked --offline --target-dir ../build -p conui-core)
PYTHONPATH=. python3 -m unittest discover -s tests
```

A few test files need pytest, which is not in this archive. unittest reports
them as `Failed to import test module`. The tests of convu, in
`apps/convu/tests`, need pytest too. The tests of conmux need nothing more;
they start real servers and shells in temporary folders and take several
minutes:

```sh
PYTHONPATH=.:apps/conmux python3 -m unittest discover -s apps/conmux/tests -t apps/conmux
```

The tests of connav need nothing more either, but its engine has to be built
first. The tests of the engine itself run with cargo. Each takes several
minutes:

```sh
python3 -m unittest discover -s apps/connav/tests -t apps/connav/tests
(cd rust && cargo test --locked --offline --target-dir ../build -p connav-core)
```

Some tests measure time and can fail on a busy machine. Tests that need the
demo programs or the release tools are left out.

## Use the libraries you built

In place, from this folder:

```sh
python3 apps/convu FILE
PYTHONPATH=.:apps/conmux python3 -m conmux new
python3 apps/connav
```

(Only the programs named in the archive name are here.) `CONUI_CORE=rust` in
the environment makes a program stop when it cannot load the library, instead
of running in Python.

To install them, take the install archive whose name ends in
`-rust-linux-x86_64` and unpack it. Copy your library over the file of the same
name in its folder `lib/console_ui_core`, and `_core` and `_askpass` of connav
over those in `lib/connav`. Then, in the top folder of the
unpacked archive, write the list of hashes anew and install:

```sh
find . -type f ! -name 'SHA256SUMS*' | sed 's/^\.\///' | LC_ALL=C sort | xargs sha256sum > SHA256SUMS.new
mv SHA256SUMS.new SHA256SUMS
sh install.sh
```

`MANIFEST.json` there still describes the delivered binaries.
