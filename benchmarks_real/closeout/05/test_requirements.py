import pytest
from packaging.tags import cpython_tags


def abis(*names):
    return {tag.abi for tag in cpython_tags((3, 16), list(names), ["linux_x86_64"])}


@pytest.mark.parametrize("generic", ["none", "abi3"])
def test_threaded(generic):
    assert "abi3" not in abis(generic, "cp316t")


def test_stable():
    first = abis("none", "abi3", "cp316t")
    assert "abi3t" in first
    assert first == abis("cp316t", "none", "abi3")


def test_regular():
    regular = abis("none", "cp316")
    assert {"cp316", "abi3", "none"} <= regular
    assert "abi3t" not in regular
