from pathlib import Path
import more_itertools
from more_itertools import peekable


def test_holdout():
    assert Path(more_itertools.__file__).resolve().is_relative_to(Path.cwd())
    source = iter(range(50))
    p = peekable(source)
    assert p[7::-3] == [7, 4, 1]
    assert p[2::-1] == [2, 1, 0]
    assert next(p) == 0 and next(source) == 8
