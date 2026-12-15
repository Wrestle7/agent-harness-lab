from pathlib import Path
import packaging
from packaging.requirements import InvalidRequirement
from packaging.markers import InvalidMarker


def test_holdout():
    assert Path(packaging.__file__).resolve().is_relative_to(Path.cwd())
    for cls in (InvalidMarker, InvalidRequirement):
        class Detailed(cls):
            def __str__(self):
                return self.message.upper()
        assert str(Detailed("text")) == "TEXT"
        assert cls("outer", message="inner").message == "inner"
