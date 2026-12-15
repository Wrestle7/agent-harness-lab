from pathlib import Path
import more_itertools
from more_itertools import replace


def test_regression():
    assert Path(more_itertools.__file__).resolve().is_relative_to(Path.cwd())
    assert list(replace([1, 3], lambda x: x == 1, [2])) == [2, 3]


def test_target():
    assert list(replace([], lambda *w: False, [9], window_size=3)) == []
