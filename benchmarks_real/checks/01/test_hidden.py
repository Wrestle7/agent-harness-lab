from pathlib import Path
import more_itertools
from more_itertools import numeric_range


def test_holdout():
    assert Path(more_itertools.__file__).resolve().is_relative_to(Path.cwd())
    n = 10**26
    r = numeric_range(n, 0, -2)
    assert r == numeric_range(n, 1, -2)
    assert hash(r) == hash(range(n, 0, -2))
    assert r != numeric_range(n - 1, 0, -2)
    import pytest
    with pytest.raises(OverflowError):
        len(r)
