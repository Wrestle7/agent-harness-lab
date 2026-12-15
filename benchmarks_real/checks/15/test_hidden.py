from pathlib import Path
import more_itertools
import sys
import tarfile
from tempfile import TemporaryDirectory

def members():
    wheel, = Path("acceptance/tests").glob("*.whl")
    sys.path.insert(0, str(wheel.resolve()))
    from flit_core.buildapi import build_sdist
    with TemporaryDirectory(dir=".") as out:
        with tarfile.open(Path(out) / build_sdist(out)) as archive:
            return {p.partition("/")[2] for p in archive.getnames()}


def test_holdout():
    assert Path(more_itertools.__file__).resolve().is_relative_to(Path.cwd())
    paths = members()
    for directory in ("docs/", "requirements/", ".github/"):
        assert any(p.startswith(directory) for p in paths)
    assert not any(p.startswith("docs/_build/") for p in paths)
    assert {"setup.cfg", "MANIFEST.in"} <= paths
