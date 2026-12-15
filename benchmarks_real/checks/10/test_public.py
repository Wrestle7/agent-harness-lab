from pathlib import Path
import packaging
import pytest
import pickle
from packaging.markers import InvalidMarker, Marker
from packaging.requirements import InvalidRequirement, Requirement


def test_regression():
    assert Path(packaging.__file__).resolve().is_relative_to(Path.cwd())
    assert Requirement("demo>=2").name == "demo"


def test_target():
    with pytest.raises(InvalidRequirement) as caught:
        Requirement("demo[dev")
    err = caught.value
    assert err.source == "demo[dev" and err.span == (4, 8)
    assert str(err).startswith(err.message)
