from pathlib import Path
import more_itertools
from more_itertools import numeric_range


def test_regression():
    assert Path(more_itertools.__file__).resolve().is_relative_to(Path.cwd())
    assert list(numeric_range(3)) == [0, 1, 2]


def test_target():
    n = 10**24
    assert numeric_range(0, n, 2) == numeric_range(0, n-1, 2)
