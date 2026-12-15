from pathlib import Path
import packaging
import pytest
from packaging.specifiers import Specifier, SpecifierSet, InvalidSpecifier


def test_holdout():
    assert Path(packaging.__file__).resolve().is_relative_to(Path.cwd())
    a = SpecifierSet(iter(["<3", ">=1"]))
    assert list(a.filter(["0", "1", "3"])) == ["1"]
    assert hash(a) == hash(SpecifierSet(">=1,<3"))
    with pytest.raises(TypeError):
        SpecifierSet([42])
    with pytest.raises(InvalidSpecifier):
        SpecifierSet(["<2,>1"])
