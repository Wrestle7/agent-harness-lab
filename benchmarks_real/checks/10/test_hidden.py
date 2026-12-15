from pathlib import Path
import packaging
import pytest
import pickle
from packaging.markers import InvalidMarker, Marker
from packaging.requirements import InvalidRequirement, Requirement


def test_holdout():
    assert Path(packaging.__file__).resolve().is_relative_to(Path.cwd())
    text = "os_name =="
    with pytest.raises(InvalidMarker) as caught:
        Marker(text)
    err = pickle.loads(pickle.dumps(caught.value))
    assert err.source == text and err.span is not None
    assert err.message and err.message == caught.value.message
    manual = InvalidRequirement("custom")
    assert manual.source is manual.span is None and manual.message == "custom"
