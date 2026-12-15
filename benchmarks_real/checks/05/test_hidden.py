from pathlib import Path
import packaging
from packaging.tags import cpython_tags


def test_holdout():
    assert Path(packaging.__file__).resolve().is_relative_to(Path.cwd())
    for order in (["abi3t"], ["cp316t", "none"]):
        tags = list(cpython_tags((3, 16), order, ["mac"]))
        assert any(t.interpreter == "cp315" and t.abi == "abi3t" for t in tags)
        assert all(t.abi != "abi3" for t in tags)
