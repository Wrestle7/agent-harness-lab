from pathlib import Path
import packaging
from packaging import version
from packaging.utils import canonicalize_version


def test_regression():
    assert Path(packaging.__file__).resolve().is_relative_to(Path.cwd())
    assert canonicalize_version("2.0.0", strip_trailing_zero=False) == "2.0.0"


def test_target():
    v = version.Version("2.0.0")
    assert str(v._trim_release()) == "2" and str(v) == "2.0.0"
    assert not hasattr(version, "_TrimmedRelease")
