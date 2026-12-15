from pathlib import Path
import packaging
from packaging.requirements import InvalidRequirement
from packaging.markers import InvalidMarker


def test_regression():
    assert Path(packaging.__file__).resolve().is_relative_to(Path.cwd())
    assert str(InvalidRequirement("sample")) == "sample"


def test_target():
    err = InvalidMarker("abc")
    assert "message" not in vars(err)
    assert err.message == "abc"
    assert vars(err)["message"] == "abc"
