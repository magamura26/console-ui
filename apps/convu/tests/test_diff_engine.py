import pytest
from apps.convu.core.diff_engine import lines, check_cost


def test_limits():
    with pytest.raises(ValueError):
        lines(b"a" * 16385, "utf8")
    with pytest.raises(ValueError):
        check_cost(["a"] * 1001, ["a"] * 1002)


@pytest.mark.parametrize(
    "a,b", [(b"", b"\n"), (b"abc", b"abc\n"), (b"x\r\n", b"x\n"), (b"\x1b", b"")]
)
def test_distinct(a, b):
    assert lines(a, "utf8") != lines(b, "utf8")
    assert "\x1b" not in str(lines(a, "utf8"))
