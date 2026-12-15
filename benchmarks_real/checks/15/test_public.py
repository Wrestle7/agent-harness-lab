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


def test_regression():
    assert Path(more_itertools.__file__).resolve().is_relative_to(Path.cwd())
    assert Path("pyproject.toml").is_file() and Path("LICENSE").is_file()


def test_target():
    paths = members()
    assert "tox.ini" in paths and "Makefile" in paths
    assert any(p.startswith("tests/") for p in paths)
