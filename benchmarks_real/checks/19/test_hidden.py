import pytest
from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import SpecifierSet


def test_other_operators_and_marker():
    req = Requirement("lib[io] (===preview,!= 4.1, < 8) ; sys_platform == 'linux'")
    assert req.specifier == SpecifierSet("===preview,!=4.1,<8")
    assert req.extras == {"io"}
    assert req.marker.evaluate({"sys_platform": "linux"})
    assert not req.marker.evaluate({"sys_platform": "win32"})
    assert str(Requirement("x===A===").specifier) == "===A==="
    with pytest.raises(InvalidRequirement):
        Requirement("lib===preview,>= bad!")
