from pathlib import Path
import more_itertools
from more_itertools import peekable


def test_regression():
    assert Path(more_itertools.__file__).resolve().is_relative_to(Path.cwd())
    assert peekable(range(10))[2:6] == [2, 3, 4, 5]


def test_target():
    source = iter(range(30))
    items = peekable(source)
    assert items[6::-2] == [6, 4, 2, 0]
    assert next(source, None) == 7
