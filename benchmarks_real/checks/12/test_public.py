from pathlib import Path
import packaging
import pytest
from packaging.specifiers import Specifier, SpecifierSet, InvalidSpecifier


def test_regression():
    assert Path(packaging.__file__).resolve().is_relative_to(Path.cwd())
    assert SpecifierSet(">1").contains("2")


def test_target():
    mixed = SpecifierSet([">=2", Specifier("<4")])
    assert mixed.contains("3")
    assert mixed == SpecifierSet(">=2,<4")
