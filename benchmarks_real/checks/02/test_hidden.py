from pathlib import Path
import more_itertools
from more_itertools import replace


def test_holdout():
    assert Path(more_itertools.__file__).resolve().is_relative_to(Path.cwd())
    seen = []
    for width in (1, 2, 5):
        assert list(replace(iter(()), seen.append, [4], window_size=width)) == []
    assert not seen
