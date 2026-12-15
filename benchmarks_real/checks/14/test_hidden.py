from pathlib import Path
import packaging
from packaging import version
from packaging.utils import canonicalize_version


def test_holdout():
    assert Path(packaging.__file__).resolve().is_relative_to(Path.cwd())
    v = version.Version("1!2.0.0a1+abc")
    h = hash(v)
    w = v._trim_release()
    assert w is w._trim_release() and hash(w) == h
    assert canonicalize_version(v) == "1!2a1+abc"
    assert str(version.Version("0.0")._trim_release()) == "0"
