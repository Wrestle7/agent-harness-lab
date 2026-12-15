from pathlib import Path

import packaging
from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet


def test_regression():
    assert Path(packaging.__file__).resolve().is_relative_to(Path.cwd())
    assert Requirement("lib>= 2, != 3").specifier == SpecifierSet(">=2,!=3")


def test_target():
    req = Requirement("lib===nightly,>= 2")
    assert req.specifier == SpecifierSet("===nightly,>=2")
