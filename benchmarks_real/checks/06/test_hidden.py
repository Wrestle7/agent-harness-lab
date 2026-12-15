from pathlib import Path
import packaging
import pytest
from packaging.tags import parse_tag, InvalidTag
from packaging.utils import parse_wheel_filename, InvalidWheelFilename


def test_holdout():
    assert Path(packaging.__file__).resolve().is_relative_to(Path.cwd())
    assert parse_tag("_internal-none-any")
    for text in ("3p", "py3.2", "p@1"):
        with pytest.raises(InvalidTag):
            parse_tag(text + "-none-any")
        with pytest.raises(InvalidWheelFilename):
            parse_wheel_filename("pkg-2-" + text + "-none-any.whl")
