import io
import tarfile
import zipfile
import pytest
from apps.convu.core.browse import member, allowed, LIMIT


@pytest.mark.parametrize("name", ["../x", "/etc/x", "C:\\file", "a/../x"])
def test_name(name):
    assert not allowed(name, 5)
    assert not allowed("x", LIMIT + 1)


def test_archive(tmp_path):
    z, t = tmp_path / "demo.zip", tmp_path / "demo.tar"
    with zipfile.ZipFile(z, "w") as archive:
        archive.writestr("../bad", "bad")
        archive.writestr("ok.txt", "hello")
    with tarfile.open(t, "w") as archive:
        info = tarfile.TarInfo("ok.txt")
        info.size = 5
        archive.addfile(info, io.BytesIO(b"hello"))
    for path in [z, t]:
        name, src = member(path, lambda names: names.index("ok.txt"))
        assert name.endswith("ok.txt") and src.read(0, 5) == b"hello"
        assert member(path, lambda _: None) is None
