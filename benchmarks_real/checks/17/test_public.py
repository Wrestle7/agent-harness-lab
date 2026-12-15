from pathlib import Path
from typing import get_args, get_origin

import more_itertools
from more_itertools import peekable


def test_regression():
    assert Path(more_itertools.__file__).resolve().is_relative_to(Path.cwd())
    data = peekable([2, 4])
    assert data.peek() == 2
    assert list(data) == [2, 4]


def test_target():
    hinted = peekable[str]
    assert get_origin(hinted) is peekable and get_args(hinted) == (str,)
    assert hinted(["abc"]).peek() == "abc"
