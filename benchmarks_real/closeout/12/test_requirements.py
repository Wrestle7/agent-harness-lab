import pytest
from packaging.specifiers import InvalidSpecifier, Specifier, SpecifierSet


def test_mixed():
    spec = SpecifierSet(iter([Specifier(">=1"), "!=2", "<4"]))
    plain = SpecifierSet(">=1,!=2,<4")
    assert spec == plain and hash(spec) == hash(plain)
    assert spec.contains("3.1") and not spec.contains("2")
    assert list(spec.filter(["0", "1", "2", "3", "4"])) == ["1", "3"]


@pytest.mark.parametrize("fragment", ["not-a-constraint", ">=1,<5"])
def test_invalid(fragment):
    with pytest.raises(InvalidSpecifier):
        SpecifierSet([fragment])


def test_types():
    with pytest.raises(TypeError):
        SpecifierSet([Specifier(">1"), 42])
