from pathlib import Path
import packaging
import pytest
from packaging.tags import parse_tag, InvalidTag
from packaging.utils import parse_wheel_filename, InvalidWheelFilename


def test_regression():
    assert Path(packaging.__file__).resolve().is_relative_to(Path.cwd())
    assert len(parse_tag("py3.cp311-none-any")) == 2


def test_target():
    with pytest.raises(InvalidTag):
        parse_tag("py+3-none-any")
    with pytest.raises(InvalidWheelFilename):
        parse_wheel_filename("thing-1.0-2.7-none-any.whl")
