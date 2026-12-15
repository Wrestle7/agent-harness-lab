from pathlib import Path
import packaging
from packaging.tags import cpython_tags


def test_regression():
    assert Path(packaging.__file__).resolve().is_relative_to(Path.cwd())
    assert any(t.abi == "abi3" for t in cpython_tags((3, 12), ["cp312"], ["x"]))


def test_target():
    abis = {t.abi for t in cpython_tags((3, 16), ["none", "cp316t"], ["x"])}
    assert "abi3" not in abis and "abi3t" in abis
