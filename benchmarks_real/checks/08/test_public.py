from pathlib import Path
import packaging
import pytest
from packaging.markers import Marker, InvalidMarker
from packaging.requirements import InvalidRequirement, Requirement


def test_regression():
    assert Path(packaging.__file__).resolve().is_relative_to(Path.cwd())
    assert Marker('os_name == "posix"').evaluate({"os_name": "posix"})


def test_target():
    with pytest.raises(InvalidMarker):
        Marker(r'os_name == "a\\b"')
    with pytest.raises(InvalidRequirement):
        Requirement(r'pkg; sys_platform == "a\\b"')
