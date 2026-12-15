from pathlib import Path
import click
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
    assert Path(click.__file__).resolve().is_relative_to(Path.cwd())
    from tomllib import loads
    doc = loads(Path("pyproject.toml").read_text(encoding="utf-8"))
    assert "CHANGES.rst" not in doc["tool"]["flit"]["sdist"]["include"]
    paths = members()
    assert {"uv.lock", "CHANGES.md"} <= paths
    assert all(any(p.startswith(d) for p in paths) for d in ("tests/", "docs/"))
